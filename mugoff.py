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

# ------------- Member Cache (Rate Limit Fix) -------------

member_name_cache = {}

async def get_display_name(guild, user_id):
    """Efficiently get a member's name using cache and multiple fallbacks to prevent loop crashes."""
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

# ------------- DB helpers -------------

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    con = db(); cur = con.cursor()
    cur.execute(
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
    con.close()

def record_win(guild_id: int, user_id: int, amount: int = 1):
    con = db(); cur = con.cursor()
    cur.execute(
        """
        INSERT INTO wins (guild_id, user_id, wins)
        VALUES (?, ?, ?)
        ON CONFLICT(guild_id, user_id)
        DO UPDATE SET wins = wins + excluded.wins
        """,
        (guild_id, user_id, amount),
    )
    con.commit()
    con.close()

def get_wins_for_guild(guild_id: int):
    con = db(); cur = con.cursor()
    cur.execute("SELECT user_id, wins FROM wins WHERE guild_id=? ORDER BY wins DESC", (guild_id,))
    rows = cur.fetchall()
    con.close()
    return rows

def clear_wins_for_guild(guild_id: int):
    con = db(); cur = con.cursor()
    cur.execute("DELETE FROM wins WHERE guild_id=?", (guild_id,))
    con.commit()
    con.close()

def get_games_played(guild_id: int) -> int:
    con = db(); cur = con.cursor()
    cur.execute("SELECT COALESCE(SUM(wins),0) AS total FROM wins WHERE guild_id=?", (guild_id,))
    row = cur.fetchone()
    con.close()
    return int(row["total"]) if row else 0

# ------------- Per-guild config & runtime state -------------

@dataclass
class GuildConfig:
    tournament_mode: bool = False
    dark_mode: bool = False
    survival_mode: bool = False
    topic: str = ""
    news_channel_id: Optional[int] = None
    total_games: Optional[int] = None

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

# ------------- Colours -------------

def mugoff_embed_colour(dark_mode: bool) -> discord.Colour:
    return discord.Colour.dark_purple() if dark_mode else discord.Colour.gold()

# ------------- OpenAI HTTP helper -------------

async def call_openai_chat(system_prompt: str, user_prompt: str) -> Optional[str]:
    if not OPENAI_API_KEY:
        return None

    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENAI_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 150, 
        "temperature": 1.05,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=25) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except Exception:
        return None

def basic_fallback_banter(event_type: str,
                          killer_name: Optional[str] = None,
                          victim_name: Optional[str] = None) -> str:
    """Non-AI backup banter with variety for all restored features."""
    k = killer_name or "Someone"
    v = victim_name or "the lobby"

    if event_type == "solo_kill":
        return random.choice([
            f"{k} deleted {v} from the round. Silence.",
            f"{k} served {v} a reality check.",
            f"{k} moved {v} into the recycling bin."
        ])
    if event_type == "two_kill":
        return f"{k} wiped {v} in one go. Total carnage."
    if event_type == "self_kill":
        return f"{k} managed to mug themself off. Impressive."
    if event_type in ("winner", "tournament_winner"):
        return f"{k} walks away with the crown while everyone else stays mad."
    if event_type == "revival":
        return f"{k} escaped the graveyard. The drama isn't finished."
    if event_type == "players_locked":
        return f"The swords are locked. {k} is in the crosshairs."
    if event_type == "prize_pool":
        return "This victory hits harder than any runner-up pretending to be relevant."
    
    # Variety for countdown events (Fix for image_42e101.png)
    if event_type.startswith("join_"):
        return random.choice([
            "Hit the sword before the gate slams.",
            "Tap in or miss the drama.",
            "Lobby's heating up. Get in now.",
            "Don't be a spectator. Join the chaos."
        ])

    return f"{k} just caused absolute chaos on purpose."

# ------------- Banter generator -------------

