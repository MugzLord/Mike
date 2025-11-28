import os
import asyncio
import random
import sqlite3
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
    topic: str = ""
    news_channel_id: Optional[int] = None
    total_games: Optional[int] = None  # planned games for MugWar (optional)

guild_configs: Dict[int, GuildConfig] = {}

def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id not in guild_configs:
        guild_configs[guild_id] = GuildConfig()
    return guild_configs[guild_id]

# News + chat context
news_channels: Dict[int, int] = {}
guild_news_context: Dict[int, str] = {}
chat_buffers: Dict[int, List[str]] = {}
MAX_CHAT_LINES = 20

revive_beggars: Dict[int, Set[int]] = {}

# ------------- Game state -------------

@dataclass
class GameConfig:
    dark_mode: bool
    tournament_mode: bool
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
        "model": "gpt-4.1-mini",  # <- change this
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": 70,
        "temperature": 1.05,
    }


    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=20) as resp:
                if resp.status != 200:
                    text = await resp.text()
                    print(f"[MUGOFF AI] HTTP {resp.status}: {text}")
                    return None
                data = await resp.json()
    except Exception as e:
        print(f"[MUGOFF AI] request error: {e}")
        return None

    try:
        content = data["choices"][0]["message"]["content"]
        return content.strip()
    except Exception as e:
        print(f"[MUGOFF AI] parse error: {e}")
        return None

def basic_fallback_banter(event_type: str,
                          killer_name: Optional[str] = None,
                          victim_name: Optional[str] = None) -> str:
    """Non-AI backup banter with some variety so it doesn't feel broken."""
    base = killer_name or victim_name or "Someone"

    if event_type == "solo_kill" and killer_name and victim_name:
        templates = [
            f"{killer_name} just mugged off {victim_name} so hard the lobby went quiet.",
            f"{killer_name} treated {victim_name} like background decoration and moved on.",
            f"{killer_name} deleted {victim_name} from this round like an old chat log.",
        ]
        return random.choice(templates)

    if event_type == "two_kill" and killer_name and victim_name:
        templates = [
            f"{killer_name} wiped {victim_name} and turned the round into a crime scene.",
            f"{killer_name} cleared a whole corner of the lobby in one swing.",
            f"{killer_name} sent two avatars straight back to loading screen.",
        ]
        return random.choice(templates)

    if event_type == "self_kill" and killer_name:
        templates = [
            f"{killer_name} managed to mug themself off before anyone else had the chance.",
            f"{killer_name} tripped over their own attitude and exited the round.",
            f"{killer_name} rage-quit so hard it counted as a self-KO.",
        ]
        return random.choice(templates)

    if event_type in ("winner", "tournament_winner") and killer_name:
        templates = [
            f"{killer_name} walks away with the crown while everyone else pretends they weren’t trying.",
            f"{killer_name} just upgraded from lobby gossip to legend status.",
            f"{killer_name} won and the rest are rehearsing excuses in DMs.",
        ]
        return random.choice(templates)

    if event_type == "prize_pool":
        templates = [
            "This victory hits harder than any runner-up trying to act like they matter.",
            "Whoever wins this will be insufferable in chat for a week.",
            "These wishlist gifts come with lifetime bragging rights attached.",
        ]
        return random.choice(templates)

    if event_type == "status_footer":
        options = ["chaos", "messy", "unserious", "feral"]
        return random.choice(options)

    if event_type.startswith("join_"):
        options = [
            "hit the sword.",
            "tap in or miss the drama.",
            "join before the gates slam.",
        ]
        return random.choice(options)

    if event_type == "players_locked":
        options = [
            "doors shut.",
            "no more late entries.",
            "too late to be brave.",
        ]
        return random.choice(options)

    if event_type == "revival" and killer_name:
        options = [
            f"{killer_name} just escaped the graveyard again.",
            f"{killer_name} respawned like the drama wasn’t finished.",
            f"{killer_name} clawed back in from the IMVU afterlife.",
        ]
        return random.choice(options)

    if event_type.startswith("clapback") and killer_name:
        options = [
            f"{killer_name} added insult to injury without even trying.",
            f"{killer_name} turned the chat into a witness statement.",
            f"{killer_name} made sure everyone heard that one.",
        ]
        return random.choice(options)

    # generic backup
    options = [
        f"{base} just caused problems on purpose.",
        f"{base} made the lobby more dramatic.",
        f"{base} turned this round into a group chat screenshot.",
    ]
    return random.choice(options)

