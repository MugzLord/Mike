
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

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
from discord import app_commands
from discord.ext import commands


# ============================================================
# CONFIGURATION
# ============================================================

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")
DEFAULT_TOTAL_GAMES = int(os.getenv("MUGOFF_TOTAL_GAMES", "10"))

if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN env var not set")

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)


# ============================================================
# DATABASE
# ============================================================

def _sync_init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS wins "
            "(guild_id INTEGER, user_id INTEGER, wins INTEGER DEFAULT 0, "
            "PRIMARY KEY (guild_id, user_id))"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS test_wins "
            "(guild_id INTEGER, user_id INTEGER, wins INTEGER DEFAULT 0, "
            "PRIMARY KEY (guild_id, user_id))"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS guild_settings "
            "(guild_id INTEGER PRIMARY KEY, topic TEXT NOT NULL DEFAULT '', "
            "total_games INTEGER NOT NULL)"
        )
        con.execute(
            "CREATE TABLE IF NOT EXISTS player_profiles "
            "(user_id INTEGER PRIMARY KEY, pronouns TEXT NOT NULL)"
        )
        con.commit()


async def init_db():
    await asyncio.to_thread(_sync_init_db)


async def get_player_pronouns(user_id: int):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute(
                "SELECT pronouns FROM player_profiles WHERE user_id=?",
                (user_id,)
            ).fetchone()
            return row[0] if row else None

    return await asyncio.to_thread(_sync)


async def save_player_profile(user_id: int, pronouns: str):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                "INSERT INTO player_profiles (user_id, pronouns) "
                "VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "pronouns=excluded.pronouns",
                (user_id, pronouns)
            )
            con.commit()

    await asyncio.to_thread(_sync)


def _wins_table(test: bool) -> str:
    # Test games keep their own leaderboard so they never get paid out.
    return "test_wins" if test else "wins"


async def record_win(
    guild_id: int,
    user_id: int,
    amount: int = 1,
    test: bool = False
):
    table = _wins_table(test)

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                f"INSERT INTO {table} (guild_id, user_id, wins) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id, user_id) "
                "DO UPDATE SET wins=wins+excluded.wins",
                (guild_id, user_id, amount)
            )
            con.commit()

    await asyncio.to_thread(_sync)


async def get_wins_for_guild(guild_id: int, test: bool = False):
    table = _wins_table(test)

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.row_factory = sqlite3.Row
            rows = con.execute(
                f"SELECT user_id, wins FROM {table} "
                "WHERE guild_id=? ORDER BY wins DESC",
                (guild_id,)
            ).fetchall()
            return [dict(row) for row in rows]

    return await asyncio.to_thread(_sync)


async def clear_wins_for_guild(guild_id: int, test: bool = False):
    table = _wins_table(test)

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                f"DELETE FROM {table} WHERE guild_id=?",
                (guild_id,)
            )
            con.commit()

    await asyncio.to_thread(_sync)


async def get_games_played(guild_id: int, test: bool = False) -> int:
    table = _wins_table(test)

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute(
                f"SELECT COALESCE(SUM(wins), 0) FROM {table} "
                "WHERE guild_id=?",
                (guild_id,)
            ).fetchone()
            return int(row[0]) if row else 0

    return await asyncio.to_thread(_sync)


# ============================================================
# MUGWAR SEASON LOCK
# ============================================================

async def init_mugwar_lock():
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                "CREATE TABLE IF NOT EXISTS mugwar_settings "
                "(guild_id INTEGER PRIMARY KEY, "
                "is_open INTEGER NOT NULL DEFAULT 1)"
            )
            con.commit()

    await asyncio.to_thread(_sync)


async def is_mugwar_open(guild_id):
    if guild_id is None:
        return False

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute(
                "SELECT is_open FROM mugwar_settings WHERE guild_id = ?",
                (guild_id,)
            ).fetchone()
            return True if row is None else bool(row[0])

    return await asyncio.to_thread(_sync)


async def set_mugwar_open(guild_id, is_open):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                "INSERT INTO mugwar_settings (guild_id, is_open) "
                "VALUES (?, ?) "
                "ON CONFLICT(guild_id) "
                "DO UPDATE SET is_open=excluded.is_open",
                (guild_id, int(is_open))
            )
            con.commit()

    await asyncio.to_thread(_sync)


# ============================================================
# PLAYER LOOKUP
# ============================================================

async def get_display_name(guild, user_id):
    # No long-lived cache: get_member is an in-memory lookup, and caching
    # meant nickname changes never showed up until a restart.
    member = guild.get_member(user_id)

    if not member:
        member = bot.get_user(user_id)

    if member:
        return getattr(member, "display_name", member.name)

    return f"Player_{str(user_id)[-4:]}"


async def player_pronoun_context(guild, user_ids):
    details = []

    for user_id in dict.fromkeys(user_ids):
        name = await get_display_name(guild, user_id)
        pronouns = await get_player_pronouns(user_id) or "they/them"
        details.append(f"{name}: {pronouns}")

    return (
        "PLAYER PRONOUNS: " + "; ".join(details) +
        ". Respect these pronouns. Never guess from usernames."
    )


# ============================================================
# GAME STATE
# ============================================================

@dataclass
class GuildConfig:
    topic: str = ""
    total_games: int = DEFAULT_TOTAL_GAMES


guild_configs: Dict[int, GuildConfig] = {}


async def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id in guild_configs:
        return guild_configs[guild_id]

    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            return con.execute(
                "SELECT topic, total_games FROM guild_settings "
                "WHERE guild_id=?",
                (guild_id,)
            ).fetchone()

    row = await asyncio.to_thread(_sync)

    cfg = (
        GuildConfig(topic=row[0], total_games=row[1])
        if row else GuildConfig()
    )

    guild_configs[guild_id] = cfg
    return cfg