async def ai_banter(
    event_type: str,
    killer_name: Optional[str] = None,
    victim_name: Optional[str] = None,
    extra_context: str = "",
    dark_mode: bool = False,
    tournament: bool = False,
) -> str:
    # Only cheap stuff we keep as non-AI
    LIGHT_EVENTS = {"prize_pool"}
    if event_type in LIGHT_EVENTS:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    if not OPENAI_API_KEY:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    flags = [f"event_type={event_type}"]
    if killer_name: flags.append(f"name1={killer_name}")
    if victim_name: flags.append(f"name2={victim_name}")
    if dark_mode: flags.append("mode=ap_plus")
    if tournament: flags.append("mode=tournament")
    if extra_context: flags.append(f"context={extra_context}")
    ctx_str = " | ".join(flags)

    # Negative constraints added to fix "Footer Status" hallucinations (Fix for image_4113de.png)
    common_persona = (
        "You are Mug-Off, a snarky British voice for a Discord game. "
        "STRICT LIMIT: ONE short, witty sentence. Maximum 25 words. No emojis.\n"
        "STRICT FORBIDDEN: Do NOT include labels like 'Footer mode:', 'Footer Status:', 'Banter:', 'Banter line:', or metadata in your response. "
        "Never use the word 'ROAST' or 'ROASTING'. Just provide the witty dialogue.\n"
    )

    if dark_mode:
        system_prompt = f"{common_persona} Dark AP+ Mode: Sultry, teasing, flirtatious with double meanings. PG-13 only."
    else:
        system_prompt = (
            f"{common_persona} Normal Mode: Snarky ego slaps, IMVU/Discord drama vibes.\n"
            "YAELI / ELI RULE: Refer to her ONLY as 'Yaeli' or 'Eli'. NEVER use 'sugar mum' or benefactor terms."
        )

    user_prompt = f"Context: {ctx_str}.\nMood label? 1-2 words only. Main event? 1 complete witty sentence. Do not mention the word roast."

    line = await call_openai_chat(system_prompt, user_prompt)
    if not line: return basic_fallback_banter(event_type, killer_name, victim_name)

    if "\n" in line: line = line.split("\n", 1)[0].strip()

    # Post-processing filter to strip hallucinated metadata (Fix for image_4113de.png)
    for meta in ["Footer status:", "Footer mode:", "Banter:", "Banter line:", "Label:", "Mood:"]:
        if line.lower().startswith(meta.lower()):
            line = line[len(meta):].strip()

    if event_type == "status_footer":
        for ch in [".", "!", "?", ",", ";", ":", "'", "\"", "-", "—"]:
            line = line.replace(ch, "")
        words = [w for w in line.split() if w.lower() not in ["footer", "status", "mode", "label", "mood", "roast", "roasting"]]
        return " ".join(words[:2]) if words else "pure chaos"

    return line

# ------------- Context builder -------------

def build_banter_context(source, *, include_chat: bool = True) -> str:
    guild = getattr(source, "guild", None)
    channel = getattr(source, "channel", None)
    if isinstance(source, discord.TextChannel): channel = source; guild = source.guild
    if isinstance(source, discord.Guild): guild = source

    parts: List[str] = []
    if guild:
        cfg = get_guild_config(guild.id)
        if cfg.topic: parts.append(f"Topic: {cfg.topic}")
        if guild.id in guild_news_context: parts.append(f"NewsDrama: {guild_news_context[guild.id]}")
    if include_chat and channel and channel.id in chat_buffers:
        recent = chat_buffers[channel.id][-6:]
        parts.append(f"ChatExcerpt: {' | '.join(recent)}")
    return " | ".join(parts)

# ------------- Response triggers -------------

WAKE_WORDS = [r"\bbrian\b", r"\bbrian bot\b", r"\byo brian\b"]

def has_wake_word(content: str) -> bool:
    c = content.lower()
    return any(re.search(p, c) for p in WAKE_WORDS)

async def should_respond(message: discord.Message, bot_user: discord.User) -> bool:
    if message.author.bot: return False
    if isinstance(message.channel, discord.DMChannel): return True
    if bot_user in message.mentions: return True
    if message.reference and message.reference.resolved:
        if getattr(message.reference.resolved, "author", None) == bot_user: return True
    if has_wake_word(message.content): return True
    return False

# ------------- Global Events -------------

