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

# ------------- Utility: The Hard Scrubber -------------

def scrub_output(text: str, victor_name: Optional[str] = None) -> str:
    """Aggressively removes repetitive fillers, 'None', 'Recruits', and hallucinations."""
    if not text: return ""
    
    # 1. Kill leading fillers & repetitive persona names
    text = re.sub(r"^(oh|well|ah|so|and|blimey|right|listen|eli|yaeli|recruits|recruit|none),?\s*", "", text, flags=re.IGNORECASE)
    
    # 2. Kill "None" or "Recruits" hallucinated as people
    sub_name = victor_name if (victor_name and victor_name.lower() not in ["none", "recruits"]) else "this lot"
    text = re.sub(r"\b(none|recruits|recruit)\b", sub_name, text, flags=re.IGNORECASE)
    
    # 3. Kill repetitive lobby tropes
    text = re.sub(r"(this )?lobby('s| is) (so )?(quiet|silent|dead|empty)[^,\.!]*[,\.!]\s*", "", text, flags=re.IGNORECASE)
    
    # 4. Persona safety: Only mention Yaeli if she is actually involved in the event
    v_involved = victor_name and any(x in victor_name.lower() for x in ["yaeli", "eli"])
    if not v_involved:
        text = re.sub(r"\b(yaeli|eli)\b", "everyone", text, flags=re.IGNORECASE)
        
    text = re.sub(r"^(it )?(looks|seems) like ", "", text, flags=re.IGNORECASE)
    return text[0].upper() + text[1:] if text else "The chaos continues."

# ------------- Member Lookup & Cache -------------

member_name_cache = {}

async def pre_cache_members(guild, user_ids: List[int]):
    """Background fetch names to avoid mid-game lag."""
    for uid in user_ids:
        try:
            await get_display_name(guild, uid)
        except:
            continue

async def get_display_name(guild, user_id):
    """Instant cache lookup. No HTTP fetch to prevent API deadlocks!"""
    cache_key = f"{guild.id}-{user_id}"
    if cache_key in member_name_cache:
        return member_name_cache[cache_key]

    # Instantly check websocket cache. NO blocking API calls.
    m = guild.get_member(user_id)
    if not m:
        m = bot.get_user(user_id)
    
    if m:
        name = getattr(m, 'display_name', m.name)
        member_name_cache[cache_key] = name
        return name
    else:
        return f"Player_{str(user_id)[-4:]}"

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
            con.commit()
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

# ------------- Global State -------------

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
revive_beggars: Dict[int, Set[int]] = {}
loudness_tracker: Dict[int, Dict[int, int]] = {}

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

# ------------- Interaction Listener -------------

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot: return
    gid = message.guild.id if message.guild else 0
    if gid not in loudness_tracker: loudness_tracker[gid] = {}
    loudness_tracker[gid][message.author.id] = loudness_tracker[gid].get(message.author.id, 0) + 1

    if any(word in message.content.lower() for word in ["revive", "bring me back", "rev me"]):
        if gid not in revive_beggars: revive_beggars[gid] = set()
        revive_beggars[gid].add(message.author.id)

    if message.content.startswith("!") or message.content.startswith("/"):
        await bot.process_commands(message)
        return
        
    if message.channel.id not in chat_buffers: chat_buffers[message.channel.id] = []
    chat_buffers[message.channel.id].append(f"{message.author.display_name}: {message.content}")
    if len(chat_buffers[message.channel.id]) > MAX_CHAT_LINES: chat_buffers[message.channel.id].pop(0)

# ------------- AI Banter Engine -------------

def build_banter_context(channel_id, topic=""):
    lines = chat_buffers.get(channel_id, [])
    parts = [f"THEME: {topic}"] if topic else []
    if lines: parts.append("Chat History: " + " | ".join(lines[-8:]))
    else: parts.append("The lobby is boringly silent. Roast their lack of energy.")
    return " ".join(parts)