# ------------- Banter generator -------------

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
    """
    # Only cheap stuff we keep as non-AI
    LIGHT_EVENTS = {
        "prize_pool",      # non-AI
        "players_locked",  # non-AI
    }

    # If we want to keep these cheap, they stay here.
    if event_type in LIGHT_EVENTS:
        return basic_fallback_banter(event_type, killer_name, victim_name)

    # Fallback if we don't have an API key at all
    if not OPENAI_API_KEY:
        return basic_fallback_banter(event_type, killer_name, victim_name)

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

    if dark_mode:
        # 🔥 DARK AP+ MODE – sultry
        system_prompt = (
            "You are Mug-Off, a chaotic British roast voice for a Discord game. "
            "You write ONE short, punchy banter line per request.\n\n"
            "Dark AP+ mode guidelines:\n"
            "- Tone: sultry, teasing, flirtatious, with cheeky double meanings.\n"
            "- Suggest tension, chemistry and late-night lobby energy.\n"
            "- Stay strictly PG-13: no explicit sexual acts, no explicit body-part details, no minors.\n"
            "- Do NOT use the words 'AP+' or 'dark mode' in the reply; show it through vibe only.\n\n"
            "General rules for all modes:\n"
            "- Sarcastic, witty, IMVU/Discord drama, British humour.\n"
            "- Never mention AI, bots, code, or OpenAI.\n"
            "- If you ever credit anything, you may joke that 'Mike planned this', but rarely.\n\n"
            "If event_type is 'status_footer':\n"
            "- You MUST answer with ONLY 1–2 words, no emojis.\n"
            "- Make it a simple mood label after 'X —', e.g. 'pure chaos', 'fully feral'.\n"
            "- Do NOT mention specific people, food, body parts, or comparisons (no 'X is dryer than Y').\n"
            "For all other event types:\n"
            "- Answer with ONE short sentence, no emojis."
        )
    else:
        # ⚔ NORMAL MODE – pure roast, not sultry
        system_prompt = (
            "You are Mug-Off, a chaotic British roast voice for a Discord game. "
            "You write ONE short, punchy banter line per request.\n\n"
            "Normal mode guidelines:\n"
            "- Tone: chaotic roast, ego slaps, IMVU/Discord drama, no sexual or flirty vibe.\n"
            "- Focus on attitude, embarrassment, reputation, and lobby chaos.\n"
            "- No romantic or sultry wording here; keep it playful and sharp instead.\n\n"
            "General rules for all modes:\n"
            "- Sarcastic, witty, British humour.\n"
            "- Never mention AI, bots, code, or OpenAI.\n"
            "- If you ever credit anything, you may joke that 'Mike planned this', but rarely.\n\n"
            "If event_type is 'status_footer':\n"
            "- You MUST answer with ONLY 1–2 words, no emojis.\n"
            "- Make it a simple mood label after 'X —', e.g. 'pure chaos', 'messy lobby'.\n"
            "- Do NOT mention specific people, food, body parts, or comparisons (no 'X is dryer than Y').\n"
            "For all other event types:\n"
            "- Answer with ONE short sentence, no emojis."
        )

    user_prompt = (
        f"Context: {ctx_str}.\n"
        "Use the names naturally. If one of the names never appears in the chat excerpt, "
        "you may treat them as a silent lurker.\n"
        "If the mode is AP+ (dark), you can let the line feel sultry and teasing, with playful AP+ "
        "disclaimers blended into the roast, but still PG-13.\n"
        "If event_type is 'status_footer', answer ONLY with a 1–2 word phrase."
    )

    line = await call_openai_chat(system_prompt, user_prompt)
    if not line:
        # If the API call fails, fall back to our non-AI banter so it still feels alive
        return basic_fallback_banter(event_type, killer_name, victim_name)

    # Keep only the first line if the model added extras
    if "\n" in line:
        line = line.split("\n", 1)[0].strip()

    # Special handling for ultra-short status footers
    if event_type == "status_footer":
        # strip punctuation
        for ch in [".", "!", "?", ",", ";", ":", "'", "\""]:
            line = line.replace(ch, "")
        words = line.split()
        if not words:
            return "chaos"

        # hard ban certain words / patterns just in case
        banned = {"left", "remaining", "than", "like"}
        words = [w for w in words if w.lower() not in banned]

        if not words:
            return "chaos"

        # max 2 words, super short
        words = words[:2]

        # avoid ending on weak connectors
        weak_endings = {"to", "of", "and", "or", "but", "so", "yet", "the", "a", "an", "in", "on", "at", "for"}
        while len(words) > 1 and words[-1].lower() in weak_endings:
            words.pop()

        if not words:
            return "chaos"

        return " ".join(words)

    # ---- Trim main banter lines (kills, revivals, winners) ----
    SHORT_EVENTS = {
        "solo_kill",
        "two_kill",
        "self_kill",
        "revival",
        "winner",
        "tournament_winner",
    }

    if event_type in SHORT_EVENTS:
        words = line.split()
        if words:
            # hard cap for the sentence length
            max_words = 16
            words = words[:max_words]

            # clean up bad endings (same idea as footer)
            weak_endings = {
                "to", "of", "and", "or", "but", "so", "yet",
                "the", "a", "an", "in", "on", "at", "for",
                "with", "from", "by", "like", "as", "about",
            }
            while len(words) > 4 and words[-1].lower() in weak_endings:
                words.pop()

            line = " ".join(words)

    return line

# ------------- Context builder -------------

def build_banter_context(source, *, include_chat: bool = True) -> str:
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

# ------------- Events to track chat & news -------------

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    await bot.process_commands(message)

    if not message.guild:
        return

    guild_id = message.guild.id
    channel_id = message.channel.id
    content = message.content.strip()
    if not content:
        return

    clean = content.replace("\n", " ")
    line = f"{message.author.display_name}: {clean}"
    buf = chat_buffers.setdefault(channel_id, [])
    buf.append(line)
    if len(buf) > MAX_CHAT_LINES:
        overflow = len(buf) - MAX_CHAT_LINES
        del buf[0:overflow]

    lower = content.lower()
    if "revive" in lower or "rev me" in lower or "rez me" in lower:
        gset = revive_beggars.setdefault(guild_id, set())
        gset.add(message.author.id)

    if guild_id in news_channels and news_channels[guild_id] == channel_id:
        summary = content.strip().replace("\n", " ")
        if len(summary) > 200:
            summary = summary[:200] + "..."
        guild_news_context[guild_id] = summary

# ------------- Views & modals -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, host: discord.Member, game_cfg: GameConfig, game_state: GameState):
        super().__init__(timeout=None)
        self.host = host
        self.game_cfg = game_cfg
        self.game_state = game_state
        self.message: Optional[discord.Message] = None
        self.locked: bool = False

    async def on_timeout(self) -> None:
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

        if t_raw in ("on", "yes", "y", "true", "1"):
            cfg.tournament_mode = True
        elif t_raw in ("off", "no", "n", "false", "0"):
            cfg.tournament_mode = False

        if m_raw in ("dark", "d"):
            cfg.dark_mode = True
        elif m_raw in ("normal", "n"):
            cfg.dark_mode = False

        if g_raw:
            try:
                games_int = int(g_raw)
                if games_int < 1:
                    games_int = 1
                cfg.total_games = games_int
            except ValueError:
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
        max_length=1800,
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
            # keep full topic internally
            preview = value

            # keep the *message* under 2000 chars so Discord won't cry
            if len(preview) > 1800:
                preview = preview[:1800] + "..."

            msg = (
                "✅ New banter topic set for this server:\n"
                f"> {preview}\n\n"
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

    # Planned games from config (what you set in /mugoff_config)
    planned_total = cfg.total_games or TOTAL_TOURNEY_GAMES

    current_game_number: Optional[int] = None
    if cfg.tournament_mode:
        games_played = get_games_played(guild_id)
        current_game_number = games_played + 1

        # If we’ve gone past the original plan, stretch the total
        if current_game_number > planned_total:
            planned_total = current_game_number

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

    title = "Mug-Off"
    if game_cfg.tournament_mode and game_cfg.current_game_number:
        title = f"Mug-Off — Game {game_cfg.current_game_number} of {game_cfg.total_tourney_games}"

    mode_label = "Dark AP+" if game_cfg.dark_mode else "Normal"
    tourney_label = "Tournament" if game_cfg.tournament_mode else "Standard"
    
    desc = (
        f"**Mode:** {tourney_label} · **Edition:** {mode_label}\n\n"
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

    # AI footer for normal games, keep clean game count for tournament games
    if game_cfg.tournament_mode and game_cfg.current_game_number:
        embed.set_footer(
            text=f"Lobby open — Game {game_cfg.current_game_number} of {game_cfg.total_tourney_games}"
        )
    else:
        # Use AI banter for lobby footer
        footer_context = build_banter_context(interaction)
        footer_line = await ai_banter(
            event_type="status_footer",   # short 1–3 word vibe
            killer_name=None,
            victim_name=None,
            extra_context=footer_context,
            dark_mode=game_cfg.dark_mode,
            tournament=game_cfg.tournament_mode,
        )
        embed.set_footer(text=f"Lobby open — {footer_line}")


    view = MugOffJoinView(host=host, game_cfg=game_cfg, game_state=gs)
    await interaction.response.send_message(embed=embed, view=view)
    sent = await interaction.original_response()
    view.message = sent

    asyncio.create_task(join_countdown(interaction, view, gs))

async def join_countdown(
    interaction: discord.Interaction,
    view: "MugOffJoinView",
    gs: GameState,
):
    """
    Runs a ~60 second lobby countdown:
    - Sends 30s and 15s warning embeds
    - At the end, locks the lobby and starts the game
    This must NEVER crash, or the game will look 'stuck'.
    """
    channel = interaction.channel
    if not isinstance(channel, discord.TextChannel):
        return

    TOTAL_SECONDS = 60
    CHECKPOINTS = {30, 15}
    sent: set[int] = set()


    async def send_countdown_embed(seconds_left: int) -> None:
        # Build banter line
        try:
            context = build_banter_context(channel)
        except Exception as e:
            print(f"[MUGOFF] context error in countdown: {e}")
            context = ""

        try:
            line = await ai_banter(
                event_type=f"join_{seconds_left}",
                killer_name=None,
                victim_name=None,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
        except Exception as e:
            print(f"[MUGOFF] ai_banter error in countdown: {e}")
            line = None

        if not line:
            line = "don’t be shy – jump in."

        # Make the '⚔️ Join Mug-Off' text itself clickable if we have the lobby message
        if view.message:
            lobby_url = view.message.jump_url
            join_line = f"Tap **[⚔️ Join Mug-Off]({lobby_url})** to join."
        else:
            join_line = "Use the **⚔️ Join Mug-Off** button on the lobby message above."

        # One clean line: time + banter
        desc = f"{seconds_left} seconds left to join — {line}\n\n{join_line}"

        if gs.config.tournament_mode and gs.config.current_game_number:
            title = f"⏳ {seconds_left} Seconds Left! (Game {gs.config.current_game_number} of {gs.config.total_tourney_games})"
        else:
            title = f"⏳ {seconds_left} Seconds Left!"

        # Footer banter (very short)
        try:
            footer_line = await ai_banter(
                event_type="status_footer",
                killer_name=None,
                victim_name=None,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
        except Exception as e:
            print(f"[MUGOFF] footer banter error in countdown: {e}")
            footer_line = "chaos"

        joined_count = len(gs.players)

        embed = discord.Embed(
            title=title,
            description=desc,
            colour=mugoff_embed_colour(gs.config.dark_mode),
        )
        embed.set_footer(text=f"{joined_count} joined — {footer_line}")

        try:
            await channel.send(embed=embed)
        except discord.HTTPException as e:
            # Discord 5xx / temporary hiccups should NOT kill the game
            print(f"[MUGOFF] failed to send countdown embed: {e}")

    try:
        remaining = TOTAL_SECONDS
        # Sleep in small chunks so bot stays responsive
        while remaining > 0:
            await asyncio.sleep(1)
            remaining -= 1
        
            if remaining in CHECKPOINTS and remaining not in sent:
                sent.add(remaining)
                await send_countdown_embed(remaining)

        # Countdown over -> lock lobby + start game
        try:
            await lock_and_start_game(interaction, view, gs)
        except Exception as e:
            print(f"[MUGOFF] lock_and_start_game error: {e}")

    except Exception as e:
        # Absolutely last-resort guard so the task never dies silently
        print(f"[MUGOFF] join_countdown crashed: {e}")


async def lock_and_start_game(interaction: discord.Interaction, view: MugOffJoinView, gs: GameState):
    view.locked = True
    gs.started = True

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

    gs.alive_ids = list(gs.players)
    random.shuffle(gs.alive_ids)
    gs.dead_ids = []
    gs.death_round.clear()
    gs.revived_once.clear()
    gs.revive_shield.clear()

    locked_count = len(gs.alive_ids)
    context = build_banter_context(interaction)

    # Prize pool announcement only for Tournament mode
    if gs.config.tournament_mode:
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
            "**Reward:** 1 WIN = 2 WL 🎁\n"
            f"**Headcount:** {locked_count}\n"
            f"**Chapter:** {chapter_name}\n"
            f"**Bragging Rights:** {prize_line}"
        )

        prize_embed = discord.Embed(
            title="💰 Mug-Off Prize Pool 💰",
            description=prize_desc,
            colour=mugoff_embed_colour(gs.config.dark_mode),
        )

        try:
            await channel.send(embed=prize_embed)
        except discord.HTTPException as e:
            print(f"[MUGOFF] failed to send prize embed: {e}")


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

    try:
        await channel.send(embed=embed)
    except discord.HTTPException as e:
        print(f"[MUGOFF] failed to send locked embed: {e}")

    # Even if Discord glitched on the embed, still run the game
    await run_mugoff_game(channel, guild, gs)

# ------------- Main game loop -------------
async def run_mugoff_game(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    while len(gs.alive_ids) > 1:
        await asyncio.sleep(5)
        gs.round_number += 1

        # Optional mid-game revive in rounds 2 or 3
        if gs.round_number in (2, 3) and len(gs.dead_ids) >= 1:
            if random.random() < 0.3:
                await do_revive_event(channel, guild, gs)

        alive = list(gs.alive_ids)
        random.shuffle(alive)

        event_type = "solo_kill"
        killer_id: Optional[int] = None
        victim_ids: List[int] = []

        # ---- choose event type (solo / self / two-kill) ----
        if len(alive) == 2:
            killer_id, victim_id = alive
            victim_ids = [victim_id]
            event_type = "solo_kill"
        else:
            roll = random.random()
            if roll < 0.15:
                killer_id = random.choice(alive)
                victim_ids = [killer_id]
                event_type = "self_kill"
            elif roll < 0.35 and len(alive) >= 3:
                sample = random.sample(alive, 3)
                killer_id = sample[0]
                victim_ids = sample[1:]
                event_type = "two_kill"
            else:
                killer_id, victim_id = random.sample(alive, 2)
                victim_ids = [victim_id]
                event_type = "solo_kill"

        # Respect revive shields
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

        # ========== BUILD ROAST ONLY (no narration line) ==========
        primary_line: Optional[str] = None
        strike_label: str = ""  # this will hold the struck-through victim name(s)

        if event_type == "self_kill" and killer:
            # self mug-off
            primary_line = await ai_banter(
                event_type="self_kill",
                killer_name=killer.display_name,
                victim_name=None,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
            strike_label = f"~~{killer.display_name}~~"

            if killer_id in gs.alive_ids:
                gs.alive_ids.remove(killer_id)
                gs.dead_ids.append(killer_id)
                gs.death_round[killer_id] = gs.round_number

        elif event_type == "two_kill" and killer and len(victim_members) == 2:
            v_names = [m.display_name for m in victim_members if m]
            plain_v = " and ".join(v_names) if v_names else "two others"

            primary_line = await ai_banter(
                event_type="two_kill",
                killer_name=killer.display_name,
                victim_name=plain_v,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )

            # ~~A~~ and ~~B~~
            if v_names:
                strike_label = " and ".join(f"~~{n}~~" for n in v_names)
            else:
                strike_label = "~~two avatars~~"

            for vid in victim_ids:
                if vid in gs.alive_ids:
                    gs.alive_ids.remove(vid)
                    gs.dead_ids.append(vid)
                    gs.death_round[vid] = gs.round_number

        else:
            # solo kill (normal case)
            if killer and victim_members and victim_members[0]:
                victim = victim_members[0]

                primary_line = await ai_banter(
                    event_type="solo_kill",
                    killer_name=killer.display_name,
                    victim_name=victim.display_name,
                    extra_context=context,
                    dark_mode=gs.config.dark_mode,
                    tournament=gs.config.tournament_mode,
                )

                strike_label = f"~~{victim.display_name}~~"
            else:
                # fallback if somehow we lost the names
                primary_line = basic_fallback_banter(
                    "solo_kill",
                    killer_name=killer.display_name if killer else None,
                    victim_name=None,
                )
                strike_label = "~~Someone~~"

            for vid in victim_ids:
                if vid in gs.alive_ids:
                    gs.alive_ids.remove(vid)
                    gs.dead_ids.append(vid)
                    gs.death_round[vid] = gs.round_number

        # If for some reason AI came back empty, plug in a basic line
        if not primary_line:
            primary_line = basic_fallback_banter(
                event_type,
                killer_name=killer.display_name if killer else None,
                victim_name=strike_label.replace("~", "") if strike_label else None,
            )

        # Start with just the AI line
        desc = primary_line

        # If we know who died, strike their name INSIDE the line (only once each)
        if strike_label:
            # strike_label is like "~~Mike~~" or "~~A~~ and ~~B~~"
            raw_names = [n.strip("~") for n in strike_label.split(" and ")]
            for name in raw_names:
                name = name.strip()
                if not name:
                    continue
                idx = desc.find(name)
                if idx != -1:
                    desc = (
                        desc[:idx]
                        + f"~~{desc[idx:idx+len(name)]}~~"
                        + desc[idx+len(name):]
                    )

        # --- Optional extra clapbacks in big lobbies (same embed) ---
        desc_lines = [desc]
        total_players = len(gs.players)  # original join count

        # Decide how many extra clapbacks to add
        extra_claps = 0
        if total_players >= 8:
            extra_claps = 1          # 2 lines total
        if total_players >= 12:
            extra_claps = 2          # 3 lines total

        for _ in range(extra_claps):
            extra = await ai_banter(
                event_type="clapback_extra",
                killer_name=killer.display_name if killer else None,
                victim_name=None,
                extra_context=context,
                dark_mode=gs.config.dark_mode,
                tournament=gs.config.tournament_mode,
            )
            if extra:
                # optional mini-trim so it doesn’t ramble
                words = extra.split()
                if len(words) > 18:
                    extra = " ".join(words[:18])
                desc_lines.append(extra)

        # Final description: 1–3 clapbacks stacked in one embed
        desc = "\n".join(desc_lines)

        # -------- footer line --------
        alive_count = len(gs.alive_ids)
        footer_line = await ai_banter(
            event_type="status_footer",
            killer_name=None,
            victim_name=None,
            extra_context=context,
            dark_mode=gs.config.dark_mode,
            tournament=gs.config.tournament_mode,
        )

        # Title: just the round (and game info if tournament), no "Clapback" wording
        if gs.config.tournament_mode and gs.config.current_game_number:
            title = (
                f"⚔ Round {gs.round_number} — "
                f"Game {gs.config.current_game_number} of {gs.config.total_tourney_games}"
            )
        else:
            title = f"⚔ Round {gs.round_number}"

        embed = discord.Embed(
            title=title,
            description=desc,
            colour=mugoff_embed_colour(gs.config.dark_mode),
        )
        embed.set_footer(text=f"{alive_count} — {footer_line}")
        await channel.send(embed=embed)

    # <- loop finished: 0 or 1 alive left
    await handle_game_end(channel, guild, gs)

# ------------- Revive logic -------------
async def do_revive_event(channel: discord.TextChannel, guild: discord.Guild, gs: GameState):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates:
        return

    gset = revive_beggars.get(guild.id, set())
    weights: List[int] = []
    for uid in candidates:
        died_on = gs.death_round.get(uid, gs.round_number)
        base = max(1, 8 - died_on)
        if uid in gset:
            base += 3
        weights.append(base)

    revived_id = random.choices(candidates, weights=weights, k=1)[0]

    if revived_id in gs.alive_ids:
        return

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
    embed.set_footer(text=f"{alive_count} — {footer_line}")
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
        title = (
            f"Round {gs.round_number} — "
            f"Game {gs.config.current_game_number} of {gs.config.total_tourney_games} (Final)"
        )
    else:
        title = "Mug-Off — Final Verdict"

    # 👉 tweak desc so standard games clearly have no prizes
    if gs.config.tournament_mode:
        desc = f"👑 **Winner:** {winner_name}\n{line}"
    else:
        desc = (
            f"👑 **Winner:** {winner_name}\n"
            f"{line}\n\n"
            "**Prizes:** None for this game – pure Mug-Off chaos only."
        )

    embed = discord.Embed(
        title=title,
        description=desc,
        colour=mugoff_embed_colour(gs.config.dark_mode),
    )

    if gs.config.tournament_mode:
        # log the win (no extra progress text in the embed)
        record_win(guild.id, winner_id)
        # no field, no footer here – keep the embed clean
    else:
        embed.set_footer(text="Case closed. Start a new game with /mugoff.")

    # Main winner embed
    await channel.send(embed=embed)

    # -------- Extra tournament embeds: Crown Holder + Winner's Prize --------
    if gs.config.tournament_mode:
        rows = get_wins_for_guild(guild.id)
        if rows:
            def name_for(uid: int) -> str:
                m = guild.get_member(uid)
                return m.display_name if m else f"<user {uid}>"

            # Crown Holder list (all players with wins this season)
            crown_lines: List[str] = []
            for r in rows:
                nm = name_for(r["user_id"])
                wins = r["wins"]
                gifts = wins * 2
                crown_lines.append(f"**{nm}** — {wins} wins")

            crown_embed = discord.Embed(
                title="👑 Crown Holder 👑",
                description="\n".join(crown_lines),
                colour=discord.Colour.gold(),
            )
            await channel.send(embed=crown_embed)

            # Winner's Prize for THIS game (always 2 wishlist gifts)
            prize_embed = discord.Embed(
                title="🎁 Winner's Prize",
                description=f"**{winner_name}** — 1 WIN = 2 WL 🎁",
                colour=discord.Colour.gold(),
            )
            await channel.send(embed=prize_embed)

    # --- Clear game state so a new Mug-Off can start in this channel ---
    gs.started = False
    if channel.id in active_games:
        try:
            del active_games[channel.id]
        except KeyError:
            pass

            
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
    host_name = interaction.user.display_name  # <- Host Name

    games_played = sum(r["wins"] for r in rows)
    total_gifts = games_played * 2

    def name_for(uid: int) -> str:
        m = guild.get_member(uid)
        return m.display_name if m else f"<user {uid}>"

    top3 = rows[:3]
    lines_top3 = [f"**{name_for(r['user_id'])}** — {r['wins']} wins" for r in top3]

    embed_top = discord.Embed(
        title="🏆 Top 3 MugWar Champs",
        description="\n".join(lines_top3),
        colour=discord.Colour.gold(),
    )
    embed_top.set_footer(text=f"Season: {games_played} games completed.")

    lines_crown = []
    for r in rows:
        nm = name_for(r["user_id"])
        wins = r["wins"]
        gifts = wins * 2
        lines_crown.append(f"**{nm}** — {wins} wins = {gifts} WL 🎁")

    embed_crown = discord.Embed(
        title="👑 Crown Holder 👑",
        description="\n".join(lines_crown) + f"\n\n**Total WL gifts awarded: {total_gifts}**",
        colour=discord.Colour.gold(),
    )

    # 👇 NEW: AI-driven closing line + host name (e.g. YaEli)
    host_name = interaction.user.display_name
    context = build_banter_context(interaction)

    close_line = await ai_banter(
        event_type="season_close",
        killer_name=host_name,      # treat host as the “star” of the outro
        victim_name=None,
        extra_context=context,
        dark_mode=get_guild_config(guild.id).dark_mode,
        tournament=True,
    )

    embed_close = discord.Embed(
        title="✅ MugWar is officially over",
        description=(
            f"Season ran for **{games_played} games** in **{guild.name}**.\n\n"
            f"{close_line}\n\n"
            f"**Prizes handled by {host_name}**"
        ),
        colour=discord.Colour.green(),
    )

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

    clear_wins_for_guild(guild.id)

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






