@bot.event
async def on_message(message: discord.Message):
    # Process commands always first
    await bot.process_commands(message)

    if not message.guild or message.author.bot: return

    guild_id = message.guild.id
    channel_id = message.channel.id
    content = message.content.strip()
    if not content: return

    # history tracking
    clean = content.replace("\n", " ")
    line = f"{message.author.display_name}: {clean}"
    buf = chat_buffers.setdefault(channel_id, [])
    buf.append(line)
    if len(buf) > MAX_CHAT_LINES: buf.pop(0)

    # Activity/Loudness Stats for Weighted Danger
    g_loudness = loudness_tracker.setdefault(guild_id, {})
    g_loudness[message.author.id] = g_loudness.get(message.author.id, 0) + 1

    # Revive Begging Check
    lower = content.lower()
    if any(x in lower for x in ["revive", "rev me", "rez me"]):
        revive_beggars.setdefault(guild_id, set()).add(message.author.id)

    if news_channels.get(guild_id) == channel_id:
        guild_news_context[guild_id] = content[:200]

# ------------- Views & Modals -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, host: discord.Member, game_cfg: GameConfig, game_state: GameState):
        super().__init__(timeout=None)
        self.game_state = game_state; self.message = None; self.locked = False
    @discord.ui.button(label="⚔️ Join Mug-Off", style=discord.ButtonStyle.primary)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.locked: return await interaction.response.send_message("Closed.", ephemeral=True)
        if interaction.user.id in self.game_state.players: return await interaction.response.send_message("In already.", ephemeral=True)
        self.game_state.players.append(interaction.user.id)
        await interaction.response.send_message(f"Joined, {interaction.user.display_name}!", ephemeral=True)
        if self.message:
            guild = interaction.guild
            names = [guild.get_member(uid).display_name for uid in self.game_state.players if guild.get_member(uid)]
            embed = self.message.embeds[0]
            embed.set_field_at(0, name="Players joined", value=", ".join(names) or "None yet.", inline=False)
            await self.message.edit(embed=embed)

class MugoffConfigModal(discord.ui.Modal, title="Mug-Off Configuration"):
    tournament = discord.ui.TextInput(label="Tournament (on / off)", required=False, max_length=10)
    mode = discord.ui.TextInput(label="Banter mode (normal / dark)", required=False, max_length=10)
    game_type = discord.ui.TextInput(label="Game type (standard / survival)", required=False, max_length=10)
    target_games = discord.ui.TextInput(label="Target games for MugWar", required=False, max_length=4)
    async def on_submit(self, interaction: discord.Interaction):
        try:
            cfg = get_guild_config(interaction.guild.id)
            t_raw = self.tournament.value.lower().strip()
            if t_raw in ("on", "yes", "y"): cfg.tournament_mode = True
            elif t_raw in ("off", "no", "n"): cfg.tournament_mode = False
            m_raw = self.mode.value.lower().strip()
            if m_raw in ("dark", "d"): cfg.dark_mode = True
            elif m_raw in ("normal", "n"): cfg.dark_mode = False
            s_raw = self.game_type.value.lower().strip()
            cfg.survival_mode = (s_raw == "survival")
            if self.target_games.value.isdigit(): cfg.total_games = int(self.target_games.value)
            await interaction.response.send_message("✅ Settings updated.", ephemeral=True)
        except Exception as e:
            await interaction.response.send_message(f"❌ Error: {e}", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Mug-Off Banter Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph, required=False, max_length=1500)
    async def on_submit(self, interaction: discord.Interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Banter topic set.", ephemeral=True)

# ------------- Commands -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync_cmd(ctx):
    """Admin command to force register slash commands immediately (Fix for image_41edba.png)."""
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands. Try typing `/` now.")
    except Exception as e:
        await ctx.send(f"❌ Sync error: {e}")

@bot.tree.command(name="mugoff_config", description="(Admin) Set mode and tournament.")
async def mugoff_config_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffConfigModal())

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter topic.")
async def mugoff_topic_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_news_link", description="(Admin) Link news source channel.")
async def mugoff_news_link_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    news_channels[interaction.guild.id] = interaction.channel.id
    await interaction.response.send_message("✅ News channel linked.", ephemeral=True)

