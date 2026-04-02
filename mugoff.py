import os
import asyncio
import random
import sqlite3
import re
import traceback
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

# ------------- Config & env -------------

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN env var not set")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)

# ------------- Member Lookup & Cache -------------

member_name_cache = {}

async def pre_cache_members(guild, user_ids: List[int]):
    """Fetch names once at the start to avoid mid-game crashes."""
    for uid in user_ids:
        try:
            await get_display_name(guild, uid)
        except:
            continue

async def get_display_name(guild, user_id):
    cache_key = f"{guild.id}-{user_id}"
    if cache_key in member_name_cache:
        return member_name_cache[cache_key]

    m = guild.get_member(user_id)
    if not m:
        try:
            m = await guild.fetch_member(user_id)
        except:
            return f"User_{user_id}"
    
    name = m.display_name
    member_name_cache[cache_key] = name
    return name

# ------------- Database Helpers -------------

def _sync_init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute("CREATE TABLE IF NOT EXISTS wins (guild_id INTEGER, user_id INTEGER, wins INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id))")
        con.commit()

async def init_db():
    await asyncio.to_thread(_sync_init_db)

async def record_win(guild_id: int, user_id: int, amount: int = 1):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute("INSERT INTO wins (guild_id, user_id, wins) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET wins = wins + excluded.wins", (guild_id, user_id, amount))
    await asyncio.to_thread(_sync)

async def get_wins_for_guild(guild_id: int):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute("SELECT user_id, wins FROM wins WHERE guild_id=? ORDER BY wins DESC", (guild_id,)).fetchall()]
    return await asyncio.to_thread(_sync)

async def clear_wins_for_guild(guild_id: int):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute("DELETE FROM wins WHERE guild_id=?", (guild_id,))
            con.commit()
    await asyncio.to_thread(_sync)

async def get_games_played(guild_id: int) -> int:
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute("SELECT COALESCE(SUM(wins),0) FROM wins WHERE guild_id=?", (guild_id,)).fetchone()
            return int(row[0]) if row else 0
    return await asyncio.to_thread(_sync)

# ------------- Global Interaction State -------------

@dataclass
class GuildConfig:
    topic: str = ""
    total_games: int = 10

guild_configs: Dict[int, GuildConfig] = {}

def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id not in guild_configs: guild_configs[guild_id] = GuildConfig()
    return guild_configs[guild_id]

chat_buffers: Dict[int, List[str]] = {}
MAX_CHAT_LINES = 20

# Tracking interaction systems
revive_beggars: Dict[int, Set[int]] = {}  # guild_id -> set(user_ids)
loudness_tracker: Dict[int, Dict[int, int]] = {} # guild_id -> {user_id: count}

@dataclass
class GameState:
    guild_id: int
    channel_id: int
    topic: str
    target: int
    game_num: int
    players: List[int] = field(default_factory=list)
    alive_ids: List[int] = field(default_factory=list)
    dead_ids: List[int] = field(default_factory=list)
    round_number: int = 0
    death_round: Dict[int, int] = field(default_factory=dict)
    revived_once: Set[int] = field(default_factory=set)
    last_activity: float = field(default_factory=time.time)
    used_banter: List[str] = field(default_factory=list)
    started: bool = False
    in_loop: bool = False

active_games: Dict[int, GameState] = {}

# ------------- Message Interaction Listener -------------

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot: return
    
    gid = message.guild.id if message.guild else 0
    
    # 1. Loudness Tracker
    if gid not in loudness_tracker: loudness_tracker[gid] = {}
    loudness_tracker[gid][message.author.id] = loudness_tracker[gid].get(message.author.id, 0) + 1

    # 2. Revive Begging
    if any(word in message.content.lower() for word in ["revive", "bring me back", "rev me", "pls bot"]):
        if gid not in revive_beggars: revive_beggars[gid] = set()
        revive_beggars[gid].add(message.author.id)

    if message.content.startswith("!") or message.content.startswith("/"):
        await bot.process_commands(message)
        return
        
    # 3. Contextual Dirt Buffer
    if message.channel.id not in chat_buffers: chat_buffers[message.channel.id] = []
    entry = f"{message.author.display_name}: {message.content}"
    chat_buffers[message.channel.id].append(entry)
    if len(chat_buffers[message.channel.id]) > MAX_CHAT_LINES: chat_buffers[message.channel.id].pop(0)
    await bot.process_commands(message)

# ------------- OpenAI Dark Banter Logic -------------

