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
    """Non-AI backup banter with some variety so it doesn't feel broken."""
    base = killer_name or victim_name or "Someone"

    if event_type == "solo_kill" and killer_name and victim_name:
        templates = [
            f"{killer_name} just mugged off {victim_name} so hard the lobby went quiet.",
            f"{killer_name} treated {victim_name} like background decoration.",
            f"{killer_name} deleted {victim_name} from this round like an old chat log.",
        ]
        return random.choice(templates)

    if event_type == "two_kill" and killer_name and victim_name:
        return f"{killer_name} wiped {victim_name} and turned the round into a crime scene."

    if event_type == "self_kill" and killer_name:
        return f"{killer_name} managed to mug themself off before anyone else could."

    if event_type in ("winner", "tournament_winner") and killer_name:
        return f"{killer_name} walks away with the crown while everyone else stays mad."

    if event_type == "revival":
        return f"{base} escaped the graveyard again like the drama wasn't finished."

    if event_type == "prize_pool":
        return "This victory hits harder than any runner-up trying to act like they matter."

    if event_type == "players_locked":
        return f"{base} is entering the arena. Good luck to the others."

    if event_type == "status_footer":
        return random.choice(["chaos", "messy", "unserious", "feral"])

    if event_type.startswith("join_"):
        return "hit the sword."

    return f"{base} just caused problems on purpose."

# ------------- Banter generator -------------

async def ai_banter(
    event_type: str,
    killer_name: Optional[str] = None,
    victim_name: Optional[str] = None,
    extra_context: str = "",
    dark_mode: bool = False,
    tournament: bool = False,
) -> str:
    if event_type.startswith("join_"):
        return basic_fallback_banter(event_type)
    
    LIGHT_EVENTS = {"prize_pool"}
    if event_type in LIGHT_EVENTS:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    if not OPENAI_API_KEY:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    flags: List[str] = [f"event_type={event_type}"]
    if killer_name: flags.append(f"name1={killer_name}")
    if victim_name: flags.append(f"name2={victim_name}")
    if dark_mode: flags.append("mode=ap_plus")
    if tournament: flags.append("mode=tournament")
    if extra_context: flags.append(f"context={extra_context}")
    ctx_str = " | ".join(flags)

    if dark_mode:
        system_prompt = (
            "You are Mug-Off, a chaotic British snarky voice. Dark AP+ mode guidelines:\n"
            "- Tone: sultry, teasing, flirtatious, with double meanings. PG-13 only.\n"
            "- Suggest chemistry and late-night vibes.\n"
            "- NEVER use the word 'ROAST' or 'ROASTING'.\n"
            "- Do NOT include labels like 'Footer mode:' or 'Banter:' in your reply.\n\n"
            "STRICT LIMIT: ONE complete sentence. Maximum 30 words. No emojis."
        )
    else:
        system_prompt = (
            "You are Mug-Off, a chaotic British snarky voice. Normal mode guidelines:\n"
            "- Tone: witty, ego slaps, IMVU/Discord drama.\n"
            "- Focus on attitude and embarrassment.\n"
            "YAELI / ELI NAMING RESTRICTION (STRICT):\n"
            "- Refer to her ONLY as 'Yaeli' or 'Eli'. NEVER use 'sugar mum' or benefactor terms.\n"
            "- NEVER use the word 'ROAST' or 'ROASTING'.\n"
            "- Do NOT include labels like 'Footer Status' in your reply.\n\n"
            "STRICT LIMIT: ONE complete sentence. Maximum 30 words. No emojis."
        )

    user_prompt = (
        f"Context: {ctx_str}.\n"
        "Use the names naturally. If event_type is 'status_footer', answer ONLY with a 1–2 word mood label. "
        "Otherwise, target the user wittily without using the forbidden word 'roast'."
    )

    line = await call_openai_chat(system_prompt, user_prompt)
    if not line:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    if "\n" in line: line = line.split("\n", 1)[0].strip()

    # Footer Cleaning logic
    if event_type == "status_footer":
        for ch in [".", "!", "?", ",", ";", ":", "'", "\"", "-", "—"]:
            line = line.replace(ch, "")
        words = line.split()
        words = [w for w in words if w.lower() not in ["footer", "status", "mode", "label", "mood", "roast", "roasting"]]
        return " ".join(words[:2]) if words else "fully feral"

    # Truncate logic to prevent "Still buffering" cutoff
    if len(line.split()) > 45:
        line = " ".join(line.split()[:30])

    if not line or "buffer" in line.lower():
        return basic_fallback_banter(event_type, killer_name, victim_name)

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

    # loudness tracking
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
        if interaction.user.id in self.game_state.players: return await interaction.response.send_message("Already in.", ephemeral=True)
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
            await interaction.response.send_message(f"❌ Config error: {e}", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Mug-Off Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph, required=False, max_length=1500)
    async def on_submit(self, interaction: discord.Interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Topic updated.", ephemeral=True)

# ------------- Sync Command -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync_cmd(ctx):
    """Admin command to force registration of slash commands instantly."""
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands. Try `/` now.")
    except Exception as e:
        await ctx.send(f"❌ Sync error: {e}")

# ------------- Slash Commands -------------

@bot.tree.command(name="mugoff_config", description="(Admin) Set mode and tournament.")
async def mugoff_config_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffConfigModal())

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter topic.")
async def mugoff_topic_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_news_link", description="(Admin) Link news channel.")
async def mugoff_news_link_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    news_channels[interaction.guild.id] = interaction.channel.id
    await interaction.response.send_message("✅ News channel linked.", ephemeral=True)