@bot.tree.command(name="mugwar_on", description="(Admin) Enable MugWar tracking.")
async def mugwar_on_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    get_guild_config(interaction.guild.id).tournament_mode = True
    await interaction.response.send_message("✅ **MugWar Tournament tracking is ON.**", ephemeral=True)

@bot.tree.command(name="mugwar_off", description="(Admin) End season and show stats.")
async def mugwar_off_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    guild = interaction.guild; rows = get_wins_for_guild(guild.id)
    if not rows: return await interaction.response.send_message("No wins yet.", ephemeral=True)
    
    total_wins = sum(r["wins"] for r in rows)
    top3 = rows[:3]
    lines_top3 = [f"**{await get_display_name(guild, r['user_id'])}** — {r['wins']} wins" for r in top3]
    lines_crown = [f"**{await get_display_name(guild, r['user_id'])}** — {r['wins']} wins = {r['wins']*2} WL 🎁" for r in rows]

    embed_top = discord.Embed(title="🏆 Top 3 MugWar Champs", description="\n".join(lines_top3), colour=discord.Colour.gold())
    embed_crown = discord.Embed(title="👑 Crown Holder 👑", description="\n".join(lines_crown) + f"\n\n**Total WL gifts awarded: {total_wins*2}**", colour=discord.Colour.gold())
    
    ctx = build_banter_context(interaction)
    close_line = await ai_banter("season_close", killer_name=interaction.user.display_name, extra_context=ctx, dark_mode=get_guild_config(guild.id).dark_mode, tournament=True)
    embed_close = discord.Embed(title="✅ MugWar Officially Over", description=f"Season ran for **{total_wins} games**.\n\n{close_line}\n\nPrizes handled by **{interaction.user.display_name}**", colour=discord.Colour.green())

    await interaction.response.send_message(embed=embed_top)
    await interaction.followup.send(embed=embed_crown)
    await interaction.followup.send(embed=embed_close)
    clear_wins_for_guild(guild.id)

@bot.tree.command(name="mugoff", description="Start a Mug-Off game.")
async def mugoff_cmd_slash(interaction: discord.Interaction):
    if not interaction.guild: return await interaction.response.send_message("Servers only.", ephemeral=True)
    if interaction.channel.id in active_games: return await interaction.response.send_message("Running.", ephemeral=True)
    cfg = get_guild_config(interaction.guild.id)
    
    planned_total = cfg.total_games or TOTAL_TOURNEY_GAMES
    current_game = (get_games_played(interaction.guild.id) + 1) if cfg.tournament_mode else None

    game_cfg = GameConfig(
        dark_mode=cfg.dark_mode, tournament_mode=cfg.tournament_mode,
        survival_mode=cfg.survival_mode, topic=cfg.topic,
        total_tourney_games=planned_total, current_game_number=current_game
    )
    gs = GameState(guild_id=interaction.guild.id, channel_id=interaction.channel.id, host_id=interaction.user.id, config=game_cfg)
    active_games[interaction.channel.id] = gs

    title = f"⚔️ MugWar — Game {gs.config.current_game_number} of {gs.config.total_tourney_games}" if gs.config.tournament_mode else "⚔️ Mug-Off Lobby"

    embed = discord.Embed(title=title, description="Tap ⚔️ Join Mug-Off! Lobby closes in 60s.", colour=mugoff_embed_colour(cfg.dark_mode))
    embed.add_field(name="Players joined", value="None yet.")
    view = MugOffJoinView(interaction.user, game_cfg, gs)
    await interaction.response.send_message(embed=embed, view=view)
    view.message = await interaction.original_response()
    asyncio.create_task(join_countdown_task(interaction, view, gs))

# ------------- Core Game Logic -------------

