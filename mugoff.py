# mugoff.py — Mug-Off v2 (no JSON, OpenAI banter, Railway-ready, AP+ dark mode)
import os
import asyncio
import random
import sqlite3
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

import discord
from discord.ext import commands
from openai import OpenAI

# ------------- Config & env -------------

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN env var not set")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
if not OPENAI_API_KEY:
    print("WARNING: OPENAI_API_KEY not set. Mug-Off banter will fall back to basic lines.")

MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))  # your Discord ID if you want special control
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")
TOTAL_TOURNEY_GAMES = int(os.getenv("MUGOFF_TOTAL_GAMES", "10"))  # e.g. MugWar = 10 games

oa_client: Optional[OpenAI] = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)

def mugoff_embed_colour(dark_mode: bool) -> discord.Colour:
    """
    Normal = bright gold, Dark/AP+ = darker purple tone.
    """
    return discord.Colour.dark_purple() if dark_mode else discord.Colour.gold()

# ------------- DB helpers (wins / MugWar stats) -------------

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
    """
    Each tournament game has exactly one winner entry (wins per user).
    So games_played = sum of wins for this guild.
    """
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
    topic: str = ""
    news_channel_id: Optional[int] = None
    total_games: Optional[int] = None  # planned games for MugWar (optional)


guild_configs: Dict[int, GuildConfig] = {}

def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id not in guild_configs:
        guild_configs[guild_id] = GuildConfig()
    return guild_configs[guild_id]

# News + chat context
news_channels: Dict[int, int] = {}           # guild_id -> channel_id
guild_news_context: Dict[int, str] = {}      # guild_id -> last summarised news
chat_buffers: Dict[int, List[str]] = {}      # channel_id -> recent "Name: message"
MAX_CHAT_LINES = 20

# people begging for revive (per guild)
revive_beggars: Dict[int, Set[int]] = {}

# ------------- Game state -------------

@dataclass
class GameConfig:
    dark_mode: bool
    tournament_mode: bool
    topic: str
    total_tourney_games: int
    current_game_number: Optional[int] = None  # only set in tournament mode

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
    # who died on which round (for revive weighting)
    death_round: Dict[int, int] = field(default_factory=dict)
    # players revived at least once (max 1 revive per game)
    revived_once: Set[int] = field(default_factory=set)
    # cannot die in the immediately following round
    revive_shield: Set[int] = field(default_factory=set)
    started: bool = False

active_games: Dict[int, GameState] = {}  # channel_id -> GameState

# ------------- OpenAI helpers (internal, no AI mention outward) -------------
async def ai_banter(
    event_type: str,
    killer_name: Optional[str] = None,
    victim_name: Optional[str] = None,
    extra_context: str = "",
    dark_mode: bool = False,
    tournament: bool = False,
) -> str:
    """
    Generate one short banter line.

    event_type examples:
      - "join_30s", "join_15s", "players_locked"
      - "solo_kill", "two_kill", "self_kill"
      - "revival", "graveyard_miss"
      - "clapback_main", "clapback_crowd", "clapback_ap_disclaimer", "clapback_extra"
      - "prize_pool"
      - "winner", "tournament_winner"
      - "status_footer"

    Dark mode = IMVU AP+ style: sultry, teasing, still PG-13.
    """

    # -------- Fallback if no API key or OpenAI disabled --------
    if oa_client is None:
        base = killer_name or victim_name or "Someone"

        if event_type == "solo_kill" and killer_name and victim_name:
            return f"{killer_name} just mugged off {victim_name} so hard the lobby went quiet."
        if event_type == "two_kill" and killer_name and victim_name:
            return f"{killer_name} wiped {victim_name} and turned the round into a crime scene."
        if event_type == "self_kill" and killer_name:
            return f"{killer_name} managed to mug themself off before anyone else had the chance."
        if event_type in ("winner", "tournament_winner") and killer_name:
            return f"{killer_name} walks away with the crown while everyone else pretends they weren’t trying."
        if event_type == "prize_pool":
            return "This victory hits harder than any runner-up trying to act like they matter."
        if event_type == "status_footer":
            return "chaos"
        if event_type.startswith("join_"):
            return "hit the sword."
        if event_type == "players_locked":
            return "doors shut."
        if event_type == "revival" and killer_name:
            return f"{killer_name} just escaped the graveyard, again."
        if event_type.startswith("clapback") and killer_name:
            return f"{killer_name} added insult to injury without even trying."

        return f"{base} just caused problems on purpose."

    # -------- Build context flags for OpenAI --------
    flags: List[str] = [f"event_type={event_type}"]
    if killer_name:
        flags.append(f"name1={killer_name}")
    if victim_name:
        flags.append(f"name2={victim_name}")
    if dark_mode:
        flags.append("mode=ap_plus")
    if tournament:
        flags.append("mode=tournament")
    if extra_context:
        flags.append(f"context={extra_context}")
    ctx_str = " | ".join(flags)

    loop = asyncio.get_running_loop()

    def _call() -> str:
        resp = oa_client.chat.completions.create(
            model="gpt-4.1-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are Mug-Off, a chaotic British roast voice for a Discord game. "
                        "You write ONE short, punchy banter line per request.\n\n"
                        "General style: sarcastic, witty, IMVU/Discord drama, British humour. "
                        "Never mention artificial intelligence, bots, code, OpenAI, or anything technical. "
                        "If you need to credit anything, you may occasionally joke that 'Mike planned this', "
                        "but do NOT overuse it.\n\n"
                        "Dark mode = IMVU AP+ rooms:\n"
                        "- Treat it as adult-only AP+ energy: sultry, flirtatious, teasing double meanings.\n"
                        "- Flirt, tease, talk about tension and heat, but stay strictly PG-13.\n"
                        "- No explicit sexual acts, no explicit body-part descriptions, no pornographic detail, no minors.\n"
                        "- You MAY reference 'AP+' in a playful way as a disclaimer (e.g. 'AP+ heat only', "
                        "  'You queued into an AP+ lobby on purpose'). Those disclaimers should still feel like roasts.\n\n"
                        "Tournament mode leans into trophy, bracket and crown energy.\n\n"
                        "If event_type is 'status_footer':\n"
                        "- You MUST answer with a tiny 1–3 word phrase, no emojis, suitable after 'X left —'.\n"
                        "For all other event types:\n"
                        "- Answer with ONE short sentence, no emojis."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Context: {ctx_str}.\n"
                        "Use the names naturally. If one of the names never appears in the chat excerpt, "
                        "you may treat them as a silent lurker.\n"
                        "If the mode is AP+ (dark), you can let the line feel sultry and teasing, with playful AP+ "
                        "disclaimers blended into the roast, but still PG-13.\n"
                        "If event_type is 'status_footer', answer ONLY with a 1–3 word phrase."
                    ),
                },
            ],
            max_tokens=70,
            temperature=1.05,
        )
        return resp.choices[0].message.content.strip()

    # -------- Call OpenAI safely --------
    try:
        line = await loop.run_in_executor(None, _call)
        if "\n" in line:
            line = line.split("\n", 1)[0].strip()

        # Enforce 1–3 words for status_footer
        if event_type == "status_footer":
            for ch in [".", "!", "?", ",", ";", ":"]:
                line = line.replace(ch, "")
            words = line.split()
            words = words[:3]
            line = " ".join(words) if words else "chaos"

        return line

    except Exception as e:
        print(f"[MUGOFF AI] error: {e}")
        base = killer_name or victim_name or "Someone"
        if event_type == "status_footer":
            return "chaos"
        return f"{base} just made the lobby more dramatic."