async def save_guild_config(guild_id: int, cfg: GuildConfig):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                "INSERT INTO guild_settings (guild_id, topic, total_games) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(guild_id) DO UPDATE SET "
                "topic=excluded.topic, total_games=excluded.total_games",
                (guild_id, cfg.topic, cfg.total_games)
            )
            con.commit()

    await asyncio.to_thread(_sync)


TEST_TOPIC_RE = re.compile(r"\btest(s|ing)?\b", re.IGNORECASE)


ADULT_TOPIC_RE = re.compile(
    r"\b(steamy|spicy|sexy|flirty|flirt|naughty|nsfw|adults?|"
    r"kinky|seductive|sultry|thirsty|thirst|raunchy|risqu[eé]|dirty)\b"
    r"|\b18\+",
    re.IGNORECASE
)

ADULT_WARNING = (
    "🔞 **Adults only (18+).** This theme gets cheeky and suggestive."
)


def is_adult_topic(topic: str) -> bool:
    return bool(ADULT_TOPIC_RE.search(topic or ""))


def is_test_topic(topic: str) -> bool:
    # Whole word only, so "Greatest looks" or "Contest" are real games.
    return bool(TEST_TOPIC_RE.search(topic or ""))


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

    is_test: bool = False

    # Per-game trackers, so nothing leaks between games or channels.
    chat_counts: Dict[int, int] = field(default_factory=dict)
    revive_beggars: Set[int] = field(default_factory=set)

    started: bool = False
    in_loop: bool = False


active_games: Dict[int, GameState] = {}

chat_buffers: Dict[int, List[str]] = {}
MAX_CHAT_LINES = 20

REVIVE_RE = re.compile(
    r"\b(revive me|rev me|bring me back)\b|^\s*revive\b",
    re.IGNORECASE
)

# Chatting lowers your death weight, but only up to this many messages.
MAX_LOUDNESS_COUNT = 3


def is_current_game(gs) -> bool:
    return active_games.get(gs.channel_id) is gs


# ============================================================
# MESSAGE LISTENER
# ============================================================

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    gs = active_games.get(message.channel.id)

    # Only count chat from players, in the game's own channel, during
    # that game.
    if gs and message.author.id in gs.players:
        gs.chat_counts[message.author.id] = (
            gs.chat_counts.get(message.author.id, 0) + 1
        )

        if (
            message.author.id in gs.dead_ids and
            REVIVE_RE.search(message.content)
        ):
            gs.revive_beggars.add(message.author.id)

    if message.content.startswith(("!", "/")):
        await bot.process_commands(message)
        return

    chat_buffers.setdefault(message.channel.id, [])

    chat_buffers[message.channel.id].append(
        f"{message.author.display_name}: {message.content}"
    )

    if len(chat_buffers[message.channel.id]) > MAX_CHAT_LINES:
        chat_buffers[message.channel.id].pop(0)


# ============================================================
# AI BANTER
# ============================================================

QUIET_LOBBY_RE = re.compile(
    r"\blobby('s| is) (so )?(quiet|silent|dead|empty)\b",
    re.IGNORECASE
)


def scrub_output(text: str, victor_name=None, other_names=()):
    if not text:
        return ""

    text = re.sub(r"\s*[—–]\s*", ", ", text)

    player_names = [
        name.lower()
        for name in [victor_name, *other_names]
        if name
    ]

    # Filler openers. \b stops this eating the start of a name or word,
    # e.g. "Sophie" -> "phie" or "Andrew" -> "rew".
    text = re.sub(
        r"^(oh|well|ah|so|and|blimey|right|listen)\b,?\s*",
        "",
        text,
        flags=re.IGNORECASE
    )

    # Openers that address someone ("Recruits, ..."), only with a comma,
    # and never when it is actually a player's name.
    opener = re.match(
        r"^(eli|yaeli|recruits|recruit|none),\s*",
        text,
        flags=re.IGNORECASE
    )

    if opener and opener.group(1).lower() not in player_names:
        text = text[opener.end():]

    substitute = (
        victor_name
        if victor_name and victor_name.lower() not in [
            "none", "recruits"
        ]
        else "this lot"
    )

    text = re.sub(
        r"\b(recruits|recruit)\b",
        lambda match: substitute,
        text,
        flags=re.IGNORECASE
    )

    # Drop whole sentences that moan about a quiet lobby. This used to
    # delete from "lobby" to the next comma or full stop, which left
    # broken lines like "Kai mugged Dan, the". Never drop every sentence.
    sentences = re.split(r"(?<=[.!?])\s+", text)

    kept = [
        sentence
        for sentence in sentences
        if not QUIET_LOBBY_RE.search(sentence)
    ]

    if kept and len(kept) < len(sentences):
        text = " ".join(kept)

    involved = any(
        re.search(rf"\b{name}\b", player)
        for player in player_names
        for name in ["yaeli", "eli"]
    )

    if not involved:
        text = re.sub(
            r"\b(yaeli|eli)\b",
            "everyone",
            text,
            flags=re.IGNORECASE
        )

    text = re.sub(
        r"^(it )?(looks|seems) like ",
        "",
        text,
        flags=re.IGNORECASE
    )

    return text[0].upper() + text[1:] if text else "The chaos continues."


FOOTER_FALLBACKS = {
    "drama ensues.", "absolute carnage.", "the drama continues."
}


SHORT_FOOTERS = [
    "Grim scenes.", "Utter shambles.", "Bloodbath.", "Brutal.",
    "Tragic stuff.", "Grim viewing.", "Dire scenes.", "Shambolic.",
    "Proper mess.", "Savage.", "Embarrassing.", "No survivors.",
]