async def join_countdown_task(interaction, view, gs):
    channel = interaction.channel; guild = interaction.guild
    remaining = 60
    while remaining > 0:
        await asyncio.sleep(1)
        remaining -= 1
        if remaining in {30, 15}:
            # Restoration of Unique Banter for countdowns (Fix for image_42e101.png)
            ctx = build_banter_context(channel)
            line = await ai_banter(f"join_{remaining}", extra_context=ctx, dark_mode=gs.config.dark_mode)
            
            # Join Link restoration (Fix for image_41e252.png)
            lobby_url = view.message.jump_url if view.message else ""
            desc = f"**{remaining}s left to join** — {line}"
            if lobby_url: desc += f"\n\nTap **[⚔️ Join Mug-Off]({lobby_url})** to enter."
            
            title = f"⏳ MugWar Game {gs.config.current_game_number} ({remaining}s)" if gs.config.tournament_mode else f"⏳ Lobby Open! ({remaining}s)"
            await channel.send(embed=discord.Embed(title=title, description=desc, colour=mugoff_embed_colour(gs.config.dark_mode)))

    view.locked = True; gs.started = True
    for child in view.children: child.disabled = True
    if view.message: await view.message.edit(view=view)
    if len(gs.players) < 2:
        await interaction.channel.send("❌ Not enough players."); active_games.pop(gs.channel_id, None); return

    if gs.config.tournament_mode:
        prize_line = await ai_banter("prize_pool", dark_mode=gs.config.dark_mode, tournament=True)
        await channel.send(embed=discord.Embed(title="💰 Mug-Off Prize Pool 💰", description=f"**Reward:** 1 WIN = 2 WL 🎁\n**Headcount:** {len(gs.players)}\n**Chapter:** {guild.name}\n**Rights:** {prize_line}", colour=mugoff_embed_colour(gs.config.dark_mode)))

    # Lobby Roast Feature Restoration (Fix for image_41e19f.png)
    target_name = await get_display_name(guild, random.choice(gs.players))
    locked_line = await ai_banter("players_locked", killer_name=target_name, dark_mode=gs.config.dark_mode)
    
    title = f"🔒 Game {gs.config.current_game_number} Locked" if gs.config.tournament_mode else "🔒 Lobby Locked"
    await channel.send(embed=discord.Embed(title=title, description=f"**{len(gs.players)} players locked in.**\n{locked_line}", colour=mugoff_embed_colour(gs.config.dark_mode)))
    
    # CRITICAL FIX for image_42e157.png: Use a robust start call
    await run_mugoff_game_loop(channel, guild, gs)

async def run_mugoff_game_loop(channel, guild, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: 
                pattern = re.compile(re.escape(name), re.IGNORECASE)
                text = pattern.sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)

    try:
        while len(gs.alive_ids) > 1:
            await asyncio.sleep(6)
            gs.round_number += 1

            if gs.dead_ids and random.random() < 0.15:
                await do_revive_event_weighted(channel, guild, gs)
                await asyncio.sleep(3)

            # WEIGHTED DANGER (Shields for talkers)
            wins_data = {r["user_id"]: r["wins"] for r in get_wins_for_guild(guild.id)}
            loud_data = loudness_tracker.get(guild.id, {})

            def get_danger_weight(uid: int) -> float:
                w = 10.0 + (wins_data.get(uid, 0) * 5.0) - (loud_data.get(uid, 0) * 2.0)
                return max(1.0, w)

            round_used = set(); round_lines = []
            alive_pool = list(gs.alive_ids); random.shuffle(alive_pool)
            max_ev = 1 if gs.config.survival_mode else max(1, len(alive_pool) // 3)

            for _ in range(max_ev):
                eligible = [u for u in alive_pool if u not in round_used]
                if len(eligible) < 2: break
                danger_weights = [get_danger_weight(u) for u in eligible]
                roll = random.random()

                if roll < 0.15: # Self kill
                    k_id = random.choices(eligible, weights=danger_weights, k=1)[0]; v_ids = [k_id]; ev = "self_kill"
                elif (not gs.config.survival_mode) and roll < 0.35 and len(eligible) >= 3: # Two kill
                    v1 = random.choices(eligible, weights=danger_weights, k=1)[0]
                    rem = [u for u in eligible if u != v1]; v2 = random.choices(rem, weights=[get_danger_weight(u) for u in rem], k=1)[0]
                    v_ids = [v1, v2]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "two_kill"
                else: # Solo kill
                    v_id = random.choices(eligible, weights=danger_weights, k=1)[0]; v_ids = [v_id]; k_id = random.choice([u for u in eligible if u not in v_id]); ev = "solo_kill"

                k_nm = await get_display_name(guild, k_id)
                v_nms = [await get_display_name(guild, v) for v in v_ids]

                for vid in v_ids:
                    if vid in gs.alive_ids:
                        gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                banter = await ai_banter(ev, k_nm, " and ".join(v_nms), build_banter_context(channel), gs.config.dark_mode)
                round_lines.append(f" | {strike_names(banter, v_nms)}")
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", None, None, build_banter_context(channel), gs.config.dark_mode)
                title = f"Game {gs.config.current_game_number} — Round {gs.round_number}" if gs.config.tournament_mode else f"Round {gs.round_number}"
                await channel.send(embed=discord.Embed(title=title, description="\n".join(round_lines), colour=mugoff_embed_colour(gs.config.dark_mode)).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))

        await handle_game_end_logic(channel, guild, gs)

    except Exception as e:
        print(f"Loop error: {e}")
        await channel.send("⚠️ Glitch detected. Round cancelled.")
        active_games.pop(gs.channel_id, None)

