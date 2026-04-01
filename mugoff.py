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
        await get_display_name(guild, uid)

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
    tournament_mode: bool = False
    dark_mode: bool = True # Forced default to dark humor
    survival_mode: bool = False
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
        "temperature": 1.0,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=20) as resp:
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

async def ai_banter(event_type: str, killer_name: Optional[str] = None, victim_name: Optional[str] = None, extra_context: str = "", dark_mode: bool = True) -> str:
    if not OPENAI_API_KEY: return basic_fallback_banter(event_type, killer_name, victim_name)

    if event_type == "status_footer":
        system_prompt = (
            "You are a snarky game commentator. Generate a 1-2 word vibe for the current round (e.g., 'total mayhem', 'pure tension'). "
            "STRICT: No punctuation, NO labels, NO questions. DO NOT mention 'mood', 'label', 'AI', 'OpenAI', or ask for context. Just the 1-2 words."
        )
        user_prompt = f"Game context: {extra_context if extra_context else 'An intense elimination game is happening.'}"
    else:
        # Persona locked to dark humor
        persona = (
            "You are Mug-Off, a snarky, edgy British voice. Your humor is dark, sharp, and biting. "
            "You deliver brutal roasts and snarky ego slaps. You monitor chat context and specific topics "
            "to find dirt or themes to use in your roasts."
        )
        naming = "YAELI / ELI RULE: Refer to her ONLY as 'Yaeli' or 'Eli'. NEVER use 'sugar mum' or benefactor terms."
        
        role_instruction = ""
        if event_type in ["solo_kill", "two_kill"]:
            role_instruction = (
                "IMPORTANT: User1 is the KILLER/VICTOR. User2 is the VICTIM/LOSER. "
                "Use the provided context and topic to make the roast personal, thematic, and dark. "
                "Your sentence must clearly show User1 dominating or humiliating User2."
            )
        elif event_type == "winner":
            role_instruction = "IMPORTANT: User1 is the grand winner. Roast the losers while praising the victor based on the theme and chat context."

        system_prompt = (
            f"{persona} {naming} {role_instruction} "
            "STRICT: ONE short, witty sentence (Max 25 words). No emojis. "
            "CRITICAL: Never start your sentence with 'Looks like', 'It looks like', or 'It seems'. Avoid repetitive lead-ins."
            "STRICT FORBIDDEN: Never mention being an AI, a language model, or OpenAI. Never mention 'mood label' or 'banter'."
        )
        user_prompt = f"Event: {event_type}. User1 (Killer/Victor): {killer_name}. User2 (Victim/Loser): {victim_name}. Context: {extra_context}"

    line = await call_openai_chat(system_prompt, user_prompt)
    
    forbidden_keywords = [
        "mood label", "label", "openai", "ai model", "language model", 
        "provide context", "scenario", "as an ai", "banter:", "footer:"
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

@bot.tree.command(name="mugoff_config", description="(Admin) Set MugWar mode.")
async def mugoff_config(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: 
        return await interaction.response.send_message("Admins only.", ephemeral=True)
    
    cfg = get_guild_config(interaction.guild.id)
    view = MugoffConfigView(interaction.guild.id, cfg)
    
    embed = discord.Embed(
        title="⚙️ MugWar Configuration", 
        description="Toggle MugWar season mode and set game targets below.",
        colour=mugoff_embed_colour(True)
    )
    status = "✅ Active" if cfg.tournament_mode else "❌ Disabled"
    embed.add_field(name="MugWar Status", value=f"**{status}**", inline=True)
    embed.add_field(name="Season Target", value=f"**{cfg.total_games} Games**", inline=True)

    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter theme.")
async def mugoff_topic(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugwar_off", description="(Admin) End MugWar season.")
async def mugwar_off(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    rows = await get_wins_for_guild(interaction.guild.id)
    if not rows: return await interaction.response.send_message("No wins recorded.", ephemeral=True)
    
    # Updated to show rewards (1 win = 2 gifts)
    lines = []
    for r in rows:
        wins = r['wins']
        gifts = wins * 2
        lines.append(f"<@{r['user_id']}>: {wins} wins ({gifts} 🎁)")
        
    msg = "**MugWar Season Results:**\n" + "\n".join(lines)
    await interaction.response.send_message(msg)
    await clear_wins_for_guild(interaction.guild.id)

@bot.tree.command(name="mugoff", description="Start a game.")
async def mugoff_cmd(interaction: discord.Interaction):
    if not interaction.guild: return
    if interaction.channel.id in active_games: return await interaction.response.send_message("Game running.", ephemeral=True)
    
    cfg = get_guild_config(interaction.guild.id)
    played = await get_games_played(interaction.guild.id)
    current_game = (played + 1) if cfg.tournament_mode else None
    game_cfg = GameConfig(
        dark_mode=True, tournament_mode=cfg.tournament_mode,
        survival_mode=cfg.survival_mode, topic=cfg.topic,
        total_tourney_games=cfg.total_games,
        current_game_number=current_game
    )
    gs = GameState(guild_id=interaction.guild.id, channel_id=interaction.channel.id, host_id=interaction.user.id, config=game_cfg)
    active_games[interaction.channel.id] = gs

    title = f"⚔️ MugWar — Game {current_game}" if cfg.tournament_mode else "⚔️ Mug-Off Lobby"
    embed = discord.Embed(title=title, description="Tap ⚔️ Join! Lobby closes in 60s.", colour=mugoff_embed_colour(True))
    embed.add_field(name="Players joined", value="None yet.")
    
    view = MugOffJoinView(gs)
    await interaction.response.send_message(embed=embed, view=view)
    view.message = await interaction.original_response()
    asyncio.create_task(join_countdown_task(interaction.channel, view, gs))

# ------------- Logic Loops -------------

async def join_countdown_task(channel, view, gs):
    try:
        for sec in [30, 15]:
            await asyncio.sleep(22)
            if gs.started: break
            
            line = await ai_banter(f"join_{sec}", extra_context=build_banter_context(channel, gs.config.topic))
            
            title = f"⏳ Lobby Open! ({sec}s)"
            if gs.config.tournament_mode: title = f"⏳ MugWar Game {gs.config.current_game_number} ({sec}s)"
            
            embed = discord.Embed(title=title, description=f"{line}\n\nTap **[⚔️ Join Mug-Off]({view.message.jump_url})** to enter.", colour=mugoff_embed_colour(True))
            await channel.send(embed=embed)

        await asyncio.sleep(15)
        view.locked = True; gs.started = True
        for child in view.children: child.disabled = True
        if view.message: await view.message.edit(view=view)
        
        if len(gs.players) < 2:
            await channel.send("❌ Not enough players.")
            return

        await pre_cache_members(channel.guild, gs.players)

        if gs.config.tournament_mode:
            await channel.send(embed=discord.Embed(title="💰 Prize Pool", description=f"**Reward:** 1 WIN = 2 WL 🎁\n**Chapter:** {channel.guild.name}", colour=mugoff_embed_colour(True)))

        target_name = await get_display_name(channel.guild, random.choice(gs.players))
        locked_line = await ai_banter("players_locked", killer_name=target_name, extra_context=f"Theme: {gs.config.topic}")
        
        title = f"🔒 Game {gs.config.current_game_number} Locked" if gs.config.tournament_mode else "🔒 Lobby Locked"
        await channel.send(embed=discord.Embed(title=title, description=f"**{len(gs.players)} locked in.**\n{locked_line}", colour=mugoff_embed_colour(True)))
        
        await run_game_loop(channel, gs)
    finally:
        if not gs.started or len(gs.players) < 2:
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
            loud_data = loudness_tracker.get(guild.id, {})

            def get_weight(uid: int) -> float:
                return max(1.0, 10.0 + (wins_data.get(uid, 0) * 5.0) - (loud_data.get(uid, 0) * 2.0))

            alive_pool = list(gs.alive_ids); random.shuffle(alive_pool)
            round_used = set(); round_lines = []
            
            if len(alive_pool) > 12:
                max_ev = 3
            elif len(alive_pool) > 7:
                max_ev = 2
            else:
                max_ev = 1

            for _ in range(max_ev):
                eligible = [u for u in alive_pool if u not in round_used]
                if len(eligible) < 2 or len(gs.alive_ids) <= 1: break
                
                roll = random.random()
                weights = [get_weight(u) for u in eligible]

                if roll < 0.15: # Self kill
                    k_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [k_id]; ev = "self_kill"
                elif roll < 0.35 and len(eligible) >= 3: # Two kill
                    v1 = random.choices(eligible, weights=weights, k=1)[0]
                    rem = [u for u in eligible if u != v1]; v2 = random.choices(rem, weights=[get_weight(u) for u in rem], k=1)[0]
                    v_ids = [v1, v2]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "two_kill"
                else: # Solo kill
                    v_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [v_id]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "solo_kill"

                k_nm = await get_display_name(guild, k_id)
                v_nms = [await get_display_name(guild, v) for v in v_ids]

                for vid in v_ids:
                    if vid in gs.alive_ids:
                        gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                banter = await ai_banter(ev, k_nm, " and ".join(v_nms), build_banter_context(channel, gs.config.topic))
                round_lines.append(f" | {strike_names(banter, v_nms)}")
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", extra_context=build_banter_context(channel, gs.config.topic))
                title = f"Game {gs.config.current_game_number} — Round {gs.round_number}" if gs.config.tournament_mode else f"Round {gs.round_number}"
                await channel.send(embed=discord.Embed(title=title, description="\n".join(round_lines), colour=mugoff_embed_colour(True)).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))

        await handle_end(channel, gs)

    except Exception as e:
        print(f"STUCK FIX: {e}"); traceback.print_exc()
        await channel.send("⚠️ The loop glitched. Resetting.")
    finally:
        active_games.pop(gs.channel_id, None)
        loudness_tracker.get(gs.guild_id, {}).clear()

async def do_revive(channel, gs):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates: return
    beggars = revive_beggars.get(gs.guild_id, set())
    weights = [max(1.0, 8.0 - gs.death_round.get(u, gs.round_number)) + (3.0 if u in beggars else 0) for u in candidates]
    rid = random.choices(candidates, weights=weights, k=1)[0]
    gs.dead_ids.remove(rid); gs.alive_ids.append(rid); gs.revived_once.add(rid)
    nm = await get_display_name(channel.guild, rid)
    banter = await ai_banter("revival", nm, extra_context=f"Theme: {gs.config.topic}")
    await channel.send(embed=discord.Embed(title="🩺 Revival!", description=f"**{nm}** is back!\n{banter}", colour=mugoff_embed_colour(True)))

async def handle_end(channel, gs):
    if not gs.alive_ids: return
    w_id = gs.alive_ids[0]; w_nm = await get_display_name(channel.guild, w_id)
    banter = await ai_banter("winner", w_nm, extra_context=f"Theme: {gs.config.topic}")
    await channel.send(embed=discord.Embed(title="Winner!", description=f"👑 **{w_nm}** won!\n{banter}", colour=discord.Colour.gold()))
    if gs.config.tournament_mode:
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
    async def join(self, interaction, button):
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
        
        # Combined MugWar Dropdown
        self.mugwar_select = discord.ui.Select(
            placeholder="MugWar Mode...",
            options=[
                discord.SelectOption(label="MugWar On", value="on", emoji="⚔️", description="Enables Tournament & Survival mode", default=cfg.tournament_mode),
                discord.SelectOption(label="MugWar Off", value="off", emoji="❌", description="Disables season features", default=not cfg.tournament_mode)
            ],
            row=0
        )
        self.mugwar_select.callback = self.update_mugwar
        self.add_item(self.mugwar_select)

        # Target Dropdown
        self.target_select = discord.ui.Select(
            placeholder="Season Target...",
            options=[
                discord.SelectOption(label=f"{i} Games", value=str(i), emoji="🎯", default=(cfg.total_games == i)) 
                for i in [5, 10, 15, 20, 25, 30, 40, 50]
            ],
            row=1
        )
        self.target_select.callback = self.update_target
        self.add_item(self.target_select)

    async def update_mugwar(self, interaction: discord.Interaction):
        is_on = self.mugwar_select.values[0] == "on"
        self.cfg.tournament_mode = is_on
        self.cfg.survival_mode = is_on
        status = "Enabled" if is_on else "Disabled"
        await interaction.response.send_message(f"✅ MugWar mode **{status}**.", ephemeral=True)

    async def update_target(self, interaction: discord.Interaction):
        self.cfg.total_games = int(self.target_select.values[0])
        await interaction.response.send_message(f"✅ MugWar season target set to **{self.cfg.total_games}** games.", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Banter Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph, required=False)
    async def on_submit(self, interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Topic updated.", ephemeral=True)

@bot.event
async def on_ready():
    await init_db()
    for guild in bot.guilds:
        try:
            await guild.chunk()
        except:
            pass
    await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