async def summarise_news_to_topic(raw_text: str) -> str:
    """
    Turn a longer IMVU/news style message into a short 'drama summary' line.
    """
    if not raw_text:
        return ""
    if oa_client is None:
        short = raw_text.strip().replace("\n", " ")
        return (short[:150] + "...") if len(short) > 150 else short

    loop = asyncio.get_running_loop()

    def _call() -> str:
        resp = oa_client.chat.completions.create(
            model="gpt-4.1-mini",
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You rewrite IMVU or Discord announcement text into ONE short, funny 'drama summary' "
                        "for a roast game. "
                        "No mention of AI, bots or code. PG-13, no slurs. One sentence only, no emojis."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        "Here is the news text:\n\n"
                        f"{raw_text}\n\n"
                        "Rewrite it as ONE short, playful headline or theme the roast game can use."
                    ),
                },
            ],
            max_tokens=60,
            temperature=1.0,
        )
        return resp.choices[0].message.content.strip()

    try:
        line = await loop.run_in_executor(None, _call)
        if "\n" in line:
            line = line.split("\n", 1)[0].strip()
        return line
    except Exception as e:
        print(f"[MUGOFF NEWS] error: {e}")
        short = raw_text.strip().replace("\n", " ")
        return (short[:150] + "...") if len(short) > 150 else short

# ------------- Context builder (topic + news + chat) -------------

def build_banter_context(source, *, include_chat: bool = True) -> str:
    """
    Accepts either:
      - discord.Interaction
      - discord.Message
      - discord.TextChannel
      - discord.Guild
    And builds a context string with topic, news and recent chat lines.
    """
    guild = getattr(source, "guild", None)
    channel = getattr(source, "channel", None)

    if isinstance(source, discord.TextChannel):
        channel = source
        guild = source.guild
    if isinstance(source, discord.Guild):
        guild = source

    parts: List[str] = []

    if guild:
        cfg = get_guild_config(guild.id)
        if cfg.topic:
            parts.append(f"Topic: {cfg.topic}")
        if guild.id in guild_news_context:
            parts.append(f"NewsDrama: {guild_news_context[guild.id]}")

    if include_chat and channel and channel.id in chat_buffers:
        recent = chat_buffers[channel.id][-6:]
        chat_excerpt = " | ".join(recent)
        if len(chat_excerpt) > 400:
            chat_excerpt = chat_excerpt[-400:]
        parts.append(f"ChatExcerpt: {chat_excerpt}")

    return " | ".join(parts)

# ------------- Chat + news tracking -------------