async def ai_banter(event_type: str, victor_name: Optional[str] = None, loser_name: Optional[str] = None, extra_context: str = "", used_lines: List[str] = None) -> str:
    if not OPENAI_API_KEY: return "Drama ensues."

    persona = "You are Mug-Off, a snarky British host. Dark, sharp, biting humor."
    rules = "RULES: YOU MUST INCLUDE THE EXACT PROVIDED NAMES. NEVER start with Oh/Well/Ah/Blimey/Recruits. NEVER use 'None' as a name. NO observers. Max 20 words."
    
    if event_type == "status_footer":
        sys_p, usr_p = "2-word dark vibe check.", f"Context: {extra_context}"
    elif event_type == "season_end":
        sys_p = (
            f"{persona} Create a short, HILARIOUS, and BRUTAL season finale summary. "
            "In just 2 or 3 punchy sentences: Roast the overall 'winner', mock the absolute failure of everyone else, "
            "and deliver a final vicious sting. Keep it fast and savage."
        )
        usr_p = f"LEADERBOARD: {extra_context}"
    else:
        history = f"History: {' | '.join(used_lines[-3:])}" if used_lines else ""
        sys_p = f"{persona} {rules} {history} ONE sentence."
        usr_p = f"Event: {event_type}. Victor={victor_name}, Loser={loser_name}. Context: {extra_context}"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post("https://api.openai.com/v1/chat/completions",
                json={"model": "gpt-4o-mini", "messages": [{"role": "system", "content": sys_p}, {"role": "user", "content": usr_p}], "temperature": 1.2},
                headers={"Authorization": f"Bearer {OPENAI_API_KEY}"}, timeout=8) as resp:
                if resp.status != 200: return "Absolute carnage."
                data = await resp.json()
                raw = data["choices"][0]["message"]["content"].strip()
                return scrub_output(raw, victor_name) if event_type != "season_end" else raw
    except: return "The drama continues."

# ------------- Admin Commands -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync(ctx):
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands.")
    except Exception as e: await ctx.send(f"❌ Error: {e}")

@bot.tree.command(name="mugoff_config", description="(Admin) Set Season Target.")
@app_commands.default_permissions(administrator=True)
async def mugoff_config(interaction: discord.Interaction):
    cfg = get_guild_config(interaction.guild.id)
    view = MugoffConfigView(cfg)
    embed = discord.Embed(title="⚙️ MugWar Config", description=f"Season Target: **{cfg.total_games} Games**", colour=discord.Colour.blue())
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

@bot.tree.command(name="mugoff_topic", description="(Admin) Set theme.")
@app_commands.default_permissions(administrator=True)
async def mugoff_topic(interaction: discord.Interaction):
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_reset", description="(Admin) Force-clear state.")
@app_commands.default_permissions(administrator=True)
async def mugoff_reset(interaction: discord.Interaction):
    active_games.pop(interaction.channel.id, None)
    await interaction.response.send_message("✅ State cleared.", ephemeral=True)

@bot.tree.command(name="mugwar_off", description="(Admin) End season.")
@app_commands.default_permissions(administrator=True)
async def mugwar_off(interaction: discord.Interaction):
    await interaction.response.defer()
    rows = await get_wins_for_guild(interaction.guild.id)
    if not rows: return await interaction.followup.send("No recorded wins.")
    lb, mentions = [], []
    for r in rows:
        nm = await get_display_name(interaction.guild, r['user_id'])
        lb.append(f"{nm}: {r['wins']} wins")
        mentions.append(f"<@{r['user_id']}>: {r['wins']} wins ({r['wins']*2} 🎁)")
    summary = await ai_banter("season_end", extra_context=" | ".join(lb))
    desc = f"{summary}\n\n" + "\n".join(mentions) + "\n\n*Yaeli will send you your winnings shortly!*"
    await interaction.followup.send(embed=discord.Embed(title="🏆 MugWar Season Finale", description=desc, colour=discord.Colour.gold()))
    await clear_wins_for_guild(interaction.guild.id)