def short_footer(text: str) -> str:
    # The round footer must be one or two words and read as a complete
    # phrase. Chopping a longer reply leaves fragments like "Kai is.",
    # so anything longer than two words is swapped for a ready-made one.
    text = (text or "").strip()
    words = text.split()

    if (
        not words or
        len(words) > 2 or
        text.lower() in FOOTER_FALLBACKS
    ):
        return random.choice(SHORT_FOOTERS)

    footer = " ".join(words).rstrip(",;:")

    if footer[-1] not in ".!?":
        footer += "."

    return footer


def build_banter_context(channel_id, topic=""):
    lines = chat_buffers.get(channel_id, [])

    parts = [
        f"THEME: {topic}. Write in this theme's vibe, imagery and "
        "vocabulary."
    ] if topic else []

    if lines:
        parts.append(
            "Chat History: " + " | ".join(lines[-8:])
        )
    else:
        # Don't prompt "the lobby is silent": the model would repeat it,
        # and those lines are exactly what scrub_output filters out.
        parts.append(
            "Nobody has said anything in chat yet. Roast the game "
            "action itself, not the chat."
        )

    return " ".join(parts)


async def ai_banter(
    event_type: str,
    victor_name: Optional[str] = None,
    loser_name: Optional[str] = None,
    extra_context: str = "",
    used_lines: List[str] = None,
    theme: str = ""
) -> str:

    if not OPENAI_API_KEY:
        return "Drama ensues."

    descriptions = {
        "solo_kill": f"{victor_name} eliminated {loser_name}",
        "two_kill": f"{victor_name} wiped out both {loser_name}",
        "self_kill": f"{victor_name} managed to kill themselves",
        "winner": f"{victor_name} won the whole game",
        "join_30": (
            "Roast the people in the channel who still haven't "
            "joined the lobby"
        ),
        "join_15": f"Time is running out for {victor_name} and the others",
        "revival": f"{victor_name} has been revived and is back in the game"
    }

    friendly_event = descriptions.get(event_type, event_type)

    persona = (
        "You are Mug-Off, a savage British roast comedian "
        "hosting a chaotic elimination game. "
        "Your humour is brutally sarcastic, wickedly funny, "
        "cheeky and unpredictable. "
        "Deliver clever insults, ridiculous comparisons, "
        "savage comebacks and unexpected punchlines. "
        "Mock players for embarrassing defeats, terrible "
        "decisions, lucky escapes and undeserved victories. "
        "Sound like a ruthless British pub comedian taking "
        "the piss out of everyone. "
        "Avoid generic commentary. Every roast must feel "
        "fresh, original and genuinely hilarious. "
        "Keep insults playful rather than genuinely hateful."
    )

    rules = (
        "Always include relevant player names. "
        "Respect the pronouns supplied in PLAYER PRONOUNS. "
        "Never guess pronouns from usernames. "
        "Prefer player names over repetitive pronouns. "
        "ONE brutally funny sentence, maximum 25 words. "
        "Use sharp British wit, absurd comparisons and "
        "devastating punchlines. "
        "Occasionally use natural British insults like "
        "muppet, numpty, bellend and absolute weapon. "
        "Never repeat previous jokes or use generic filler. "
        "Never say the drama continues, absolute carnage "
        "or chaos ensues. "
        "Never comment on the lobby or chat being quiet. "
        "If a THEME is given, the whole line must match its mood and "
        "imagery, not a generic roast. If the theme is flirty, steamy or "
        "spicy, keep it cheeky innuendo, never explicit. "
        "Never use em dashes or en dashes. "
        "Use commas or full stops instead. "
        "No technical terms or AI references. "
        "Roast gameplay and behaviour, never protected characteristics."
    )

    if event_type == "status_footer":
        system_prompt = (
            "Write a darkly funny British vibe check of ONE or TWO "
            "words only, nothing more, "
            "about what just happened in this round, in the vibe of "
            "the THEME if one is given (cheeky, never explicit). "
            "Never comment on the lobby or chat being quiet. "
            "No dashes."
        )
        user_prompt = f"This round: {extra_context}"

    elif event_type == "season_end":
        system_prompt = (
            f"{persona} "
            "Write exactly TWO short, savage British sentences. "
            "Maximum 25 words TOTAL. "
            "Roast the winners and losers with clever, hilarious punchlines. "
            "Mention player names naturally. "
            "No long explanations, storytelling or generic filler. "
            "Respect supplied pronouns. No em dashes. "
            "If a THEME is given, match its vibe (cheeky, never explicit)."
        )
        user_prompt = f"LEADERBOARD: {extra_context}"

    else:
        history = ""

        if used_lines:
            history = (
                "Previous jokes to avoid repeating: " +
                " | ".join(used_lines[-8:])
            )

        system_prompt = f"{persona} {rules} {history}"
        user_prompt = (
            f"Action: {friendly_event}. "
            f"Context: {extra_context}"
        )

    # Put the theme in the system prompt, where the model weighs it most,
    # rather than only in the user context where it can drift off it.
    if theme:
        system_prompt += (
            f" THEME FOR THIS GAME: {theme}. Every line must clearly "
            "use this theme's mood, imagery and vocabulary."
        )

        if is_adult_topic(theme):
            system_prompt += (
                " This is an adults-only, flirty theme: use cheeky "
                "innuendo, teasing and double entendres. Keep it "
                "suggestive, never sexually explicit or graphic."
            )

    def clean(raw):
        if event_type == "season_end":
            return re.sub(r"\s*[—–]\s*", ", ", raw)

        return scrub_output(
            raw,
            victor_name,
            other_names=(loser_name or "").split(" and ")
        )

    # Two tries: if the model refuses (or the call fails), retry once
    # with a nudge to stay playful, then fall back to a stock line
    # rather than posting a refusal in the game.
    for attempt in range(2):
        prompt = system_prompt

        if attempt:
            prompt += (
                " Your last reply was refused or failed. Write a "
                "playful, cheeky line that keeps the theme but stays "
                "clean enough for any chat app."
            )

        raw = await _openai_chat(prompt, user_prompt)

        if raw and not looks_like_refusal(raw):
            return clean(raw)

    if event_type == "status_footer":
        return "Absolute carnage."

    return "The drama continues."


