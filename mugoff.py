import os
import asyncio
import random
import sqlite3
import re
import traceback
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
if not OPENAI_API_KEY:
    print("WARNING: OPENAI_API_KEY not set. Mug-Off banter will fall back to basic lines.")

MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")
TOTAL_TOURNEY_GAMES = int(os.getenv("MUGOFF_TOTAL_GAMES", "10"))

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)

# ------------- Member Cache & Retrieval (CRITICAL STUCK FIX) -------------

member_name_cache = {}

async def pre_cache_members(guild, user_ids: List[int]):
    """Fetch all players once at the start to avoid rate-limit crashes during the game."""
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

# ------------- DB helpers (NON-BLOCKING FIX USING BUILT-IN SQLITE) -------------

def _sync_init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS wins (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                wins     INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        con.commit()

async def init_db():
    await asyncio.to_thread(_sync_init_db)

def _sync_record_win(guild_id, user_id, amount):
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            INSERT INTO wins (guild_id, user_id, wins)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET wins = wins + excluded.wins
            """,
            (guild_id, user_id, amount),
        )
        con.commit()

async def record_win(guild_id: int, user_id: int, amount: int = 1):
    await asyncio.to_thread(_sync_record_win, guild_id, user_id, amount)

def _sync_get_wins(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute("SELECT user_id, wins FROM wins WHERE guild_id=? ORDER BY wins DESC", (guild_id,))
        return [dict(row) for row in cur.fetchall()]

async def get_wins_for_guild(guild_id: int):
    return await asyncio.to_thread(_sync_get_wins, guild_id)

def _sync_clear_wins(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.execute("DELETE FROM wins WHERE guild_id=?", (guild_id,))
        con.commit()

async def clear_wins_for_guild(guild_id: int):
    await asyncio.to_thread(_sync_clear_wins, guild_id)

def _sync_get_games_played(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute("SELECT COALESCE(SUM(wins),0) AS total FROM wins WHERE guild_id=?", (guild_id,))
        row = cur.fetchone()
        return int(row["total"]) if row else 0

async def get_games_played(guild_id: int) -> int:
    return await asyncio.to_thread(_sync_get_games_played, guild_id)

# ------------- Per-guild config & runtime state -------------

@dataclass
class GuildConfig:
    tournament_mode: bool = True # LOCKED to Tournament
    dark_mode: bool = True       # LOCKED to Dark
    survival_mode: bool = True   # LOCKED to Survival
    topic: str = ""
    news_channel_id: Optional[int] = None
    total_games: int = 10

guild_configs: Dict[int, GuildConfig] = {}

def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id not in guild_configs:
        guild_configs[guild_id] = GuildConfig()
    return guild_configs[guild_id]

news_channels: Dict[int, int] = {}
guild_news_context: Dict[int, str] = {}
chat_buffers: Dict[int, List[str]] = {}
MAX_CHAT_LINES = 20

revive_beggars: Dict[int, Set[int]] = {}
loudness_tracker: Dict[int, Dict[int, int]] = {}

# ------------- Game state -------------

@dataclass
class GameConfig:
    dark_mode: bool
    tournament_mode: bool
    survival_mode: bool
    topic: str
    total_tourney_games: int
    current_game_number: Optional[int] = None

@dataclass
class GameState:
    guild_id: int
    channel_id: int
    host_id: int
    config: GameConfig
    players: List[int] = field(default_factory=list)
    alive_ids: List[int] = field(default_factory=list)
    dead_ids: List[int] = field(default_factory=list)
    round_number: int = 0
    death_round: Dict[int, int] = field(default_factory=dict)
    revived_once: Set[int] = field(default_factory=set)
    revive_shield: Set[int] = field(default_factory=set)
    started: bool = False
    in_loop: bool = False
    used_banter: List[str] = field(default_factory=list) # MEMORY FIX: Track used lines

active_games: Dict[int, GameState] = {}

# ------------- Utility & Message Tracking -------------

def mugoff_embed_colour(dark: bool):
    return discord.Colour.from_rgb(45, 0, 0) if dark else discord.Colour.blue()

def build_banter_context(channel, topic=""):
    """Retrieves recent chat history and configured topic to give OpenAI 'ammo'."""
    lines = chat_buffers.get(channel.id, [])
    context_parts = []
    
    if topic:
        context_parts.append(f"THEME/TOPIC: {topic}")
        if "test" in topic.lower():
            context_parts.append("NOTE: This is a TEST game. Roast them for playing for zero stakes, but VARY your jokes. Don't mention participation trophies every time.")
    
    if lines:
        context_parts.append("Recent Chat History: " + " | ".join(lines[-10:]))
    else:
        context_parts.append("The lobby is quiet, but the tension is high.")
        
    return " ".join(context_parts)

@bot.event
async def on_message(message: discord.Message):
    """Listens to chats and records them for future AI roasts."""
    if message.author.bot:
        return

    # Don't record command usage
    if message.content.startswith("!") or message.content.startswith("/"):
        await bot.process_commands(message)
        return

    # Update the chat buffer for this channel
    if message.channel.id not in chat_buffers:
        chat_buffers[message.channel.id] = []
    
    # Store simplified message: "User: Message"
    entry = f"{message.author.display_name}: {message.content}"
    chat_buffers[message.channel.id].append(entry)

    # Keep buffer limited
    if len(chat_buffers[message.channel.id]) > MAX_CHAT_LINES:
        chat_buffers[message.channel.id].pop(0)

    await bot.process_commands(message)

# ------------- OpenAI HTTP helper -------------

async def call_openai_chat(system_prompt: str, user_prompt: str) -> Optional[str]:
    if not OPENAI_API_KEY:
        return None

    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        "max_tokens": 150, 
        "temperature": 1.1, # Slightly higher temperature for more variety
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=12) as resp:
                if resp.status != 200: return None
                data = await resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except:
        return None

def basic_fallback_banter(event_type: str, killer_name: Optional[str] = None, victim_name: Optional[str] = None) -> str:
    k = killer_name or "Someone"
    v = victim_name or "the lobby"
    
    if event_type == "status_footer":
        return random.choice(["pure chaos", "ego check", "rising heat", "messy lobby", "absolute tension", "drama central"])

    if event_type.startswith("join_"):
        return random.choice([
            "Tap in before the swords lock.", "miss the entry, miss the drama.", 
            "The lobby is heating up.", "Last call for the brave."
        ])
    if event_type == "solo_kill":
        return f"{k} served {v} a reality check they weren't ready for."
    if event_type == "two_kill":
        return f"{k} wiped {v} in one go. Total carnage."
    if event_type == "self_kill":
        return f"{k} managed to mug themself off. Absolute embarrassment."
    if event_type == "players_locked":
        return f"The entry gate is shut. {k} looks like an easy target."
    
    return f"{k} just caused absolute chaos on purpose."

async def ai_banter(event_type: str, killer_name: Optional[str] = None, victim_name: Optional[str] = None, extra_context: str = "", dark_mode: bool = True, used_lines: List[str] = None) -> str:
    if not OPENAI_API_KEY: return basic_fallback_banter(event_type, killer_name, victim_name)

    if event_type == "status_footer":
        system_prompt = (
            "You are a snarky game commentator. Generate a 1-2 word vibe for the current round (e.g., 'total mayhem', 'pure tension'). "
            "STRICT: No punctuation, NO labels, NO questions. DO NOT mention 'mood', 'label', 'AI', 'OpenAI', or ask for context. Just the 1-2 words."
        )
        user_prompt = f"Game context: {extra_context if extra_context else 'An intense elimination game is happening.'}"
    else:
        persona = (
            "You are Mug-Off, a snarky, edgy British voice. Your humor is dark, sharp, and biting. "
            "You deliver brutal roasts and snarky ego slaps. You monitor chat context and topics "
            "to find dirt to use in your roasts."
        )
        naming = "YAELI / ELI RULE: Refer to her ONLY as 'Yaeli' or 'Eli'. NEVER use 'sugar mum' or benefactor terms."
        
        role_instruction = ""
        if event_type in ["solo_kill", "two_kill"]:
            role_instruction = (
                f"IMPORTANT: The winner of this event is {killer_name}. The loser is {victim_name}. "
                f"Humiliate {victim_name} brutally. Use the context and topic to make it personal. "
                "NEVER use placeholders like 'User1' or 'User2'."
            )
        elif event_type == "winner":
            role_instruction = f"IMPORTANT: {killer_name} is the grand winner. Praise them snarkily while roasting everyone else. NEVER use placeholders like 'User1'."
        elif event_type == "season_end":
            role_instruction = "IMPORTANT: This is the end of the entire MugWar season. Roast the top players listed in the context brutally. NEVER use placeholders like 'User1'."

        # VARIETY FIX: Explicitly forbid repetition and participation trophy cliches
        variety_instruction = (
            "CRITICAL: Be original. NEVER repeat concepts, phrasing, or metaphors you've used recently. "
            "STRICT BAN: Do NOT use phrases like 'participation trophy', 'ambition of a soggy biscuit', or 'absolute mediocrity'. "
            "If this is a TEST game, find NEW ways to call them losers for playing a trial."
        )

        history_str = ""
        if used_lines:
            history_str = "Recently used jokes (DO NOT REPEAT THESE): " + " | ".join(used_lines[-5:])

        system_prompt = (
            f"{persona} {naming} {role_instruction} {variety_instruction} {history_str} "
            "STRICT: ONE short, witty sentence (Max 25 words). No emojis. "
            "CRITICAL: Always use the actual names provided. NEVER output 'User1' or 'User2'. "
            "CRITICAL: Never start your sentence with 'Looks like', 'It looks like', or 'It seems'. Avoid repetitive lead-ins."
            "STRICT FORBIDDEN: Never mention being an AI, a language model, or OpenAI."
        )
        
        prompt_details = [f"Event: {event_type}"]
        if killer_name: prompt_details.append(f"Victor Name: {killer_name}")
        if victim_name: prompt_details.append(f"Loser Name: {victim_name}")
        prompt_details.append(f"Context: {extra_context}")
        
        user_prompt = ". ".join(prompt_details)

    try:
        line = await asyncio.wait_for(call_openai_chat(system_prompt, user_prompt), timeout=15)
    except:
        line = None
    
    forbidden_keywords = [
        "mood label", "label", "openai", "ai model", "language model", 
        "provide context", "scenario", "as an ai", "banter:", "footer:", "user1", "user2"
    ]
    
    if not line or any(word in line.lower() for word in forbidden_keywords) or (event_type == "status_footer" and len(line.split()) > 4):
        return basic_fallback_banter(event_type, killer_name, victim_name)

    if line:
        pattern = re.compile(r"^(it )?(looks|seems) like ", re.IGNORECASE)
        if pattern.match(line):
            line = pattern.sub("", line).strip()
            if line:
                line = line[0].upper() + line[1:]
    
    return line

# ------------- Commands -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync(ctx):
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands. Try `/` now.")
    except Exception as e:
        await ctx.send(f"❌ Sync error: {e}")

@bot.tree.command(name="mugoff_config", description="(Admin) Set Season Target.")
@app_commands.default_permissions(administrator=True)
async def mugoff_config(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    cfg = get_guild_config(interaction.guild.id)
    view = MugoffConfigView(interaction.guild.id, cfg)
    
    embed = discord.Embed(
        title="⚙️ MugWar Configuration", 
        description="Select the season game target. MugWar and Dark Mode are permanently enabled.",
        colour=mugoff_embed_colour(True)
    )
    embed.add_field(name="MugWar Status", value="**✅ Permanently Active**", inline=True)
    embed.add_field(name="Season Target", value=f"**{cfg.total_games} Games**", inline=True)

    await interaction.followup.send(embed=embed, view=view)

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter theme.")
@app_commands.default_permissions(administrator=True)
async def mugoff_topic(interaction: discord.Interaction):
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_reset", description="(Admin) Force-clear a stuck game state in this channel.")
@app_commands.default_permissions(administrator=True)
async def mugoff_reset(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    if interaction.channel.id in active_games:
        active_games.pop(interaction.channel.id)
        await interaction.followup.send("✅ Game state cleared. You can start a new game now.")
    else:
        await interaction.followup.send("❌ No active game found in this channel.")

@bot.tree.command(name="mugwar_off", description="(Admin) End MugWar season.")
@app_commands.default_permissions(administrator=True)
async def mugwar_off(interaction: discord.Interaction):
    await interaction.response.defer()
    cfg = get_guild_config(interaction.guild.id)
    is_test = "test" in (cfg.topic or "").lower()
    
    rows = await get_wins_for_guild(interaction.guild.id)
    if not rows: 
        return await interaction.followup.send("No wins recorded. Boring.")
    
    lines = []
    lb_text_for_ai = []
    for r in rows:
        wins = r['wins']
        gifts = wins * 2
        reward_str = f"({gifts} 🎁)" if not is_test else "(Test Session - No Rewards)"
        lines.append(f"<@{r['user_id']}>: {wins} wins {reward_str}")
        u_name = await get_display_name(interaction.guild, r['user_id'])
        lb_text_for_ai.append(f"{u_name}: {wins} wins")
        
    final_summary = await ai_banter("season_end", extra_context=f"Leaderboard: {' | '.join(lb_text_for_ai)}. Mode: {'Test' if is_test else 'Real'}. Topic: {cfg.topic}")
    
    embed = discord.Embed(
        title="🏆 MugWar Season Finale",
        description=f"**{final_summary}**\n\n" + "\n".join(lines),
        colour=discord.Colour.gold()
    )
    
    if is_test:
        test_footers = [
            "This was a test, you absolute mugs. Eli is keeping the gifts and laughing at your effort.",
            "You lot sweated for a test? Pathetic. Eli has zero intentions of rewarding this circus.",
            "Test over. You fought for air. Eli is impressed by your collective stupidity.",
            "Zero stakes, zero rewards, and you still played like your souls depended on it. Embarrassing."
        ]
        embed.set_footer(text=random.choice(test_footers))
    else:
        real_footers = [
            "Eli is opening her wallet for you lot. Try to act like you've seen money before.",
            "Eli will be dropping your blood money shortly. Try not to spend it all on therapy.",
            "The bank of Eli is opening. Don't trip over each other on the way to collect.",
            "Eli will be dropping the rewards for the legends shortly. Try to look grateful for once."
        ]
        embed.set_footer(text=random.choice(real_footers))
    
    await interaction.followup.send(embed=embed)
    await clear_wins_for_guild(interaction.guild.id)

@bot.tree.command(name="mugoff", description="(Admin) Start a game.")
@app_commands.default_permissions(administrator=True)
async def mugoff_cmd(interaction: discord.Interaction):
    if not interaction.guild: return
    if interaction.channel.id in active_games: 
        return await interaction.followup.send("Game already running in this channel.", ephemeral=True)
    
    await interaction.response.defer()
    
    cfg = get_guild_config(interaction.guild.id)
    played = await get_games_played(interaction.guild.id)
    current_game = (played + 1)
    
    game_cfg = GameConfig(
        dark_mode=True, tournament_mode=True,
        survival_mode=True, topic=cfg.topic,
        total_tourney_games=cfg.total_games,
        current_game_number=current_game
    )
    gs = GameState(guild_id=interaction.guild.id, channel_id=interaction.channel.id, host_id=interaction.user.id, config=game_cfg)
    active_games[interaction.channel.id] = gs

    title = f"⚔️ MugWar — Game {current_game}"
    embed = discord.Embed(title=title, description="Tap ⚔️ Join! Lobby closes in 60s.", colour=mugoff_embed_colour(True))
    embed.add_field(name="Players joined", value="None yet.")
    
    view = MugOffJoinView(gs)
    await interaction.followup.send(embed=embed, view=view)
    view.message = await interaction.original_followup()
    asyncio.create_task(join_countdown_task(interaction.channel, view, gs))

# ------------- Logic Loops -------------

async def join_countdown_task(channel, view, gs):
    try:
        for sleep_dur, sec_label in [(22, 30), (15, 15)]:
            await asyncio.sleep(sleep_dur)
            if gs.started: return
            
            line = await ai_banter(f"join_{sec_label}", extra_context=build_banter_context(channel, gs.config.topic), used_lines=gs.used_banter)
            if line: gs.used_banter.append(line)
            
            title = f"⏳ MugWar Game {gs.config.current_game_number} ({sec_label}s)"
            embed = discord.Embed(title=title, description=f"{line}\n\nTap **[⚔️ Join Mug-Off]({view.message.jump_url})** to enter.", colour=mugoff_embed_colour(True))
            await channel.send(embed=embed)

        await asyncio.sleep(15)
        view.locked = True; gs.started = True
        for child in view.children: child.disabled = True
        if view.message: 
            try: await view.message.edit(view=view)
            except: pass
        
        if len(gs.players) < 2:
            await channel.send("❌ Not enough players.")
            return

        await pre_cache_members(channel.guild, gs.players)
        is_test = "test" in (gs.config.topic or "").lower()
        prize_desc = "**Reward:** 1 WIN = 2 WL 🎁" if not is_test else "**Reward:** TEST GAME — No Rewards."
        await channel.send(embed=discord.Embed(title="💰 Prize Pool", description=f"{prize_desc}\n**Chapter:** {channel.guild.name}", colour=mugoff_embed_colour(True)))

        target_name = await get_display_name(channel.guild, random.choice(gs.players))
        locked_line = await ai_banter("players_locked", killer_name=target_name, extra_context=f"Theme: {gs.config.topic}", used_lines=gs.used_banter)
        if locked_line: gs.used_banter.append(locked_line)
        
        await channel.send(embed=discord.Embed(title=f"🔒 Game {gs.config.current_game_number} Locked", description=f"**{len(gs.players)} locked in.**\n{locked_line}", colour=mugoff_embed_colour(True)))
        
        gs.in_loop = True
        await run_game_loop(channel, gs)
    except Exception:
        traceback.print_exc()
        await channel.send("⚠️ An error occurred during setup. Clearing game state.")
    finally:
        if not gs.in_loop:
            active_games.pop(gs.channel_id, None)

async def run_game_loop(channel, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: 
                pattern = re.compile(re.escape(name), re.IGNORECASE)
                text = pattern.sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)
    guild = channel.guild

    try:
        while len(gs.alive_ids) > 1:
            await asyncio.sleep(6)
            gs.round_number += 1
            if gs.dead_ids and random.random() < 0.15:
                await do_revive(channel, gs)
                await asyncio.sleep(3)

            rows = await get_wins_for_guild(guild.id)
            wins_data = {r["user_id"]: r["wins"] for r in rows}
            alive_pool = list(gs.alive_ids); random.shuffle(alive_pool)
            round_used, round_lines = set(), []
            
            max_ev = 3 if len(alive_pool) > 12 else (2 if len(alive_pool) > 7 else 1)

            for _ in range(max_ev):
                eligible = [u for u in alive_pool if u not in round_used]
                if len(eligible) < 2 or len(gs.alive_ids) <= 1: break
                
                roll = random.random()
                weights = [max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0)) for u in eligible]

                if roll < 0.15: # Self kill
                    k_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [k_id]; ev = "self_kill"
                elif roll < 0.35 and len(eligible) >= 3: # Two kill
                    v1 = random.choices(eligible, weights=weights, k=1)[0]
                    rem = [u for u in eligible if u != v1]; v2 = random.choices(rem, weights=[max(1.0, 10.0 + (wins_data.get(u, 0) * 5.0)) for u in rem], k=1)[0]
                    v_ids = [v1, v2]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "two_kill"
                else: # Solo kill
                    v_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [v_id]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "solo_kill"

                k_nm = await get_display_name(guild, k_id)
                v_nms = [await get_display_name(guild, v) for v in v_ids]

                for vid in v_ids:
                    if vid in gs.alive_ids:
                        gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                banter = await ai_banter(ev, k_nm, " and ".join(v_nms), build_banter_context(channel, gs.config.topic), used_lines=gs.used_banter)
                if banter:
                    gs.used_banter.append(banter)
                    round_lines.append(f" | {strike_names(banter, v_nms)}")
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", extra_context=build_banter_context(channel, gs.config.topic))
                await channel.send(embed=discord.Embed(title=f"Game {gs.config.current_game_number} — Round {gs.round_number}", description="\n".join(round_lines), colour=mugoff_embed_colour(True)).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))

        await handle_end(channel, gs)
    except Exception:
        traceback.print_exc()
        await channel.send("⚠️ The loop glitched. Resetting.")
    finally:
        active_games.pop(gs.channel_id, None)

async def do_revive(channel, gs):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates: return
    rid = random.choice(candidates)
    gs.dead_ids.remove(rid); gs.alive_ids.append(rid); gs.revived_once.add(rid)
    nm = await get_display_name(channel.guild, rid)
    banter = await ai_banter("revival", nm, extra_context=f"Theme: {gs.config.topic}", used_lines=gs.used_banter)
    if banter: gs.used_banter.append(banter)
    await channel.send(embed=discord.Embed(title="🩺 Revival!", description=f"**{nm}** is back!\n{banter}", colour=mugoff_embed_colour(True)))

async def handle_end(channel, gs):
    if not gs.alive_ids: return
    w_id = gs.alive_ids[0]; w_nm = await get_display_name(channel.guild, w_id)
    banter = await ai_banter("winner", w_nm, extra_context=f"Theme: {gs.config.topic}", used_lines=gs.used_banter)
    await channel.send(embed=discord.Embed(title="Winner!", description=f"👑 **{w_nm}** won!\n{banter}", colour=discord.Colour.gold()))
    await record_win(gs.guild_id, w_id)
    rows = await get_wins_for_guild(gs.guild_id)
    lb = "\n".join([f"**{await get_display_name(channel.guild, r['user_id'])}**: {r['wins']}" for r in rows[:5]])
    await channel.send(embed=discord.Embed(title="👑 Leaderboard", description=lb, colour=discord.Colour.gold()))

# ------------- Views & UI -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, gs):
        super().__init__(timeout=None)
        self.gs = gs; self.message = None; self.locked = False
    @discord.ui.button(label="⚔️ Join", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button):
        if self.locked: return await interaction.response.send_message("Closed.", ephemeral=True)
        if interaction.user.id in self.gs.players: return await interaction.response.send_message("Already in.", ephemeral=True)
        self.gs.players.append(interaction.user.id); await interaction.response.send_message("Joined!", ephemeral=True)
        if self.message:
            names = [await get_display_name(interaction.guild, uid) for uid in self.gs.players]
            embed = self.message.embeds[0]; embed.set_field_at(0, name="Players joined", value=", ".join(names), inline=False)
            await self.message.edit(embed=embed)

class MugoffConfigView(discord.ui.View):
    def __init__(self, guild_id: int, cfg: GuildConfig):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.cfg = cfg
        self.target_select = discord.ui.Select(
            placeholder="Season Target...",
            options=[
                discord.SelectOption(label=f"{i} Games", value=str(i), emoji="🎯", default=(cfg.total_games == i)) 
                for i in [5, 10, 15, 20, 25, 30, 40, 50]
            ],
            row=0
        )
        self.target_select.callback = self.update_target
        self.add_item(self.target_select)

    async def update_target(self, interaction: discord.Interaction):
        self.cfg.total_games = int(self.target_select.values[0])
        await interaction.response.send_message(f"✅ MugWar season target set to **{self.cfg.total_games}** games.", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Banter Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph, required=False)
    async def on_submit(self, interaction: discord.Interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Topic updated.", ephemeral=True)

@bot.event
async def on_ready():
    await init_db()
    for guild in bot.guilds:
        asyncio.create_task(guild.chunk())
    await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