@bot.event
async def on_message(message: discord.Message):
    # Ignore other bots
    if message.author.bot:
        return

    # Allow commands
    await bot.process_commands(message)

    if not message.guild:
        return

    guild_id = message.guild.id
    channel_id = message.channel.id
    content = message.content.strip()
    if not content:
        return

    # Chat buffer for banter flavour
    clean = content.replace("\n", " ")
    line = f"{message.author.display_name}: {clean}"
    buf = chat_buffers.setdefault(channel_id, [])
    buf.append(line)
    if len(buf) > MAX_CHAT_LINES:
        overflow = len(buf) - MAX_CHAT_LINES
        del buf[0:overflow]

    # Track people begging for revives ("revive me", etc.)
    lower = content.lower()
    if "revive" in lower or "rez me" in lower or "rev me" in lower:
        gset = revive_beggars.setdefault(guild_id, set())
        gset.add(message.author.id)

    # News summarisation if this is the linked news channel
    if guild_id in news_channels and news_channels[guild_id] == channel_id:
        try:
            summary = await summarise_news_to_topic(content)
            guild_news_context[guild_id] = summary
            print(f"[MUGOFF NEWS] updated for guild {guild_id}: {summary}")
        except Exception as e:
            print(f"[MUGOFF NEWS] summarise error: {e}")

# ------------- Views & modals -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, host: discord.Member, game_cfg: GameConfig, game_state: GameState):
        super().__init__(timeout=None)
        self.host = host
        self.game_cfg = game_cfg
        self.game_state = game_state
        self.message: Optional[discord.Message] = None
        self.locked: bool = False  # join locked when countdown finishes

    async def on_timeout(self) -> None:
        # Should not normally time out (we manually lock)
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except Exception:
                pass

    @discord.ui.button(label="⚔️ Join Mug-Off", style=discord.ButtonStyle.primary)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.locked:
            await interaction.response.send_message(
                "Join is closed for this game – wait for the next one.", ephemeral=True
            )
            return

        user = interaction.user
        if user.id in self.game_state.players:
            await interaction.response.send_message(
                "You’re already in this Mug-Off.", ephemeral=True
            )
            return

        self.game_state.players.append(user.id)
        await interaction.response.send_message(
            f"You’ve joined this Mug-Off, {user.display_name}.", ephemeral=True
        )

        # Update lobby embed with joined names
        if self.message:
            try:
                names = []
                guild = interaction.guild
                if guild:
                    for uid in self.game_state.players:
                        m = guild.get_member(uid)
                        if m:
                            names.append(m.display_name)
                joined_txt = ", ".join(names) if names else "None yet."
                embed = self.message.embeds[0]
                embed.set_field_at(
                    0,
                    name="Players joined",
                    value=joined_txt,
                    inline=False,
                )
                await self.message.edit(embed=embed, view=self)
            except Exception as e:
                print(f"[MUGOFF] failed to update join list: {e}")

    @discord.ui.button(label="Start Game", style=discord.ButtonStyle.success)
    async def start_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host.id and interaction.user.id != MUGOFF_OWNER_ID:
            await interaction.response.send_message(
                "Only the host who started this game (or Mike) can start it.",
                ephemeral=True,
            )
            return

        if len(self.game_state.players) < 2:
            await interaction.response.send_message(
                "You need at least 2 players to start. Drag more victims in.",
                ephemeral=True,
            )
            return

        self.force_start = True
        await interaction.response.send_message(
            "Starting game now…", ephemeral=True
        )

class MugoffConfigModal(discord.ui.Modal, title="Mug-Off Configuration"):
    tournament = discord.ui.TextInput(
        label="Tournament (on / off)",
        required=False,
        max_length=10,
        placeholder="on or off",
    )
    mode = discord.ui.TextInput(
        label="Banter mode (normal / dark)",
        required=False,
        max_length=10,
        placeholder="normal or dark",
    )
    target_games = discord.ui.TextInput(
        label="Target games for MugWar (optional)",
        required=False,
        max_length=4,
        placeholder="e.g. 10",
    )


    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message(
                "This only works inside a server.", ephemeral=True
            )
            return

        cfg = get_guild_config(interaction.guild.id)

        t_raw = str(self.tournament.value or "").strip().lower()
        m_raw = str(self.mode.value or "").strip().lower()
        g_raw = str(self.target_games.value or "").strip()

        # Tournament on/off
        if t_raw in ("on", "yes", "y", "true", "1"):
            cfg.tournament_mode = True
        elif t_raw in ("off", "no", "n", "false", "0"):
            cfg.tournament_mode = False

        # Banter mode
        if m_raw in ("dark", "d"):
            cfg.dark_mode = True
        elif m_raw in ("normal", "n"):
            cfg.dark_mode = False

        # Target games (optional)
        if g_raw:
            try:
                games_int = int(g_raw)
                if games_int < 1:
                    games_int = 1
                cfg.total_games = games_int
            except ValueError:
                # ignore bad input, keep previous / default
                pass

        planned_games = cfg.total_games or TOTAL_TOURNEY_GAMES

        desc = (
            "✅ Mug-Off configuration for this server has been updated:\n"
            f"• Tournament: **{'ON' if cfg.tournament_mode else 'OFF'}**\n"
            f"• Banter mode: **{'Dark' if cfg.dark_mode else 'Normal'}**\n"
            f"• Planned MugWar games: **{planned_games}**\n\n"
            "You can still end the season any time with `/mugwar_off`."
        )
        await interaction.response.send_message(desc, ephemeral=True)