REFUSAL_RE = re.compile(
    r"\b(i'?m sorry|i am sorry|i can'?t|i cannot|i won'?t|"
    r"i'?m not able|i am not able|i'?m unable|as an ai|"
    r"can'?t (help|assist|create|write)|not appropriate)\b",
    re.IGNORECASE
)


def looks_like_refusal(text: str) -> bool:
    return bool(REFUSAL_RE.search(text[:120]))


async def _openai_chat(system_prompt: str, user_prompt: str):
    try:
        timeout = aiohttp.ClientTimeout(total=20)

        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://api.openai.com/v1/chat/completions",
                json={
                    "model": "gpt-4o-mini",
                    "messages": [
                        {
                            "role": "system",
                            "content": system_prompt
                        },
                        {
                            "role": "user",
                            "content": user_prompt
                        }
                    ],
                    "temperature": 1.2
                },
                headers={
                    "Authorization": f"Bearer {OPENAI_API_KEY}"
                }
            ) as response:

                if response.status != 200:
                    error_text = await response.text()
                    print(
                        f"OPENAI HTTP ERROR {response.status}: "
                        f"{error_text[:500]}",
                        flush=True
                    )
                    return None

                data = await response.json()

                message = data["choices"][0]["message"]

                # The API can return a refusal field instead of text.
                if message.get("refusal"):
                    return None

                return (message.get("content") or "").strip()

    except Exception as error:
        print(
            f"OPENAI ERROR: {type(error).__name__}: {error}",
            flush=True
        )
        return None


# ============================================================
# FIRST-TIME PLAYER REGISTRATION
# ============================================================

class MugOffJoinView(discord.ui.View):

    def __init__(self, gs):
        super().__init__(timeout=70)

        self.gs = gs
        self.join_lock = asyncio.Lock()
        self.lobby_message = None

    async def register_join(self, interaction):
        await interaction.response.defer(ephemeral=True)

        async with self.join_lock:

            if (
                self.gs.started or
                active_games.get(self.gs.channel_id) is not self.gs
            ):
                return await interaction.followup.send(
                    "Lobby closed.",
                    ephemeral=True
                )

            if interaction.user.id in self.gs.players:
                return await interaction.followup.send(
                    "Already in.",
                    ephemeral=True
                )

            if self.lobby_message is None:
                return await interaction.followup.send(
                    "Lobby isn't ready. Try again.",
                    ephemeral=True
                )

            self.gs.players.append(interaction.user.id)
            self.gs.last_activity = time.time()

            mentions = [
                f"<@{user_id}>"
                for user_id in self.gs.players
            ]

            embed = self.lobby_message.embeds[0].copy()

            embed.set_field_at(
                0,
                name="Players joined",
                value=", ".join(mentions)[:1024],
                inline=False
            )

            try:
                await self.lobby_message.edit(embed=embed)

            except discord.HTTPException:
                self.gs.players.remove(interaction.user.id)

                return await interaction.followup.send(
                    "Couldn't update the lobby. Try again.",
                    ephemeral=True
                )

            await interaction.followup.send(
                "You're in! Good luck, you muppet.",
                ephemeral=True
            )

    @discord.ui.button(
        label="⚔️ Join",
        style=discord.ButtonStyle.primary
    )
    async def join(self, interaction, button):

        if (
            self.gs.started or
            active_games.get(self.gs.channel_id) is not self.gs
        ):
            return await interaction.response.send_message(
                "Lobby closed.",
                ephemeral=True
            )

        if interaction.user.id in self.gs.players:
            return await interaction.response.send_message(
                "Already in.",
                ephemeral=True
            )

        pronouns = await get_player_pronouns(
            interaction.user.id
        )

        if pronouns is None:
            return await interaction.response.send_message(
                "Welcome to Mug-Off! "
                "Choose your pronouns once to join. "
                "We'll remember them for future games.",
                view=MugOffProfileView(
                    self,
                    interaction.user.id
                ),
                ephemeral=True
            )

        await self.register_join(interaction)


class MugOffProfileView(discord.ui.View):

    def __init__(self, lobby_view, user_id):
        super().__init__(timeout=65)

        self.lobby_view = lobby_view
        self.user_id = user_id

    @discord.ui.select(
        placeholder="Choose your pronouns to join",
        options=[
            discord.SelectOption(
                label="He / Him",
                value="he/him"
            ),
            discord.SelectOption(
                label="She / Her",
                value="she/her"
            ),
            discord.SelectOption(
                label="They / Them",
                value="they/them"
            )
        ]
    )
    async def choose(self, interaction, select):

        if interaction.user.id != self.user_id:
            return await interaction.response.send_message(
                "This profile selection isn't yours.",
                ephemeral=True
            )

        gs = self.lobby_view.gs

        if (
            gs.started or
            active_games.get(gs.channel_id) is not gs
        ):
            return await interaction.response.send_message(
                "Lobby closed. Try the next game.",
                ephemeral=True
            )

        await save_player_profile(
            interaction.user.id,
            select.values[0]
        )

        await self.lobby_view.register_join(interaction)

        self.stop()


@bot.tree.command(
    name="mugoff_profile",
    description="Change your Mug-Off pronouns."
)
@app_commands.describe(
    pronouns="How Mug-Off should refer to you"
)
@app_commands.choices(
    pronouns=[
        app_commands.Choice(
            name="He / Him",
            value="he/him"
        ),
        app_commands.Choice(
            name="She / Her",
            value="she/her"
        ),
        app_commands.Choice(
            name="They / Them",
            value="they/them"
        )
    ]
)
async def mugoff_profile(
    interaction: discord.Interaction,
    pronouns: app_commands.Choice[str]
):
    await save_player_profile(
        interaction.user.id,
        pronouns.value
    )

    await interaction.response.send_message(
        f"Profile updated: {pronouns.value}",
        ephemeral=True
    )