@bot.tree.command(name="mugoff", description="(Admin) Start game.")
@app_commands.default_permissions(administrator=True)
async def mugoff_cmd(interaction: discord.Interaction):
    cid = interaction.channel.id
    if cid in active_games:
        if time.time() - active_games[cid].last_activity > 180: active_games.pop(cid)
        else: return await interaction.response.send_message("Lobby active.", ephemeral=True)
    await interaction.response.defer()
    cfg = get_guild_config(interaction.guild.id)
    played = await get_games_played(interaction.guild.id)
    gs = GameState(guild_id=interaction.guild.id, channel_id=cid, topic=cfg.topic, target=cfg.total_games, game_num=played+1)
    active_games[cid] = gs
    view = MugOffJoinView(gs)
    
    embed = discord.Embed(title=f"⚔️ MugWar — Game {gs.game_num}", description="Tap ⚔️ **Join Mug-Off** to enter.\nLobby closes in 60s.", colour=discord.Colour.red())
    embed.add_field(name="Players joined", value="None yet.")
    
    msg = await interaction.followup.send(embed=embed, view=view)
    
    asyncio.create_task(join_countdown_task(interaction, msg, gs, view))

# ------------- Core Logic: The Independent Timer -------------

async def fire_countdown_banter(channel, event, target, gs, title, jump_url):
    """Background task so AI slowness never stops the clock. Includes jump URL link!"""
    try:
        line = await ai_banter(event, victor_name=target, extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
        desc = f"{line}\n\nTap [**Join Mug-Off**]({jump_url}) to enter!"
        await channel.send(embed=discord.Embed(title=title, description=desc, colour=discord.Colour.red()))
    except Exception: 
        traceback.print_exc()

async def join_countdown_task(interaction, msg, gs, view):
    channel = interaction.channel
    guild = interaction.guild
    start_time = time.time()
    
    try:
        # 1. 30s Checkpoint
        while time.time() - start_time < 30:
            await asyncio.sleep(0.5)
            if gs.channel_id not in active_games: return
        asyncio.create_task(fire_countdown_banter(channel, "join_30", "This lot", gs, "⏳ 30s left!", msg.jump_url))

        # 2. 45s Checkpoint (15s left)
        while time.time() - start_time < 45:
            await asyncio.sleep(0.5)
            if gs.channel_id not in active_games: return
        asyncio.create_task(fire_countdown_banter(channel, "join_15", "You bunch", gs, "⏳ 15s left!", msg.jump_url))

        # 3. 60s Checkpoint (Game Start)
        while time.time() - start_time < 60:
            await asyncio.sleep(0.5)
            if gs.channel_id not in active_games: return

        # --- CRITICAL: LOBBY LOCK ---
        gs.started = True
        gs.last_activity = time.time()
        
        # Disable buttons in background
        async def kill_ui():
            for item in view.children:
                if isinstance(item, discord.ui.Button): item.disabled = True
            try: await msg.edit(view=view)
            except: pass
        asyncio.create_task(kill_ui())

        if len(gs.players) < 2:
            await channel.send("❌ Cancelled: Need at least 2 players.")
            active_games.pop(gs.channel_id, None)
            return

        # Prize display 
        is_test = "test" in (gs.topic or "").lower()
        prize_desc = "**Reward:** 1 WIN = 2 WL 🎁" if not is_test else "**Reward:** TEST SESSION — No Rewards."
        await channel.send(embed=discord.Embed(title="💰 Prize Pool", description=f"{prize_desc}\n**Chapter:** {guild.name}", colour=discord.Colour.gold()))
        
        # Immediate Locked-in status
        await channel.send(embed=discord.Embed(title=f"🔒 Lobby Locked — {len(gs.players)} Players", description="Calculation in progress... stay sharp.", colour=discord.Colour.red()))
        
        gs.in_loop = True
        await run_game_loop(channel, guild, gs)
        
    except Exception:
        traceback.print_exc()
        active_games.pop(gs.channel_id, None)

# ------------- Game Loop -------------

async def run_game_loop(channel, guild, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: 
                # Failsafe: If AI forgot the name, forcefully append it crossed out
                if not re.search(re.escape(name), text, re.IGNORECASE):
                    text += f" [~~{name}~~]"
                else:
                    text = re.compile(re.escape(name), re.IGNORECASE).sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)

    try:
        while len(gs.alive_ids) > 1:
            gs.last_activity = time.time()
            gs.round_number += 1
            
            revived_this_round = set()

            # Revival Interaction: Move this BEFORE sending the round header to fix visual ordering!
            if gs.dead_ids and random.random() < 0.15:
                candidates = [u for u in gs.dead_ids if u not in gs.revived_once]
                if candidates:
                    beggars = revive_beggars.get(gs.guild_id, set())
                    # Weight by rounds dead + beggars boost
                    weights = [max(1.0, (gs.round_number - gs.death_round.get(u, 0)) + (5.0 if u in beggars else 0)) for u in candidates]
                    rid = random.choices(candidates, weights=weights, k=1)[0]
                    gs.dead_ids.remove(rid); gs.alive_ids.append(rid); gs.revived_once.add(rid)
                    revived_this_round.add(rid)
                    nm = await get_display_name(guild, rid)
                    await channel.send(embed=discord.Embed(title="🩺 Revival!", description=f"**{nm}** is back from the dead!", colour=discord.Colour.green()))

            # --- PROGRESS SIGNAL: Send header IMMEDIATELY so it never gets "stuck" ---
            round_title = f"Game {gs.game_num} — Round {gs.round_number}"
            round_header = await channel.send(embed=discord.Embed(title=round_title, description="*Generating mayhem...*", colour=discord.Colour.red()))
            
            # Survival Scaling: Restored (3 kills if many players, 1 if few)
            max_ev = 3 if len(gs.alive_ids) > 12 else (2 if len(gs.alive_ids) > 7 else 1)

            # Targeting Weights (Wins + Loudness): Restored
            rows = await get_wins_for_guild(gs.guild_id)
            wins_data = {r["user_id"]: r["wins"] for r in rows}
            loud_data = loudness_tracker.get(gs.guild_id, {})
            
            round_used, round_lines = set(), []
            for _ in range(max_ev):
                pool = [u for u in gs.alive_ids if u not in round_used]
                if len(pool) < 2 or len(gs.alive_ids) <= 1: break
                
                weights = [max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0) + (loud_data.get(u, 0) * 2.0)) for u in pool]
                roll = random.random()
                
                # Protect revived players from dying in the very same round they return
                victim_pool = [u for u in pool if u not in revived_this_round]
                victim_weights = [max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0) + (loud_data.get(u, 0) * 2.0)) for u in victim_pool]
                
                if not victim_pool: break
                
                # Full Event Variety Restored
                if roll < 0.15: # Self kill
                    v_id = random.choices(victim_pool, weights=victim_weights, k=1)[0]; v_ids = [v_id]; k_id = v_id; ev = "self_kill"
                elif roll < 0.35 and len(victim_pool) >= 2 and len(pool) >= 3: # Double
                    v1 = random.choices(victim_pool, weights=victim_weights, k=1)[0]
                    rem_v = [u for u in victim_pool if u != v1]
                    rem_w = [max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0) + (loud_data.get(u, 0) * 2.0)) for u in rem_v]
                    v2 = random.choices(rem_v, weights=rem_w, k=1)[0]
                    v_ids = [v1, v2]
                    k_pool = [u for u in pool if u not in v_ids]
                    if not k_pool: break
                    k_id = random.choice(k_pool); ev = "two_kill"
                else: # Solo
                    v_id = random.choices(victim_pool, weights=victim_weights, k=1)[0]; v_ids = [v_id]
                    k_pool = [u for u in pool if u not in v_ids]
                    if not k_pool: break
                    k_id = random.choice(k_pool); ev = "solo_kill"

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

            # Update header with content
            if round_lines:
                footer = await ai_banter("status_footer", extra_context=build_banter_context(gs.channel_id, gs.topic))
                await round_header.edit(embed=discord.Embed(title=round_title, description="\n".join(round_lines), colour=discord.Colour.red()).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))
            
            await asyncio.sleep(6) # Final delay between rounds
            
        w_id = gs.alive_ids[0]
        w_nm = await get_display_name(guild, w_id)
        line = await ai_banter("winner", victor_name=w_nm, extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
        await channel.send(embed=discord.Embed(title=f"Game {gs.game_num} Winner!", description=f"👑 **{w_nm}** won!\n{line}", colour=discord.Colour.gold()))
        await record_win(gs.guild_id, w_id)
    except Exception:
        traceback.print_exc()
    finally:
        active_games.pop(gs.channel_id, None)
        if gs.guild_id in loudness_tracker: loudness_tracker[gs.guild_id].clear()

# ------------- Views & UI -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, gs):
        super().__init__(timeout=70)
        self.gs = gs
        
    @discord.ui.button(label="⚔️ Join", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        try:
            if self.gs.started: 
                return await interaction.response.send_message("Lobby closed.", ephemeral=True)
            if interaction.user.id in self.gs.players: 
                return await interaction.response.send_message("Already in.", ephemeral=True)
                
            self.gs.players.append(interaction.user.id)
            self.gs.last_activity = time.time()
            await interaction.response.send_message("Joined!", ephemeral=True)
            
            # RESTORED CLICKABLE LINKS: Use mentions instead of text names
            mentions = [f"<@{uid}>" for uid in self.gs.players]
            emb = interaction.message.embeds[0]
            emb.set_field_at(0, name="Players joined", value=", ".join(mentions) if mentions else "None yet.", inline=False)
            await interaction.message.edit(embed=emb)
        except Exception as e:
            traceback.print_exc()
            if not interaction.response.is_done():
                await interaction.response.send_message(f"❌ Error joining: {e}", ephemeral=True)

class MugoffConfigView(discord.ui.View):
    def __init__(self, cfg):
        super().__init__(timeout=60)
        self.cfg = cfg
        self.select = discord.ui.Select(options=[discord.SelectOption(label=f"{i} Games", value=str(i)) for i in [5, 10, 20, 50]])
        self.select.callback = self.update_target
        self.add_item(self.select)
        
    async def update_target(self, interaction: discord.Interaction):
        try:
            self.cfg.total_games = int(self.select.values[0])
            await interaction.response.send_message(f"✅ Target set to {self.cfg.total_games}.", ephemeral=True)
        except Exception as e:
            traceback.print_exc()
            if not interaction.response.is_done():
                await interaction.response.send_message(f"❌ Error setting target: {e}", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Theme"):
    theme_input = discord.ui.TextInput(
        label="Theme", 
        style=discord.TextStyle.paragraph, 
        placeholder="Enter the roast theme...", 
        required=True
    )
    
    async def on_submit(self, interaction: discord.Interaction):
        try:
            gid = interaction.guild_id or (interaction.guild.id if interaction.guild else 0)
            get_guild_config(gid).topic = self.theme_input.value.strip()
            await interaction.response.send_message(f"✅ Theme updated to: **{self.theme_input.value.strip()}**", ephemeral=True)
        except Exception as e:
            traceback.print_exc()
            if not interaction.response.is_done():
                await interaction.response.send_message(f"❌ Error setting theme: {e}", ephemeral=True)

@bot.event
async def on_ready():
    await init_db()
    await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