@bot.tree.command(name="mugwar_on", description="(Admin) Enable MugWar Season Tracking.")
async def mugwar_on_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    get_guild_config(interaction.guild.id).tournament_mode = True
    await interaction.response.send_message("✅ **MugWar mode is now ON.**", ephemeral=True)

@bot.tree.command(name="mugwar_off", description="(Admin) End season and show stats.")
async def mugwar_off_slash(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    guild = interaction.guild; rows = get_wins_for_guild(guild.id)
    if not rows: return await interaction.response.send_message("No wins yet.", ephemeral=True)
    
    def name_for(uid: int) -> str:
        m = guild.get_member(uid)
        return m.display_name if m else f"<user {uid}>"

    total_wins = sum(r["wins"] for r in rows)
    top3 = rows[:3]
    lines_top3 = [f"**{name_for(r['user_id'])}** — {r['wins']} wins" for r in top3]
    lines_crown = [f"**{name_for(r['user_id'])}** — {r['wins']} wins = {r['wins']*2} WL 🎁" for r in rows]

    embed_top = discord.Embed(title="🏆 Top 3 Champs", description="\n".join(lines_top3), colour=discord.Colour.gold())
    embed_crown = discord.Embed(title="👑 Crown Holder 👑", description="\n".join(lines_crown) + f"\n\n**Total gifts awarded: {total_wins*2}**", colour=discord.Colour.gold())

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
    if interaction.channel.id in active_games: return await interaction.response.send_message("Already running.", ephemeral=True)
    cfg = get_guild_config(interaction.guild.id)
    game_cfg = GameConfig(
        dark_mode=cfg.dark_mode, tournament_mode=cfg.tournament_mode,
        survival_mode=cfg.survival_mode, topic=cfg.topic,
        total_tourney_games=cfg.total_games or TOTAL_TOURNEY_GAMES,
        current_game_number=(get_games_played(interaction.guild.id) + 1) if cfg.tournament_mode else None
    )
    gs = GameState(guild_id=interaction.guild.id, channel_id=interaction.channel.id, host_id=interaction.user.id, config=game_cfg)
    active_games[interaction.channel.id] = gs
    embed = discord.Embed(title="⚔️ Mug-Off Lobby", description="Tap ⚔️ Join Mug-Off to enter! Lobby closes in 60s.", colour=mugoff_embed_colour(cfg.dark_mode))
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
            line = await ai_banter(f"join_{remaining}", dark_mode=gs.config.dark_mode)
            
            # Restoration of clickable Join Link
            lobby_url = view.message.jump_url if view.message else ""
            desc = f"**{remaining}s left to join** — {line}"
            if lobby_url:
                desc += f"\n\nTap **[⚔️ Join Mug-Off]({lobby_url})** to enter."
            
            await channel.send(embed=discord.Embed(title=f"⏳ Lobby Open!", description=desc, colour=mugoff_embed_colour(gs.config.dark_mode)))

    view.locked = True; gs.started = True
    for child in view.children: child.disabled = True
    if view.message: await view.message.edit(view=view)
    if len(gs.players) < 2:
        await interaction.channel.send("❌ Not enough players to start."); active_games.pop(gs.channel_id, None); return

    if gs.config.tournament_mode:
        prize_line = await ai_banter("prize_pool", dark_mode=gs.config.dark_mode, tournament=True)
        await channel.send(embed=discord.Embed(title="💰 Mug-Off Prize Pool 💰", description=f"**Reward:** 1 WIN = 2 WL 🎁\n**Headcount:** {len(gs.players)}\n**Chapter:** {guild.name}\n**Rights:** {prize_line}", colour=mugoff_embed_colour(gs.config.dark_mode)))

    # Restoration of Lobby Roast Feature (Fix for image_41e19f.png)
    target_uid = random.choice(gs.players)
    target_m = guild.get_member(target_uid)
    target_name = target_m.display_name if target_m else f"User_{target_uid}"
    
    locked_line = await ai_banter("players_locked", killer_name=target_name, dark_mode=gs.config.dark_mode)
    
    embed = discord.Embed(
        title="🔒 Lobby Locked",
        description=f"**{len(gs.players)} players locked in.**\n{locked_line}",
        colour=mugoff_embed_colour(gs.config.dark_mode)
    )
    await channel.send(embed=embed)
    await run_mugoff_game_loop(channel, guild, gs)

async def run_mugoff_game_loop(channel, guild, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: 
                # Robust case-insensitive strikethrough (Fix for image_4113de.png)
                pattern = re.compile(re.escape(name), re.IGNORECASE)
                text = pattern.sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)

    while len(gs.alive_ids) > 1:
        await asyncio.sleep(6)
        gs.round_number += 1

        if gs.dead_ids and random.random() < 0.15:
            await do_revive_event_weighted(channel, guild, gs)
            await asyncio.sleep(3)

        wins_data = {r["user_id"]: r["wins"] for r in get_wins_for_guild(guild.id)}
        loud_data = loudness_tracker.get(guild.id, {})

        # Weighted Danger shielding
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

            killer_m = guild.get_member(k_id); k_nm = killer_m.display_name if killer_m else f"User_{k_id}"
            v_members = [guild.get_member(v) for v in v_ids]
            v_nms = [vm.display_name if vm else f"User_{v_ids[i]}" for i, vm in enumerate(v_members)]

            for vid in v_ids:
                if vid in gs.alive_ids:
                    gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

            banter = await ai_banter(ev, k_nm, " and ".join(v_nms), build_banter_context(channel), gs.config.dark_mode)
            round_lines.append(f" | {strike_names(banter, v_nms)}")
            round_used.update({k_id, *v_ids})

        if round_lines:
            footer = await ai_banter("status_footer", None, None, build_banter_context(channel), gs.config.dark_mode)
            await channel.send(embed=discord.Embed(title=f"Round {gs.round_number}", description="\n".join(round_lines), colour=mugoff_embed_colour(gs.config.dark_mode)).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))

    await handle_game_end_logic(channel, guild, gs)