# ============================================================
# MUGWAR ON
# ============================================================

@bot.tree.command(
    name="mugwar_on",
    description="Unlock Mug-Off for a new season."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
@app_commands.checks.has_permissions(administrator=True)
async def mugwar_on(interaction: discord.Interaction):
    if interaction.guild_id is None:
        await interaction.response.send_message(
            "This command can only be used in a server.",
            ephemeral=True
        )
        return

    if await is_mugwar_open(interaction.guild_id):
        await interaction.response.send_message(
            "⚔️ Mug-Off is already open!",
            ephemeral=True
        )
        return

    await set_mugwar_open(interaction.guild_id, True)

    await interaction.response.send_message(
        "⚔️ MUG-OFF IS BACK!\n"
        "The season is officially open. Let the roasting begin!"
    )


# ============================================================
# CONFIGURATION VIEWS
# ============================================================

class MugoffConfigView(discord.ui.View):

    def __init__(self, guild_id, cfg):
        super().__init__(timeout=60)

        self.guild_id = guild_id
        self.cfg = cfg

        self.select = discord.ui.Select(
            options=[
                discord.SelectOption(
                    label=f"{i} Games",
                    value=str(i)
                )
                for i in [5, 10, 20, 50]
            ]
        )

        self.select.callback = self.update_target
        self.add_item(self.select)

    async def update_target(self, interaction):
        self.cfg.total_games = int(self.select.values[0])
        await save_guild_config(self.guild_id, self.cfg)

        await interaction.response.send_message(
            f"✅ Target: {self.cfg.total_games}.",
            ephemeral=True
        )


class MugoffTopicModal(discord.ui.Modal, title="Set Theme"):

    theme_input = discord.ui.TextInput(
        label="Theme",
        style=discord.TextStyle.paragraph,
        placeholder="Enter theme...",
        required=True
    )

    async def on_submit(self, interaction):
        guild_id = interaction.guild_id or 0

        cfg = await get_guild_config(guild_id)
        cfg.topic = self.theme_input.value.strip()
        await save_guild_config(guild_id, cfg)

        mode = (
            "\n🛠️ This counts as a **TEST** theme: wins go to a "
            "separate test leaderboard and are never paid out."
            if is_test_topic(cfg.topic)
            else ""
        )

        if is_adult_topic(cfg.topic):
            mode += (
                "\n🔞 Steamy theme: each lobby will show an 18+ "
                "warning to players."
            )

        await interaction.response.send_message(
            f"✅ Theme: **{cfg.topic}**{mode}",
            ephemeral=True
        )


# ============================================================
# ADMIN COMMANDS
# ============================================================


@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync(ctx):
    try:
        bot.tree.clear_commands(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)

        await ctx.send(
            "✅ Duplicate server commands removed. "
            "Global commands remain available."
        )

    except Exception as error:
        await ctx.send(f"❌ Sync error: {error}")



@bot.tree.command(
    name="mugoff_config",
    description="(Admin) Set Season Target."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def mugoff_config(interaction: discord.Interaction):
    cfg = await get_guild_config(interaction.guild.id)

    view = MugoffConfigView(interaction.guild.id, cfg)

    embed = discord.Embed(
        title="⚙️ MugWar Config",
        description=f"Season Target: **{cfg.total_games} Games**",
        colour=discord.Colour.blue()
    )

    await interaction.response.send_message(
        embed=embed,
        view=view,
        ephemeral=True
    )


@bot.tree.command(
    name="mugoff_topic",
    description="(Admin) Set theme."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def mugoff_topic(interaction: discord.Interaction):
    await interaction.response.send_modal(
        MugoffTopicModal()
    )


@bot.tree.command(
    name="mugoff_reset",
    description="(Admin) Force-clear state."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def mugoff_reset(interaction: discord.Interaction):
    # Removing the game is enough: the lobby countdown and the game loop
    # both check is_current_game() and stop without recording a win.
    gs = active_games.pop(interaction.channel.id, None)

    if gs:
        gs.started = True

    await interaction.response.send_message(
        "✅ State cleared." if gs else "✅ No game running here.",
        ephemeral=True
    )


# ============================================================
# MUGWAR OFF
# ============================================================

@bot.tree.command(
    name="mugwar_off",
    description="(Admin) End season."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def mugwar_off(interaction: discord.Interaction):
    await interaction.response.defer()

    cfg = await get_guild_config(interaction.guild.id)

    # Test and real seasons have separate leaderboards. Which one is
    # ended depends on whether the current theme is a test theme.
    is_test = is_test_topic(cfg.topic)

    rows = await get_wins_for_guild(
        interaction.guild.id,
        test=is_test
    )

    if not rows:
        await set_mugwar_open(interaction.guild.id, False)
        return await interaction.followup.send(
            ("No recorded test wins. " if is_test else "No recorded wins. ")
            + "🔒 Mug-Off is now closed. "
            "An administrator can reopen it with `/mugwar_on`."
        )

    leaderboard = []
    mentions = []

    for row in rows:
        name = await get_display_name(
            interaction.guild,
            row["user_id"]
        )

        leaderboard.append(
            f"{name}: {row['wins']} wins"
        )

        if is_test:
            mentions.append(
                f"<@{row['user_id']}>: {row['wins']} wins"
            )
        else:
            mentions.append(
                f"<@{row['user_id']}>: "
                f"{row['wins']} wins "
                f"({row['wins']} 🎁)"
            )

    pronouns = await player_pronoun_context(
        interaction.guild,
        [row["user_id"] for row in rows]
    )

    season_theme = (
        cfg.topic or
        (getattr(interaction.channel, "topic", None) or "").strip()
    )

    summary = await ai_banter(
        "season_end",
        extra_context=(
            " | ".join(leaderboard) + " " + pronouns +
            (f" THEME: {season_theme}." if season_theme else "")
        ),
        theme=season_theme
    )

    if is_test:
        footer = (
            "*This was a TEST SESSION. No real rewards!*"
        )
        title = "🛠️ MugWar Season Finale (TEST)"
    else:
        footer = (
            "*Yaeli will send you your winnings shortly!*"
        )
        title = "🏆 MugWar Season Finale"

    description = (
        f"{summary}\n\n" +
        "\n".join(mentions) +
        f"\n\n{footer}"
    )

    await interaction.followup.send(
        embed=discord.Embed(
            title=title,
            description=description[:4096],
            colour=discord.Colour.gold()
        )
    )

    await clear_wins_for_guild(
        interaction.guild.id,
        test=is_test
    )

    await set_mugwar_open(interaction.guild.id, False)


# ============================================================
# START GAME
# ============================================================

@bot.tree.command(
    name="mugoff",
    description="(Admin) Start game."
)
@app_commands.guild_only()
@app_commands.default_permissions(administrator=True)
async def mugoff_cmd(interaction: discord.Interaction):

    if not await is_mugwar_open(interaction.guild_id):
        await interaction.response.send_message(
            "🔒 Mug-Off is closed!\n"
            "No more games until an admin uses `/mugwar_on`.",
            ephemeral=True
        )
        return

    channel_id = interaction.channel.id

    if channel_id in active_games:
        existing = active_games[channel_id]

        if time.time() - existing.last_activity > 180:
            active_games.pop(channel_id, None)
        else:
            return await interaction.response.send_message(
                "Lobby active.",
                ephemeral=True
            )

    cfg = await get_guild_config(interaction.guild.id)
    is_test = is_test_topic(cfg.topic)

    played = await get_games_played(
        interaction.guild.id,
        test=is_test
    )

    if played >= cfg.total_games:
        return await interaction.response.send_message(
            f"🏁 The season target of {cfg.total_games} games has "
            "been reached. Use `/mugwar_off` to crown the season, "
            "or raise the target with `/mugoff_config`.",
            ephemeral=True
        )

    await interaction.response.defer()

    gs = GameState(
        guild_id=interaction.guild.id,
        channel_id=channel_id,
        # The /mugoff_topic theme wins; otherwise use the Discord
        # channel's own topic, so the roasts follow the channel's vibe.
        topic=(
            cfg.topic or
            (getattr(interaction.channel, "topic", None) or "").strip()
        ),
        target=cfg.total_games,
        game_num=played + 1,
        is_test=is_test
    )

    active_games[channel_id] = gs

    view = MugOffJoinView(gs)

    embed = discord.Embed(
        title=f"⚔️ MugWar — Game {gs.game_num}",
        description=(
            "Tap ⚔️ **Join Mug-Off** to enter.\n"
            "Lobby closes in 60s." +
            (f"\n\n{ADULT_WARNING}" if is_adult_topic(gs.topic) else "")
        ),
        colour=discord.Colour.red()
    )

    embed.add_field(
        name="Players joined",
        value="None yet."
    )

    msg = await interaction.followup.send(
        embed=embed,
        view=view,
        wait=True
    )

    view.lobby_message = msg

    asyncio.create_task(
        join_countdown_task(
            interaction,
            msg,
            gs,
            view
        )
    )


# ============================================================
# LOBBY COUNTDOWN
# ============================================================

async def fire_countdown_banter(
    channel,
    event,
    gs,
    title,
    jump_url
):
    try:
        target_name = "this lot"
        context = build_banter_context(
            gs.channel_id,
            gs.topic
        )

        # join_30 roasts the people who haven't joined, so it must not
        # single out someone who already has.
        if gs.players and event != "join_30":
            player_id = random.choice(gs.players)

            target_name = await get_display_name(
                channel.guild,
                player_id
            )

            context += " " + await player_pronoun_context(
                channel.guild,
                [player_id]
            )

        line = await ai_banter(
            event,
            victor_name=target_name,
            extra_context=context,
            used_lines=gs.used_banter,
            theme=gs.topic
        )

        description = (
            f"{line}\n\n"
            f"Tap [**Join Mug-Off**]({jump_url}) to enter!"
        )

        await channel.send(
            embed=discord.Embed(
                title=title,
                description=description,
                colour=discord.Colour.red()
            )
        )

    except Exception:
        traceback.print_exc()


async def join_countdown_task(
    interaction,
    msg,
    gs,
    view
):
    channel = interaction.channel
    start_time = time.time()

    try:
        while time.time() - start_time < 30:
            await asyncio.sleep(0.5)

            if active_games.get(gs.channel_id) is not gs:
                return

        asyncio.create_task(
            fire_countdown_banter(
                channel,
                "join_30",
                gs,
                "⏳ 30s left!",
                msg.jump_url
            )
        )

        while time.time() - start_time < 45:
            await asyncio.sleep(0.5)

            if active_games.get(gs.channel_id) is not gs:
                return

        asyncio.create_task(
            fire_countdown_banter(
                channel,
                "join_15",
                gs,
                "⏳ 15s left!",
                msg.jump_url
            )
        )

        while time.time() - start_time < 60:
            await asyncio.sleep(0.5)

            if active_games.get(gs.channel_id) is not gs:
                return

        async with view.join_lock:
            gs.started = True
            gs.last_activity = time.time()

            for item in view.children:
                if isinstance(item, discord.ui.Button):
                    item.disabled = True

            try:
                await msg.edit(view=view)
            except discord.HTTPException:
                pass

        if len(gs.players) < 2:
            await channel.send(
                "❌ Cancelled: Need at least 2 players."
            )

            active_games.pop(gs.channel_id, None)
            return

        prize_desc = (
            "**Reward:** TEST SESSION."
            if gs.is_test
            else "**Reward:** 1 WIN = 1 WL 🎁"
        )

        await channel.send(
            embed=discord.Embed(
                title="💰 Prize Pool",
                description=(
                    f"{prize_desc}\n"
                    f"**Chapter:** {interaction.guild.name}"
                ),
                colour=discord.Colour.gold()
            )
        )

        await channel.send(
            embed=discord.Embed(
                title=(
                    f"🔒 Lobby Locked — "
                    f"{len(gs.players)} Players"
                ),
                description=(
                    "Lobby's shut. Your dignity is officially "
                    "up for elimination."
                ),
                colour=discord.Colour.red()
            )
        )

        gs.in_loop = True

        await run_game_loop(
            channel,
            interaction.guild,
            gs
        )

    except Exception:
        traceback.print_exc()

        if active_games.get(gs.channel_id) is gs:
            active_games.pop(gs.channel_id, None)


# ============================================================
# GAME LOOP
# ============================================================

async def run_game_loop(channel, guild, gs):

    def strike_names(text, names):
        for name in names:
            if not name:
                continue

            # Whole-name matches only, so a player called "Al" doesn't
            # strike through the middle of "totally".
            name_re = re.compile(
                rf"(?<!\w){re.escape(name)}(?!\w)",
                re.IGNORECASE
            )

            if name_re.search(text):
                text = name_re.sub(
                    lambda match: f"~~{name}~~",
                    text
                )
            else:
                pattern = (
                    r"\b(everyone|them|all|recruits|"
                    r"recruit|none)\b"
                )

                if re.search(pattern, text, re.IGNORECASE):
                    text = re.sub(
                        pattern,
                        f"~~{name}~~",
                        text,
                        count=1,
                        flags=re.IGNORECASE
                    )
                else:
                    text += f" ~~{name}~~"

        return text

    gs.alive_ids = list(gs.players)
    random.shuffle(gs.alive_ids)

    try:
        while len(gs.alive_ids) > 1:

            # /mugoff_reset (or a stale-lobby takeover) removes the game;
            # stop instead of carrying on alongside a new one.
            if not is_current_game(gs):
                return

            gs.last_activity = time.time()
            gs.round_number += 1

            revived_this_round = set()

            # REVIVAL SYSTEM
            if gs.dead_ids and random.random() < 0.15:

                if len(gs.players) >= 10:
                    candidates = list(gs.dead_ids)
                else:
                    candidates = [
                        user_id
                        for user_id in gs.dead_ids
                        if user_id not in gs.revived_once
                    ]

                if candidates:
                    beggars = gs.revive_beggars

                    weights = [
                        max(
                            1.0,
                            (
                                gs.round_number -
                                gs.death_round.get(user_id, 0)
                            ) +
                            (5.0 if user_id in beggars else 0)
                        )
                        for user_id in candidates
                    ]

                    revived_id = random.choices(
                        candidates,
                        weights=weights,
                        k=1
                    )[0]

                    gs.dead_ids.remove(revived_id)
                    gs.alive_ids.append(revived_id)
                    gs.revived_once.add(revived_id)
                    gs.revive_beggars.discard(revived_id)
                    revived_this_round.add(revived_id)

                    revived_name = await get_display_name(
                        guild,
                        revived_id
                    )

                    context = build_banter_context(
                        gs.channel_id,
                        gs.topic
                    )

                    context += " " + await player_pronoun_context(
                        guild,
                        [revived_id]
                    )

                    revival_line = await ai_banter(
                        "revival",
                        victor_name=revived_name,
                        extra_context=context,
                        used_lines=gs.used_banter,
                        theme=gs.topic
                    )

                    await channel.send(
                        embed=discord.Embed(
                            title="🩺 Revival!",
                            description=revival_line,
                            colour=discord.Colour.green()
                        )
                    )

            # ROUND HEADER
            round_title = (
                f"Game {gs.game_num} — "
                f"Round {gs.round_number}"
            )

            round_header = await channel.send(
                embed=discord.Embed(
                    title=round_title,
                    description="*Generating mayhem...*",
                    colour=discord.Colour.red()
                )
            )

            if len(gs.alive_ids) > 12:
                max_events = 3
            elif len(gs.alive_ids) > 7:
                max_events = 2
            else:
                max_events = 1

            rows = await get_wins_for_guild(
                gs.guild_id,
                test=gs.is_test
            )

            wins_data = {
                row["user_id"]: row["wins"]
                for row in rows
            }

            loud_data = {
                user_id: min(count, MAX_LOUDNESS_COUNT)
                for user_id, count in gs.chat_counts.items()
            }

            round_used = set()
            round_lines = []

            for _ in range(max_events):

                pool = [
                    user_id
                    for user_id in gs.alive_ids
                    if user_id not in round_used
                ]

                if len(pool) < 2 or len(gs.alive_ids) <= 1:
                    break

                victim_pool = [
                    user_id
                    for user_id in pool
                    if user_id not in revived_this_round
                ]

                if not victim_pool:
                    break

                # ACTIVE CHATTERS HAVE LOWER DEATH WEIGHT
                victim_weights = [
                    max(
                        1.0,
                        10.0 +
                        wins_data.get(user_id, 0) * 5.0 -
                        loud_data.get(user_id, 0) * 2.0
                    )
                    for user_id in victim_pool
                ]

                roll = random.random()

                # SELF ELIMINATION
                if roll < 0.15:
                    victim_id = random.choices(
                        victim_pool,
                        weights=victim_weights,
                        k=1
                    )[0]

                    victim_ids = [victim_id]
                    killer_id = victim_id
                    event = "self_kill"

                # DOUBLE ELIMINATION
                elif (
                    roll < 0.35 and
                    len(victim_pool) >= 2 and
                    len(pool) >= 3
                ):
                    first_victim = random.choices(
                        victim_pool,
                        weights=victim_weights,
                        k=1
                    )[0]

                    remaining_victims = [
                        user_id
                        for user_id in victim_pool
                        if user_id != first_victim
                    ]

                    remaining_weights = [
                        max(
                            1.0,
                            10.0 +
                            wins_data.get(user_id, 0) * 5.0 -
                            loud_data.get(user_id, 0) * 2.0
                        )
                        for user_id in remaining_victims
                    ]

                    second_victim = random.choices(
                        remaining_victims,
                        weights=remaining_weights,
                        k=1
                    )[0]

                    victim_ids = [
                        first_victim,
                        second_victim
                    ]

                    killer_pool = [
                        user_id
                        for user_id in pool
                        if user_id not in victim_ids
                    ]

                    if not killer_pool:
                        break

                    killer_id = random.choice(killer_pool)
                    event = "two_kill"

                # SINGLE ELIMINATION
                else:
                    victim_id = random.choices(
                        victim_pool,
                        weights=victim_weights,
                        k=1
                    )[0]

                    victim_ids = [victim_id]

                    killer_pool = [
                        user_id
                        for user_id in pool
                        if user_id not in victim_ids
                    ]

                    if not killer_pool:
                        break

                    killer_id = random.choice(killer_pool)
                    event = "solo_kill"

                killer_name = await get_display_name(
                    guild,
                    killer_id
                )

                victim_names = [
                    await get_display_name(guild, user_id)
                    for user_id in victim_ids
                ]

                for victim_id in victim_ids:
                    if victim_id in gs.alive_ids:
                        gs.alive_ids.remove(victim_id)
                        gs.dead_ids.append(victim_id)
                        gs.death_round[victim_id] = (
                            gs.round_number
                        )

                context = build_banter_context(
                    gs.channel_id,
                    gs.topic
                )

                context += " " + await player_pronoun_context(
                    guild,
                    [killer_id, *victim_ids]
                )

                line = await ai_banter(
                    event,
                    victor_name=killer_name,
                    loser_name=" and ".join(victim_names),
                    extra_context=context,
                    used_lines=gs.used_banter,
                    theme=gs.topic
                )

                if line:
                    gs.used_banter.append(line)

                    round_lines.append(
                        " | " + strike_names(
                            line,
                            victim_names
                        )
                    )

                round_used.update(
                    {killer_id, *victim_ids}
                )

            if round_lines:
                footer = await ai_banter(
                    "status_footer",
                    # Give it the round itself. With only the (often
                    # empty) chat as context, it nearly always wrote a
                    # "lobby is dead" footer.
                    extra_context=(
                        (f"THEME: {gs.topic}. " if gs.topic else "") +
                        " ".join(
                            line.lstrip(" |") for line in round_lines
                        )
                    ),
                    theme=gs.topic
                )

                embed = discord.Embed(
                    title=round_title,
                    description="\n".join(round_lines),
                    colour=discord.Colour.red()
                )

                embed.set_footer(
                    text=f"{len(gs.alive_ids)} alive — {short_footer(footer)}"
                )

                await round_header.edit(embed=embed)

            await asyncio.sleep(6)

        if not is_current_game(gs):
            return

        # WINNER
        if not gs.alive_ids:
            await channel.send(
                "Nobody survived. What a bunch of muppets."
            )
            return

        winner_id = gs.alive_ids[0]

        winner_name = await get_display_name(
            guild,
            winner_id
        )

        context = build_banter_context(
            gs.channel_id,
            gs.topic
        )

        context += " " + await player_pronoun_context(
            guild,
            [winner_id]
        )

        winner_line = await ai_banter(
            "winner",
            victor_name=winner_name,
            extra_context=context,
            used_lines=gs.used_banter,
            theme=gs.topic
        )

        await channel.send(
            embed=discord.Embed(
                title=f"Game {gs.game_num} Winner!",
                description=(
                    f"👑 **{winner_name}** won!\n"
                    f"{winner_line}"
                ),
                colour=discord.Colour.gold()
            )
        )

        await record_win(
            gs.guild_id,
            winner_id,
            test=gs.is_test
        )

        standings = await get_wins_for_guild(
            gs.guild_id,
            test=gs.is_test
        )

        if standings:
            leaderboard_rows = []

            for row in standings:
                name = await get_display_name(
                    guild,
                    row["user_id"]
                )

                leaderboard_rows.append(
                    f"**{name}**: {row['wins']} wins"
                )

            await channel.send(
                embed=discord.Embed(
                    title=(
                        "🛠️ MugWar Test Standings"
                        if gs.is_test
                        else "🏆 MugWar Standings"
                    ),
                    description="\n".join(leaderboard_rows)[:4096],
                    colour=discord.Colour.blue()
                )
            )

        games_played = sum(row["wins"] for row in standings)

        if games_played >= gs.target:
            await channel.send(
                f"🏁 That's game {games_played} of {gs.target}. "
                "The season target is reached! An admin can crown "
                "the season with `/mugwar_off`."
            )

    except Exception:
        traceback.print_exc()

    finally:
        if active_games.get(gs.channel_id) is gs:
            active_games.pop(gs.channel_id, None)



# ============================================================
# STARTUP
# ============================================================


_startup_done = False


@bot.event
async def on_ready():
    # on_ready fires again on every reconnect. Only set up and sync once,
    # otherwise repeated syncs can hit Discord's rate limits.
    global _startup_done

    if _startup_done:
        print(f"Mug-Off reconnected: {bot.user}", flush=True)
        return

    await init_db()
    await init_mugwar_lock()

    for guild in bot.guilds:
        bot.tree.clear_commands(guild=guild)
        await bot.tree.sync(guild=guild)

    await bot.tree.sync()

    _startup_done = True

    print(f"Mug-Off Online: {bot.user}", flush=True)



if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