class MugoffTopicModal(discord.ui.Modal, title="Set Mug-Off Banter Topic"):
    topic = discord.ui.TextInput(
        label="Topic / Theme",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=200,
        placeholder="Example: Roast them like IMVU courtroom drama",
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message(
                "This only works inside a server.", ephemeral=True
            )
            return
        cfg = get_guild_config(interaction.guild.id)
        value = str(self.topic.value or "").strip()
        cfg.topic = value

        if value:
            msg = (
                "✅ New banter topic set for this server:\n"
                f"> {value}\n\n"
                "Future Mug-Off lines will lean into this theme."
            )
        else:
            msg = (
                "✅ Banter topic cleared for this server.\n"
                "Future Mug-Off lines will use general Mug-Off chaos only."
            )
        await interaction.response.send_message(msg, ephemeral=True)

# ------------- Slash commands -------------

@bot.tree.command(name="mugoff_config", description="(Admin) Configure tournament and banter mode.")
async def mugoff_config(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "This command only works in a server.", ephemeral=True
        )
        return

    user = interaction.user
    is_admin = user.guild_permissions.administrator
    is_owner = (MUGOFF_OWNER_ID != 0 and user.id == MUGOFF_OWNER_ID)

    if not (is_admin or is_owner):
        await interaction.response.send_message(
            "Only server admins or Mike can change Mug-Off settings.",
            ephemeral=True,
        )
        return

    await interaction.response.send_modal(MugoffConfigModal())

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter topic for Mug-Off.")
async def mugoff_topic(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "This command only works in a server.", ephemeral=True
        )
        return

    user = interaction.user
    is_admin = user.guild_permissions.administrator
    is_owner = (MUGOFF_OWNER_ID != 0 and user.id == MUGOFF_OWNER_ID)

    if not (is_admin or is_owner):
        await interaction.response.send_message(
            "Only server admins or Mike can set the topic.",
            ephemeral=True,
        )
        return

    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugoff_news_link", description="(Admin) Link this channel as IMVU/news source for Mug-Off.")
async def mugoff_news_link(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "This only works in a server.", ephemeral=True
        )
        return

    user = interaction.user
    is_admin = user.guild_permissions.administrator
    is_owner = (MUGOFF_OWNER_ID != 0 and user.id == MUGOFF_OWNER_ID)

    if not (is_admin or is_owner):
        await interaction.response.send_message(
            "Only server admins or Mike can link a news channel.",
            ephemeral=True,
        )
        return

    guild_id = interaction.guild.id
    news_channels[guild_id] = interaction.channel.id
    await interaction.response.send_message(
        "✅ This channel is now linked as the news source for Mug-Off.",
        ephemeral=True,
    )

@bot.tree.command(name="mugoff", description="Start a Mug-Off game.")
async def mugoff_cmd(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "You can only start Mug-Off in a server.", ephemeral=True
        )
        return

    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        await interaction.response.send_message(
            "Please start Mug-Off in a normal text channel.",
            ephemeral=True,
        )
        return

    if channel.id in active_games and active_games[channel.id].started:
        await interaction.response.send_message(
            "There is already a Mug-Off running in this channel.",
            ephemeral=True,
        )
        return

    guild_id = interaction.guild.id
    cfg = get_guild_config(guild_id)

    # Compute tournament game number if applicable
    current_game_number: Optional[int] = None
    if cfg.tournament_mode:
        games_played = get_games_played(guild_id)
        current_game_number = games_played + 1

    # Planned total games (per-guild) with env fallback
    planned_total = cfg.total_games or TOTAL_TOURNEY_GAMES

    game_cfg = GameConfig(
        dark_mode=cfg.dark_mode,
        tournament_mode=cfg.tournament_mode,
        topic=cfg.topic,
        total_tourney_games=planned_total,
        current_game_number=current_game_number,
    )

    host = interaction.user
    gs = GameState(
        guild_id=guild_id,
        channel_id=channel.id,
        host_id=host.id,
        config=game_cfg,
    )
    active_games[channel.id] = gs

    # Build lobby embed
    title = "Mug-Off"
    if game_cfg.tournament_mode and game_cfg.current_game_number:
        title = f"Mug-Off — Game {game_cfg.current_game_number} of {game_cfg.total_tourney_games}"

    mode_label = "Dark AP+" if game_cfg.dark_mode else "Normal"
    tourney_label = "Tournament" if game_cfg.tournament_mode else "Standard"
    topic_line = f"**Topic:** {game_cfg.topic}\n" if game_cfg.topic else ""

    desc = (
        f"**Mode:** {tourney_label} · **Edition:** {mode_label}\n"
        f"{topic_line}\n"
        "Click **⚔️ Join Mug-Off** to enter this game.\n"
        "The game will start automatically after the countdown.\n"
        "You have about a minute before the swords lock."
    )

    embed = discord.Embed(
        title=title,
        description=desc,
        colour=mugoff_embed_colour(game_cfg.dark_mode),
    )

    embed.add_field(name="Players joined", value="None yet.", inline=False)
    if game_cfg.tournament_mode and game_cfg.current_game_number:
        embed.set_footer(text=f"Lobby open — Game {game_cfg.current_game_number} of {game_cfg.total_tourney_games}")
    else:
        embed.set_footer(text="Lobby open — drag your victims in.")

    view = MugOffJoinView(host=host, game_cfg=game_cfg, game_state=gs)
    await interaction.response.send_message(embed=embed, view=view)
    sent = await interaction.original_response()
    view.message = sent

    # Start countdown task
    asyncio.create_task(join_countdown(interaction, view, gs))

async def join_countdown(interaction: discord.Interaction, view: MugOffJoinView, gs: GameState):
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        return

    game_cfg = gs.config

    async def send_countdown_embed(seconds_left: int):
        if not interaction.guild:
            return

        # Title text
        if game_cfg.tournament_mode and game_cfg.current_game_number:
            title = f"{seconds_left} Seconds Left! (Game {game_cfg.current_game_number} of {game_cfg.total_tourney_games})"
        else:
            title = f"{seconds_left} Seconds Left!"

        context = build_banter_context(interaction)
        evt = "join_30s" if seconds_left == 30 else "join_15s"

        line = await ai_banter(
            event_type=evt,
            killer_name=None,
            victim_name=None,
            extra_context=context,
            dark_mode=game_cfg.dark_mode,
            tournament=game_cfg.tournament_mode,
        )

        # Build a clickable link back to the lobby message
        if view.message:
            lobby_url = view.message.jump_url
            join_line = f"Click the **⚔️ Join Mug-Off** button here: [Slide here]({lobby_url})"
        else:
            join_line = "Click the **⚔️ Join Mug-Off** button on the lobby message above."

        desc = (
            f"{seconds_left} seconds left to join.\n"
            f"{line}\n\n"
            f"{join_line}"
        )

        joined_count = len(gs.players)
        footer_line = await ai_banter(
            event_type="status_footer",
            killer_name=None,
            victim_name=None,
            extra_context=context,
            dark_mode=game_cfg.dark_mode,
            tournament=game_cfg.tournament_mode,
        )

        embed = discord.Embed(
            title=f"⏳ {title}",
            description=desc,
            colour=mugoff_embed_colour(game_cfg.dark_mode),
        )

        embed.set_footer(text=f"{joined_count} joined — {footer_line}")
        await channel.send(embed=embed)


    # Wait 30 seconds
    await asyncio.sleep(30)
    if view.locked:
        return
    await send_countdown_embed(30)

    # Wait another 15 seconds (total 45)
    await asyncio.sleep(15)
    if view.locked:
        return
    await send_countdown_embed(15)

    # Final wait to 60s total
    await asyncio.sleep(15)
    if view.locked:
        return

    # Auto lock if enough players, otherwise cancel
    if len(gs.players) >= 2:
        await lock_and_start_game(interaction, view, gs)
    else:
        view.locked = True
        for child in view.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        if view.message:
            try:
                embed = view.message.embeds[0]
                embed.set_footer(text="Lobby closed — not enough players joined.")
                await view.message.edit(embed=embed, view=view)
            except Exception as e:
                print(f"[MUGOFF] failed to edit lobby on auto-cancel: {e}")
        active_games.pop(gs.channel_id, None)


async def lock_and_start_game(interaction: discord.Interaction, view: MugOffJoinView, gs: GameState):
    view.locked = True
    gs.started = True

    # Disable buttons
    for child in view.children:
        if isinstance(child, discord.ui.Button):
            child.disabled = True
    if view.message:
        try:
            await view.message.edit(view=view)
        except Exception as e:
            print(f"[MUGOFF] failed to disable lobby buttons: {e}")

    channel = interaction.channel
    guild = interaction.guild
    if not isinstance(channel, discord.TextChannel) or not guild:
        return

    # Prepare game state
    gs.alive_ids = list(gs.players)
    random.shuffle(gs.alive_ids)
    gs.dead_ids = []
    gs.death_round.clear()
    gs.revived_once.clear()
    gs.revive_shield.clear()

    # --- Prize Pool embed ---
    locked_count = len(gs.alive_ids)
    context = build_banter_context(interaction)

    prize_line = await ai_banter(
        event_type="prize_pool",
        killer_name=None,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )

    chapter_name = guild.name if guild else "This server"

    prize_desc = (
        "**Reward:** 1 WIN = 2 wishlist gifts 🎁\n"
        f"**Headcount:** {locked_count}\n"
        f"**Chapter:** {chapter_name}\n"
        f"**Bragging Rights:** {prize_line}"
    )

    prize_embed = discord.Embed(
        title="💰 Mug-Off Prize Pool 💰",
        description=prize_desc,
        colour=mugoff_embed_colour(gs.config.dark_mode),
    )

    await channel.send(embed=prize_embed)

    # --- Players Locked embed ---
    locked_title = "Players Locked"
    if gs.config.tournament_mode and gs.config.current_game_number:
        locked_title = f"Players Locked (Game {gs.config.current_game_number} of {gs.config.total_tourney_games})"

    target_member = None
    if gs.alive_ids:
        target_member = guild.get_member(random.choice(gs.alive_ids))

    locked_line = await ai_banter(
        event_type="players_locked",
        killer_name=target_member.display_name if target_member else None,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )


    desc = (
        f"✅ **{locked_count} players locked in. ⚔️ Join is now closed.**\n"
        f"{locked_line}"
    )

    footer_line = await ai_banter(
        event_type="status_footer",
        killer_name=None,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )

    embed = discord.Embed(
        title=f"🔒 {locked_title}",
        description=desc,
        colour=mugoff_embed_colour(gs.config.dark_mode),
    )

    embed.set_footer(text=f"{locked_count} locked — {footer_line}")
    await channel.send(embed=embed)

    # Start main game loop
    await run_mugoff_game(channel, guild, gs)

# ------------- Main game loop (2-kill, clapbacks, revives) -------------

async def run_mugoff_game(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    """
    Mug-Off round loop with:
      - solo kills
      - chance of self-kill
      - chance of two-kill (killer takes out 2)
      - early-game revive events
      - adaptive clapback embeds (1–3 lines)
    """
    while len(gs.alive_ids) > 1:
        await asyncio.sleep(3)  # short pause between rounds
        gs.round_number += 1

        # Possibly do a revive early in game (rounds 2-3) if enough dead
        if gs.round_number in (2, 3) and len(gs.dead_ids) >= 1:
            if random.random() < 0.5:  # 50% chance to trigger a revive event
                await do_revive_event(channel, guild, gs)

        # --- Decide what kind of event happens this round ---
        alive = list(gs.alive_ids)
        random.shuffle(alive)

        event_type = "solo_kill"
        killer_id: Optional[int] = None
        victim_ids: List[int] = []

        if len(alive) == 2:
            # final 1v1: no self-kills or two-kills
            killer_id, victim_id = alive
            victim_ids = [victim_id]
            event_type = "solo_kill"
        else:
            roll = random.random()
            if roll < 0.15:
                # self-kill
                killer_id = random.choice(alive)
                victim_ids = [killer_id]
                event_type = "self_kill"
            elif roll < 0.35 and len(alive) >= 3:
                # two-kill (killer + 2 victims)
                sample = random.sample(alive, 3)
                killer_id = sample[0]
                victim_ids = sample[1:]
                event_type = "two_kill"
            else:
                # normal solo kill
                killer_id, victim_id = random.sample(alive, 2)
                victim_ids = [victim_id]
                event_type = "solo_kill"

        # Respect revive shield: victims cannot be people just revived last round
        if gs.revive_shield:
            shielded_victims = [vid for vid in victim_ids if vid in gs.revive_shield]
            if shielded_victims:
                candidates = [uid for uid in gs.alive_ids if uid not in gs.revive_shield or uid == killer_id]
                if event_type == "two_kill" and len(candidates) >= 3:
                    sample = random.sample(candidates, 3)
                    killer_id = sample[0]
                    victim_ids = sample[1:]
                elif event_type in ("solo_kill", "self_kill") and len(candidates) >= 2:
                    killer_id, new_victim = random.sample(candidates, 2)
                    victim_ids = [new_victim]
                    event_type = "solo_kill" if killer_id != new_victim else "self_kill"
        gs.revive_shield.clear()

        killer = guild.get_member(killer_id) if killer_id is not None else None
        victim_members = [guild.get_member(vid) for vid in victim_ids]

        context = build_banter_context(channel)

        # --- Build description & update state ---
        if event_type == "self_kill" and killer:
            line = await ai_banter(
                event_type="self_kill",
                killer_name=killer.display_name,
                victim_name=None,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
            desc = f"💣 **{killer.display_name} just mugged themself off.**\n{line}"

            if killer_id in gs.alive_ids:
                gs.alive_ids.remove(killer_id)
                gs.dead_ids.append(killer_id)
                gs.death_round[killer_id] = gs.round_number

        elif event_type == "two_kill" and killer and len(victim_members) == 2:
            v_names = [m.display_name for m in victim_members if m]
            joined_victims = " and ".join(v_names) if v_names else "two others"

            line = await ai_banter(
                event_type="two_kill",
                killer_name=killer.display_name,
                victim_name=joined_victims,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
            desc = f"💥 **{killer.display_name} just wiped {joined_victims}.**\n{line}"

            for vid in victim_ids:
                if vid in gs.alive_ids:
                    gs.alive_ids.remove(vid)
                    gs.dead_ids.append(vid)
                    gs.death_round[vid] = gs.round_number

        else:
            # solo_kill
            if killer and victim_members and victim_members[0]:
                victim = victim_members[0]
                line = await ai_banter(
                    event_type="solo_kill",
                    killer_name=killer.display_name,
                    victim_name=victim.display_name,
                    extra_context=context,
                    dark_mode=gs.config.dark_mode,
                    tournament=gs.config.tournament_mode,
                )
                desc = f"⚔️ **{killer.display_name} just took out {victim.display_name}.**\n{line}"
            else:
                desc = "Someone just got removed in mysterious circumstances."

            for vid in victim_ids:
                if vid in gs.alive_ids:
                    gs.alive_ids.remove(vid)
                    gs.dead_ids.append(vid)
                    gs.death_round[vid] = gs.round_number

        # --- Main round embed (kill/two-kill/self) ---
        alive_count = len(gs.alive_ids)
        footer_line = await ai_banter(
            event_type="status_footer",
            killer_name=None,
            victim_name=None,
            extra_context=context,
            dark_mode=gs.config.dark_mode,
            tournament=gs.config.tournament_mode,
        )

        title = f"Mug-Off — Round {gs.round_number}"
        if gs.config.tournament_mode and gs.config.current_game_number:
            title = f"Mug-Off Tournament — Game {gs.config.current_game_number} / Round {gs.round_number}"

        embed = discord.Embed(
            title=title,
            description=desc,
            colour=mugoff_embed_colour(gs.config.dark_mode),
        )

        embed.set_footer(text=f"{alive_count} left — {footer_line}")
        await channel.send(embed=embed)

        # --- Clapback embed (extra roast, 1–3 lines depending on lobby size) ---
        if killer and victim_ids:
            total_players = len(gs.players)
            victim_names = [m.display_name for m in victim_members if m]
            joined_victims = " and ".join(victim_names) if victim_names else None

            lines: List[str] = []

            # Always have a main clapback line
            main_line = await ai_banter(
                event_type="clapback_main",
                killer_name=killer.display_name,
                victim_name=joined_victims,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
            if main_line:
                lines.append(main_line)

            # If at least 4 players originally joined, add a crowd-style reaction line
            if total_players >= 4:
                crowd_line = await ai_banter(
                    event_type="clapback_crowd",
                    killer_name=killer.display_name,
                    victim_name=joined_victims,
                    extra_context=context,
                    dark_mode=gs.config.dark_mode,
                    tournament=gs.config.tournament_mode,
                )
                if crowd_line:
                    lines.append(crowd_line)

            # If 9+ players joined, add a third line:
            #  - in dark/AP+ mode this can act like an AP+ disclaimer roast
            #  - in normal mode it's just extra chaos commentary
            if total_players >= 9:
                extra_event = (
                    "clapback_ap_disclaimer" if gs.config.dark_mode else "clapback_extra"
                )
                extra_line = await ai_banter(
                    event_type=extra_event,
                    killer_name=killer.display_name,
                    victim_name=joined_victims,
                    extra_context=context,
                    dark_mode=gs.config.dark_mode,
                    tournament=gs.config.tournament_mode,
                )
                if extra_line:
                    lines.append(extra_line)

            desc_clap = "\n".join(lines).strip()

            if desc_clap:
                clap_title = f"Clapback {gs.round_number}"
                clap_embed = discord.Embed(
                    title=f"⚔️ {clap_title}",
                    description=desc_clap,
                    colour=mugoff_embed_colour(gs.config.dark_mode),
                )

                await channel.send(embed=clap_embed)

    # Game finished
    await handle_game_end(channel, guild, gs)
    active_games.pop(gs.channel_id, None)

# ------------- Revive logic -------------
# ------------- Revive logic -------------

async def do_revive_event(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    """
    Revival logic:
      - Only early rounds (called from run_mugoff_game)
      - Picks from dead_ids with weighting:
          * earlier deaths get more weight
          * players begging 'revive me' get bonus weight
          * players already revived once are skipped
      - Revived player gets one-round shield from death
    """
    # Candidates: dead, not already revived once
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates:
        return

    # Build weights
    gset = revive_beggars.get(guild.id, set())
    weights: List[int] = []
    for uid in candidates:
        # earlier death round = higher base weight
        died_on = gs.death_round.get(uid, gs.round_number)
        base = max(1, 8 - died_on)  # died on round 1 => weight 7, later => lower
        if uid in gset:
            base += 3  # bonus for screaming "revive me"
        weights.append(base)

    revived_id = random.choices(candidates, weights=weights, k=1)[0]

    if revived_id in gs.alive_ids:
        return

    # Move from dead back to alive
    gs.dead_ids.remove(revived_id)
    gs.alive_ids.append(revived_id)
    gs.revive_shield.add(revived_id)
    gs.revived_once.add(revived_id)

    member = guild.get_member(revived_id)
    name = member.display_name if member else "Someone"

    context = build_banter_context(channel)

    line = await ai_banter(
        event_type="revival",
        killer_name=name,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )

    alive_count = len(gs.alive_ids)
    footer_line = await ai_banter(
        event_type="status_footer",
        killer_name=None,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )

    embed = discord.Embed(
        title="🩺 Revival Alert",
        description=f"The graveyard glitches and **{name}** is dragged back into the lobby.\n{line}",
        colour=mugoff_embed_colour(gs.config.dark_mode),
    )
    embed.set_footer(text=f"{alive_count} left — {footer_line}")
    await channel.send(embed=embed)


# ------------- Game end + MugWar-OFF -------------

async def handle_game_end(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    if not gs.alive_ids:
        embed = discord.Embed(
            title="Mug-Off — Final Verdict",
            description="Everyone managed to take everyone out. Impressive, in a chaotic way.",
            colour=mugoff_embed_colour(gs.config.dark_mode),
        )
        await channel.send(embed=embed)
        return

    winner_id = gs.alive_ids[0]
    winner = guild.get_member(winner_id)
    winner_name = winner.display_name if winner else "Someone"

    context = build_banter_context(channel)

    if gs.config.tournament_mode:
        event_type = "tournament_winner"
    else:
        event_type = "winner"

    line = await ai_banter(
        event_type=event_type,
        killer_name=winner_name,
        victim_name=None,
        extra_context=context,
        dark_mode=gs.config.dark_mode,
        tournament=gs.config.tournament_mode,
    )

    if gs.config.tournament_mode and gs.config.current_game_number:
        title = f"Round {gs.round_number} — Game {gs.config.current_game_number} of {gs.config.total_tourney_games} (Final)"
    else:
        title = "Mug-Off — Final Verdict"

    desc = f"👑 **Winner:** {winner_name}\n{line}"

    embed = discord.Embed(
        title=title,
        description=desc,
        colour=mugoff_embed_colour(gs.config.dark_mode),
    )

    # Tournament: record win in DB
    if gs.config.tournament_mode:
        record_win(guild.id, winner_id)
        games_played = get_games_played(guild.id)
        embed.add_field(
            name="MugWar progress",
            value=f"Game {games_played} of {gs.config.total_tourney_games} completed (you can stop any time with /mugwar_off).",
            inline=False,
        )
        embed.set_footer(text="Tournament game logged — use /mugwar_off when the season is done.")
    else:
        embed.set_footer(text="Case closed. Start a new game with /mugoff.")

    await channel.send(embed=embed)

@bot.tree.command(name="mugwar_off", description="(Admin) Close the MugWar season and show stats.")
async def mugwar_off(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "This only works in a server.", ephemeral=True
        )
        return

    user = interaction.user
    is_admin = user.guild_permissions.administrator
    is_owner = (MUGOFF_OWNER_ID != 0 and user.id == MUGOFF_OWNER_ID)

    if not (is_admin or is_owner):
        await interaction.response.send_message(
            "Only server admins or Mike can end MugWar.",
            ephemeral=True,
        )
        return

    guild = interaction.guild
    rows = get_wins_for_guild(guild.id)

    if not rows:
        await interaction.response.send_message(
            "No recorded tournament wins for this season yet.",
            ephemeral=True,
        )
        return

    # Compute stats
    games_played = sum(r["wins"] for r in rows)
    total_gifts = games_played * 2  # 2 wishlist gifts per win

    def name_for(uid: int) -> str:
        m = guild.get_member(uid)
        return m.display_name if m else f"<user {uid}>"

    # Top 3 embed
    top3 = rows[:3]
    lines_top3 = [f"**{name_for(r['user_id'])}** — {r['wins']} wins" for r in top3]

    embed_top = discord.Embed(
        title="🏆 Top 3 MugWar Champs",
        description="\n".join(lines_top3),
        colour=discord.Colour.gold(),
    )
    embed_top.set_footer(text=f"Season: {games_played} games completed.")

    # Crown Holder embed (all winners)
    lines_crown = []
    for r in rows:
        nm = name_for(r["user_id"])
        wins = r["wins"]
        gifts = wins * 2
        lines_crown.append(f"**{nm}** — {wins} wins = {gifts} wishlist gifts 🎁")

    embed_crown = discord.Embed(
        title="👑 Crown Holder 👑",
        description="\n".join(lines_crown) + f"\n\n**Total wishlist gifts awarded: {total_gifts}**",
        colour=discord.Colour.gold(),
    )

    # Closing embed
    embed_close = discord.Embed(
        title="✅ MugWar is officially over",
        description=(
            f"Legends this season, lobby snacks tomorrow.\n"
            f"Season ran for **{games_played} games** in **{guild.name}**.\n\n"
            "Enjoy the crown while it’s hot; the next MugWar will be worse on purpose."
        ),
        colour=discord.Colour.green(),
    )

    await interaction.response.send_message(embed=embed_top)
    await interaction.followup.send(embed=embed_crown)
    await interaction.followup.send(embed=embed_close)

    # Clear wins for next season
    clear_wins_for_guild(guild.id)

# ------------- Startup -------------

@bot.event
async def on_ready():
    init_db()
    try:
        synced = await bot.tree.sync()
        print(f"[MUGOFF] Logged in as {bot.user} — synced {len(synced)} commands.")
    except Exception as e:
        print(f"[MUGOFF] Error syncing commands: {e}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)