async def do_revive_event_weighted(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates: return
    beggars = revive_beggars.get(guild.id, set())
    weights = []
    for uid in candidates:
        died_on = gs.death_round.get(uid, gs.round_number)
        base = max(1.0, 8.0 - died_on)
        if uid in beggars: base += 3.0
        weights.append(base)
    revived_id = random.choices(candidates, weights=weights, k=1)[0]
    gs.dead_ids.remove(revived_id); gs.alive_ids.append(revived_id); gs.revived_once.add(revived_id)
    m = guild.get_member(revived_id); nm = m.display_name if m else f"User_{revived_id}"
    banter = await ai_banter("revival", nm, None, build_banter_context(channel), gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="🩺 Revival Alert", description=f"**{nm}** is back!\n{banter}", colour=mugoff_embed_colour(gs.config.dark_mode)))
    if revived_id in beggars: beggars.remove(revived_id)

async def handle_game_end_logic(channel, guild, gs):
    if not gs.alive_ids: return
    winner_id = gs.alive_ids[0]; m = guild.get_member(winner_id); w_nm = m.display_name if m else f"User_{winner_id}"
    banter = await ai_banter("winner", w_nm, None, build_banter_context(channel), gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="Mug-Off Champion", description=f"👑 **Winner:** {w_nm}\n{banter}", colour=discord.Colour.gold()))
    if gs.config.tournament_mode:
        record_win(guild.id, winner_id)
        rows = get_wins_for_guild(guild.id)
        lb = "\n".join([f"**{(guild.get_member(r['user_id']).display_name if guild.get_member(r['user_id']) else r['user_id'])}**: {r['wins']} wins" for r in rows])
        await channel.send(embed=discord.Embed(title="👑 Crown Holder 👑", description=lb, colour=discord.Colour.gold()))
        await channel.send(embed=discord.Embed(title="🎁 Winner's Prize", description=f"**{w_nm}** — 1 WIN = 2 WL 🎁", colour=discord.Colour.gold()))
    active_games.pop(channel.id, None); loudness_tracker.get(guild.id, {}).clear()

@bot.event
async def on_ready():
    init_db(); await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