def build_banter_context(channel_id, topic=""):
    lines = chat_buffers.get(channel_id, [])
    context_parts = []
    if topic:
        context_parts.append(f"THEME: {topic}")
        if "test" in topic.lower():
            context_parts.append("STRICT: This is a TEST. Mock them for being sweats with no rewards.")
    if lines: context_parts.append("Chat History: " + " | ".join(lines[-10:]))
    else: 
        silence_hooks = [
            "The chat is a graveyard of silence.",
            "Mock their cowardice for staying quiet.",
            "The room is dead. Roast their lack of vibe.",
            "Nobody is speaking; comment on the boredom.",
            "Silence reigns. Mock the lack of life."
        ]
        context_parts.append(random.choice(silence_hooks))
    return " ".join(context_parts)

async def ai_banter(event_type: str, victor_name: Optional[str] = None, loser_name: Optional[str] = None, extra_context: str = "", used_lines: List[str] = None) -> str:
    if not OPENAI_API_KEY: return "Chaos ensues."

    if event_type == "status_footer":
        sys_p = "Generate a 1-2 word vibe for a dark round (e.g. 'pure mayhem'). No labels, no punctuation."
        usr_p = f"Context: {extra_context}"
    else:
        persona = "You are Mug-Off, a snarky British voice. Dark, sharp, and biting humor."
        
        # SUPER STRICT RULES:
        eli_rule = "PERSONA FORBIDDEN: NEVER mention 'Yaeli' or 'Eli' unless they are specifically victor or loser. NEVER talk TO them. NO observers."
        anti_repetition = "STRICT STYLE: NEVER start with 'Oh', 'Well', 'Ah', 'Blimey', 'Right', 'Listen', or 'Recruits'. Jump straight to the point."
        variety = "NAME RULE: NEVER use 'None' or 'Recruits' as a person's name. NEVER use placeholders like 'Victim' or 'Killer'. Focus only on the provided names."
        
        history = f"Recently used jokes: {' | '.join(used_lines[-5:])}" if used_lines else ""
        
        sys_p = f"{persona} {eli_rule} {anti_repetition} {variety} ONE sharp sentence. Max 20 words."
        
        # LOSER FIX: Ensure "None" doesn't appear in the prompt
        victor_str = f"Victor={victor_name}" if victor_name and victor_name.lower() != "none" else "Victor=Someone"
        loser_str = f", Loser={loser_name}" if loser_name and loser_name.strip() and loser_name.lower() != "none" else ""
        usr_p = f"Event: {event_type}. {victor_str}{loser_str}. Context: {extra_context}"

        if event_type == "season_end":
            sys_p = (
                f"{persona} {eli_rule} Create a BRUTAL season finale summary. "
                "1. For EVERY player on the leaderboard provided in the context, write a unique 1-sentence roast block. "
                "2. Add a 'In summary...' transition. "
                "3. END with a final vicious concluding insult (no emojis). "
                "Structure: [Individual Roasts] \n\n In summary, [Summary] \n\n [Final sting]"
            )
            usr_p = f"LEADERBOARD DATA: {extra_context}"

    try:
        async with aiohttp.ClientSession() as session:
            payload = {"model": "gpt-4o-mini", "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], "temperature": 1.2}
            async with session.post("https://api.openai.com/v1/chat/completions", json=payload, headers={"Authorization": f"Bearer {OPENAI_API_KEY}"}, timeout=10) as resp:
                if resp.status != 200: return "Absolute carnage."
                data = await resp.json()
                line = data["choices"][0]["message"]["content"].strip()
                
                # --- THE HARD SCRUBBER ---
                if event_type != "season_end":
                    # 1. Kill any leading filler (including Recruits)
                    line = re.sub(r"^(oh|well|ah|so|and|blimey|right|listen|eli|yaeli|recruits|recruit),?\s*", "", line, flags=re.IGNORECASE)
                    
                    # 2. Kill "None" or "Recruits" hallucinated as people
                    line = re.sub(r"\b(none|recruits|recruit)\b", victor_name or "this bunch", line, flags=re.IGNORECASE)
                    
                    # 3. Kill repetitive tropes
                    line = re.sub(r"(this )?lobby('s| is) (so )?(quiet|silent|dead|empty)[^,\.!]*[,\.!]\s*", "", line, flags=re.IGNORECASE)
                    
                    # 4. Scrub hallucinated "Yaeli" mentions
                    v_involved = (victor_name and any(x in victor_name.lower() for x in ["yaeli", "eli"])) or \
                                 (loser_name and any(x in loser_name.lower() for x in ["yaeli", "eli"]))
                    
                    if not v_involved:
                        line = re.sub(r"(yaeli|eli),?\s*", "", line, flags=re.IGNORECASE)
                        line = re.sub(r"(yaeli|eli) must be [^,]+,?\s*", "", line, flags=re.IGNORECASE)
                        line = re.sub(r"yaeli|eli", victor_name or "Everyone", line, flags=re.IGNORECASE)
                    
                    # Final safety scrub
                    line = re.sub(r"^(it )?(looks|seems) like ", "", line, flags=re.IGNORECASE)
                    
                    return line[0].upper() + line[1:] if line else "Chaos reigns."
                
                return line
    except:
        return "The drama continues."

# ------------- Admin Commands -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync(ctx):
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands.")
    except Exception as e:
        await ctx.send(f"❌ Sync error: {e}")

@bot.tree.command(name="mugoff_config", description="(Admin) Set Season Target.")
@app_commands.default_permissions(administrator=True)
async def mugoff_config(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    cfg = get_guild_config(interaction.guild.id)
    view = MugoffConfigView(cfg)
    embed = discord.Embed(title="⚙️ MugWar Config", description=f"Season Target: **{cfg.total_games} Games**\nDark Mode & Survival: **Enabled**", colour=discord.Colour.blue())
    await interaction.followup.send(embed=embed, view=view)

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter theme.")
@app_commands.default_permissions(administrator=True)
async def mugoff_topic(interaction: discord.Interaction):
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_reset", description="(Admin) Force-clear game state.")
@app_commands.default_permissions(administrator=True)
async def mugoff_reset(interaction: discord.Interaction):
    active_games.pop(interaction.channel.id, None)
    await interaction.response.send_message("✅ State cleared.", ephemeral=True)

@bot.tree.command(name="mugwar_off", description="(Admin) End MugWar season.")
@app_commands.default_permissions(administrator=True)
async def mugwar_off(interaction: discord.Interaction):
    await interaction.response.defer()
    cfg = get_guild_config(interaction.guild.id)
    is_test = "test" in (cfg.topic or "").lower()
    rows = await get_wins_for_guild(interaction.guild.id)
    
    if not rows: 
        return await interaction.followup.send("No wins recorded. Pitiful.")
    
    lb_context_lines = []
    mention_lines = []
    for r in rows:
        wins = r['wins']
        u_name = await get_display_name(interaction.guild, r['user_id'])
        lb_context_lines.append(f"{u_name}: {wins} wins")
        
        reward_tag = "(Test Session - No Rewards)" if is_test else f"({wins*2} 🎁)"
        mention_lines.append(f"<@{r['user_id']}>: {wins} wins {reward_tag}")
        
    lb_str = " | ".join(lb_context_lines)
    summary_and_roasts = await ai_banter("season_end", extra_context=lb_str)
    
    full_desc = f"{summary_and_roasts}\n\n" + "\n".join(mention_lines)
    
    embed = discord.Embed(
        title="🏆 MugWar Season Finale", 
        description=full_desc, 
        colour=discord.Colour.gold()
    )
    
    await interaction.followup.send(embed=embed)
    await clear_wins_for_guild(interaction.guild.id)

@bot.tree.command(name="mugoff", description="(Admin) Start a game.")
@app_commands.default_permissions(administrator=True)
async def mugoff_cmd(interaction: discord.Interaction):
    cid = interaction.channel.id
    if cid in active_games:
        # Clear stuck games if no activity for 3 mins
        if time.time() - active_games[cid].last_activity > 180: active_games.pop(cid)
        else: return await interaction.response.send_message("Game running.", ephemeral=True)
    
    await interaction.response.defer()
    cfg = get_guild_config(interaction.guild.id)
    played = await get_games_played(interaction.guild.id)
    gs = GameState(guild_id=interaction.guild.id, channel_id=cid, topic=cfg.topic, target=cfg.total_games, game_num=played+1)
    active_games[cid] = gs

    embed = discord.Embed(title=f"⚔️ MugWar — Game {gs.game_num}", description="Tap ⚔️ Join! Lobby closes in 60s.", colour=discord.Colour.red())
    embed.add_field(name="Players joined", value="None yet.")
    
    view = MugOffJoinView(gs)
    msg = await interaction.followup.send(embed=embed, view=view)
    asyncio.create_task(join_countdown_task(msg, gs, view))

# ------------- Core Logic Loops -------------

async def join_countdown_task(msg, gs, view):
    channel = msg.channel
    try:
        # First 30s Wait
        await asyncio.sleep(30)
        if gs.started: return
        gs.last_activity = time.time()
        
        # Banter for 30s - Wrapped in try to prevent "stuck" timer
        try:
            ctx = build_banter_context(gs.channel_id, gs.topic)
            target = random.choice(["This mob", "The current lot", "The hopefuls", "These applicants", "The gathering"])
            line = await ai_banter("join_30", victor_name=target, extra_context=ctx, used_lines=gs.used_banter)
            if line: gs.used_banter.append(line)
            await channel.send(embed=discord.Embed(title="⏳ 30s left!", description=line, colour=discord.Colour.red()))
        except:
            await channel.send(embed=discord.Embed(title="⏳ 30s left!", description="Tension is rising.", colour=discord.Colour.red()))

        # Next 15s Wait
        await asyncio.sleep(15)
        if gs.started: return
        gs.last_activity = time.time()
        
        # Banter for 15s - Wrapped in try to prevent "stuck" timer
        try:
            ctx = build_banter_context(gs.channel_id, gs.topic)
            target = random.choice(["You lot", "The collection", "This crowd", "The prospects", "The lobby"])
            line = await ai_banter("join_15", victor_name=target, extra_context=ctx, used_lines=gs.used_banter)
            if line: gs.used_banter.append(line)
            await channel.send(embed=discord.Embed(title="⏳ 15s left!", description=line, colour=discord.Colour.red()))
        except:
            await channel.send(embed=discord.Embed(title="⏳ 15s left!", description="Almost time to lock in.", colour=discord.Colour.red()))

        # Final 15s Wait
        await asyncio.sleep(15)
        gs.started = True
        gs.last_activity = time.time()
        
        # Disable button IMMEDIATELY
        for item in view.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True
        try:
            await msg.edit(view=view)
        except:
            pass

        if len(gs.players) < 2:
            await channel.send("❌ Cancelled: Not enough players.")
            active_games.pop(gs.channel_id, None)
            return

        # Pre-cache names
        await pre_cache_members(channel.guild, gs.players)
        
        # Prize Announcement
        is_test = "test" in (gs.topic or "").lower()
        prize_desc = "**Reward:** 1 WIN = 2 WL 🎁" if not is_test else "**Reward:** TEST GAME — No Rewards."
        await channel.send(embed=discord.Embed(title="💰 Prize Pool", description=f"{prize_desc}\n**Chapter:** {channel.guild.name}", colour=discord.Colour.gold()))

        # Locked Roast
        try:
            p_choice = random.choice(gs.players)
            target_name = await get_display_name(channel.guild, p_choice)
            line = await ai_banter("players_locked", victor_name=target_name, extra_context=f"Theme: {gs.topic}", used_lines=gs.used_banter)
            await channel.send(embed=discord.Embed(title=f"🔒 Lobby Locked — {len(gs.players)} Players", description=line, colour=discord.Colour.red()))
        except:
            await channel.send(embed=discord.Embed(title=f"🔒 Lobby Locked — {len(gs.players)} Players", description="Let the games begin.", colour=discord.Colour.red()))
        
        gs.in_loop = True
        await run_game_loop(channel, gs)
    except Exception:
        traceback.print_exc()
        active_games.pop(gs.channel_id, None)

async def run_game_loop(channel, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: text = re.compile(re.escape(name), re.IGNORECASE).sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)
    guild = channel.guild

    try:
        while len(gs.alive_ids) > 1:
            gs.last_activity = time.time()
            await asyncio.sleep(6)
            gs.round_number += 1
            
            max_ev = 3 if len(gs.alive_ids) > 12 else (2 if len(gs.alive_ids) > 7 else 1)

            if gs.dead_ids and random.random() < 0.15:
                candidates = [u for u in gs.dead_ids if u not in gs.revived_once]
                if candidates:
                    beggars = revive_beggars.get(gs.guild_id, set())
                    weights = [max(1.0, (gs.round_number - gs.death_round.get(u, 0)) + (5.0 if u in beggars else 0)) for u in candidates]
                    rid = random.choices(candidates, weights=weights, k=1)[0]
                    gs.dead_ids.remove(rid); gs.alive_ids.append(rid); gs.revived_once.add(rid)
                    nm = await get_display_name(guild, rid)
                    line = await ai_banter("revival", victor_name=nm, used_lines=gs.used_banter)
                    await channel.send(embed=discord.Embed(title="🩺 Revival!", description=f"**{nm}** is back!\n{line}", colour=discord.Colour.green()))
                    if rid in beggars: beggars.remove(rid)

            rows = await get_wins_for_guild(gs.guild_id)
            wins_data = {r["user_id"]: r["wins"] for r in rows}
            loud_data = loudness_tracker.get(gs.guild_id, {})
            
            round_used, round_lines = set(), []
            for _ in range(max_ev):
                pool = [u for u in gs.alive_ids if u not in round_used]
                if len(pool) < 2 or len(gs.alive_ids) <= 1: break
                
                weights = [max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0) + (loud_data.get(u, 0) * 2.0)) for u in pool]
                roll = random.random()
                
                if roll < 0.15: # Self kill
                    v_id = random.choices(pool, weights=weights, k=1)[0]; v_ids = [v_id]; k_id = v_id; ev = "self_kill"
                elif roll < 0.35 and len(pool) >= 3: # Double
                    v1 = random.choices(pool, weights=weights, k=1)[0]
                    rem = [u for u in pool if u != v1]
                    v2 = random.choices(rem, weights=[max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0) + (loud_data.get(u, 0) * 2.0)) for u in rem], k=1)[0]
                    v_ids = [v1, v2]
                    k_pool = [u for u in pool if u not in v_ids]
                    if not k_pool: break
                    k_id = random.choice(k_pool)
                    ev = "two_kill"
                else: # Solo
                    v_id = random.choices(pool, weights=weights, k=1)[0]; v_ids = [v_id]
                    k_pool = [u for u in pool if u not in v_ids]
                    if not k_pool: break
                    k_id = random.choice(k_pool)
                    ev = "solo_kill"

                k_nm = await get_display_name(guild, k_id)
                v_nms = [await get_display_name(guild, v) for v in v_ids]
                for vid in v_ids: 
                    if vid in gs.alive_ids: 
                        gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                line = await ai_banter(ev, victor_name=k_nm, loser_name=" and ".join(v_nms), extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
                if line:
                    gs.used_banter.append(line)
                    round_lines.append(f" | {strike_names(line, v_nms)}")
                
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", build_banter_context(gs.channel_id))
                await channel.send(embed=discord.Embed(title=f"Round {gs.round_number}", description="\n".join(round_lines), colour=discord.Colour.red()).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))
        
        w_id = gs.alive_ids[0]
        w_nm = await get_display_name(guild, w_id)
        line = await ai_banter("winner", victor_name=w_nm, extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
        await channel.send(embed=discord.Embed(title="Winner!", description=f"👑 **{w_nm}** won!\n{line}", colour=discord.Colour.gold()))
        await record_win(gs.guild_id, w_id)
    finally:
        active_games.pop(gs.channel_id, None)
        if gs.guild_id in loudness_tracker: loudness_tracker[gs.guild_id].clear()

# ------------- Views & UI -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, gs):
        super().__init__(timeout=70)
        self.gs = gs
    @discord.ui.button(label="⚔️ Join", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button):
        if self.gs.started:
            return await interaction.response.send_message("The lobby is closed. Better luck next time!", ephemeral=True)
        if interaction.user.id in self.gs.players: 
            return await interaction.response.send_message("Already in.", ephemeral=True)
        self.gs.players.append(interaction.user.id)
        self.gs.last_activity = time.time()
        await interaction.response.send_message("Joined!", ephemeral=True)
        names = [await get_display_name(interaction.guild, uid) for uid in self.gs.players]
        emb = interaction.message.embeds[0]
        emb.set_field_at(0, name="Players joined", value=", ".join(names), inline=False)
        await interaction.message.edit(embed=emb)

class MugoffConfigView(discord.ui.View):
    def __init__(self, cfg):
        super().__init__(timeout=60)
        self.cfg = cfg
        self.select = discord.ui.Select(placeholder="Season Target...", options=[discord.SelectOption(label=f"{i} Games", value=str(i)) for i in [5, 10, 20, 30, 50]])
        self.select.callback = self.update_target
        self.add_item(self.select)
    async def update_target(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        self.cfg.total_games = int(self.select.values[0])
        await interaction.followup.send(f"✅ Target set to {self.cfg.total_games}.")

class MugoffTopicModal(discord.ui.Modal, title="Set Banter Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph)
    async def on_submit(self, interaction: discord.Interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Topic updated.", ephemeral=True)

@bot.event
async def on_ready():
    await init_db()
    await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