async def do_revive_event_weighted(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates: return
    beggars = revive_beggars.get(guild.id, set())
    weights = []
    for uid in candidates:
        base = max(1.0, 8.0 - gs.death_round.get(uid, gs.round_number))
        if uid in beggars: base += 3.0 # BEGGAR WEIGHT
        weights.append(base)
    revived_id = random.choices(candidates, weights=weights, k=1)[0]
    gs.dead_ids.remove(revived_id); gs.alive_ids.append(revived_id); gs.revived_once.add(revived_id)
    nm = await get_display_name(guild, revived_id)
    banter = await ai_banter("revival", nm, None, build_banter_context(channel), gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="🩺 Revival Alert", description=f"**{nm}** is back!\n{banter}", colour=mugoff_embed_colour(gs.config.dark_mode)))
    if revived_id in beggars: beggars.remove(revived_id)

async def handle_game_end_logic(channel, guild, gs):
    if not gs.alive_ids: return
    winner_id = gs.alive_ids[0]; w_nm = await get_display_name(guild, winner_id)
    banter = await ai_banter("winner", w_nm, None, build_banter_context(channel), gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="Mug-Off Champion", description=f"👑 **Winner:** {w_nm}\n{banter}", colour=discord.Colour.gold()))
    if gs.config.tournament_mode:
        record_win(guild.id, winner_id)
        rows = get_wins_for_guild(guild.id)
        lb = "\n".join([f"**{await get_display_name(guild, r['user_id'])}**: {r['wins']} wins" for r in rows[:5]])
        await channel.send(embed=discord.Embed(title="👑 Crown Holder 👑", description=lb, colour=discord.Colour.gold()))
        await channel.send(embed=discord.Embed(title="🎁 Prize", description=f"**{w_nm}** — 1 WIN = 2 WL 🎁", colour=discord.Colour.gold()))
    active_games.pop(channel.id, None); loudness_tracker.get(guild.id, {}).clear()

class MugOffJoinView(discord.ui.View):
    def __init__(self, host, game_cfg, game_state):
        super().__init__(timeout=None)
        self.game_state = game_state; self.message = None; self.locked = False
    @discord.ui.button(label="⚔️ Join Mug-Off", style=discord.ButtonStyle.primary)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.locked: return await interaction.response.send_message("Closed.", ephemeral=True)
        if interaction.user.id in self.game_state.players: return await interaction.response.send_message("In already.", ephemeral=True)
        self.game_state.players.append(interaction.user.id)
        await interaction.response.send_message("Joined!", ephemeral=True)
        if self.message:
            names = [await get_display_name(interaction.guild, uid) for uid in self.game_state.players]
            embed = self.message.embeds[0]; embed.set_field_at(0, name="Players joined", value=", ".join(names) or "None", inline=False)
            await self.message.edit(embed=embed)

@bot.event
async def on_ready():
    init_db(); await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
