# mugoff.py — merged fixes for Mike (2025-08-10)
# Notes:
# - No structural rewrites; same feature set, clear grouping
# - Game numbering: only Tournament, Dark/AP, and Test modes; resets on OFF
# - "Slide here" removed from the join prompt only; kept on 30s/15s warnings
# - 30s/15s warnings emitted only by collector (no duplicates)
# - Crowns only for Tournament/Dark/Test; Normal shows Top Rinsers
# - Wins tracked per-mode separately (normal / tourney / ap / test)
# - Revival: first revival occurs after 5 total kills, delayed to skip the next clapback
# - AP Edition pulls banter_adult.json; Normal/Tourney use banter.json; Test depends on style

import discord
from discord import app_commands
from discord.ext import commands
import asyncio
import random
import json
import os
import re

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

def _path(rel: str | os.PathLike) -> Path:
    # Always read files next to mugoff.py unless an absolute path is given
    p = Path(rel)
    return p if p.is_absolute() else (BASE_DIR / p)

# ===== BANTER LIVE-RELOAD (drop under imports) =====
import time

# You can still set these in Railway env if your files live in subfolders
BANTER_PATH = os.getenv("BANTER_PATH", "banter.json")
BANTER_AP_PATH = os.getenv("BANTER_AP_PATH", "banter_adult.json")

# Per-path cache: { path: {"data": dict, "mtime": float} }
_BANTER_BANK = {}
_BANTER_LOAD_ERRORS = 0

def _load_banter_for_path(path: str) -> dict:
    """Load & cache a banter file by absolute/relative path, live-reloading on mtime change."""
    global _BANTER_BANK, _BANTER_LOAD_ERRORS
    try:
        ap = os.path.abspath(path)
        mtime = os.path.getmtime(ap)
        slot = _BANTER_BANK.get(ap)
        if (slot is None) or (slot.get("mtime") != mtime):
            with open(ap, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                data = {}
            _BANTER_BANK[ap] = {"data": data, "mtime": mtime}
            print(f"[BANTER] loaded {ap} mtime={mtime} keys={list(data.keys())[:8]}")
        return _BANTER_BANK[ap]["data"]
    except Exception as e:
        _BANTER_LOAD_ERRORS += 1
        print(f"[BANTER] load error ({_BANTER_LOAD_ERRORS}) for {path}: {e}")
        return {}

def get_banter_value(key: str, default=None):
    """Kept for compatibility if you ever call it; reads the default (normal) file."""
    data = _load_banter_for_path(BANTER_PATH)
    return data.get(key, default)

def _hash_file(p):
    import hashlib
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()

_real_normal = _path(BANTER_PATH)
_real_ap = _path(BANTER_AP_PATH)

print("BANTER PATH:", _real_normal)
try:
    print("BANTER SHA256:", _hash_file(_real_normal))
except Exception as _e:
    print("BANTER SHA256: <unavailable>", _e)

# ================================================


# ==============================
# Config / Files
# ==============================
TOKEN = os.getenv("DISCORD_TOKEN")
WIN_FILE = "wins.json"
CHAPTER_FILE = "chapters.json"
BANTER_FILE = "banter.json"
BANTER_ADULT_FILE = "banter_adult.json"

MIN_PLAYERS = 2
JOIN_DURATION = 60  # seconds
CLAPBACK_INTERVAL = 8  # seconds between clapbacks

# Lock the Chapter label (set to None to go back to dynamic chapters)
CHAPTER_LOCK = "IMVU Giveaways Edition"
# ==============================
# Bot / Intents
# ==============================
NEWS_CHANNEL_ID = int(os.getenv("NEWS_CHANNEL_ID", "0"))


intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

# ==============================
# Global State (names preserved)
# ==============================
sessions = {}           # per-guild game session
tournament_mode = {}    # {guild_id: {"active": bool, "game_numbers": int}}
dark_mode = {}          # {guild_id: bool}

# Test toggles & style
test = {}               # {guild_id: bool}
test_style = {}         # {guild_id: "normal"|"tournament"|"dark"}

# Per-mode game counters
test_games = {}         # {guild_id: int}
dark_games = {}         # {guild_id: int}

# ==============================
# Wins store (per mode, persisted)
# ==============================
if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r", encoding="utf-8") as f:
        user_credits = json.load(f)
    # migrate flat layout if needed
    if isinstance(user_credits, dict) and "tourney_wins" not in user_credits:
        user_credits = {
            "global": user_credits, "servers": {},
            "tourney_wins": {}, "ap_wins": {}, "normal_wins": {}, "test_wins": {}
        }
else:
    user_credits = {
        "global": {}, "servers": {},
        "tourney_wins": {}, "ap_wins": {}, "normal_wins": {}, "test_wins": {}
    }

def save_credits():
    with open(WIN_FILE, "w", encoding="utf-8") as f:
        json.dump(user_credits, f, ensure_ascii=False, indent=2)

# ---- helpers to get per-mode wins ----
def _wins_bucket(key: str, guild_id: str):
    return user_credits.setdefault(key, {}).setdefault(str(guild_id), {})

def get_tourney_wins(guild_id=None):
    if guild_id is None:
        return user_credits.setdefault("tourney_wins", {})
    return _wins_bucket("tourney_wins", guild_id)

def add_tourney_win(user_id: int, guild_id: str):
    wins = get_tourney_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_ap_wins(guild_id=None):
    if guild_id is None:
        return user_credits.setdefault("ap_wins", {})
    return _wins_bucket("ap_wins", guild_id)

def add_ap_win(user_id: int, guild_id: str):
    wins = get_ap_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_normal_wins(guild_id=None):
    if guild_id is None:
        return user_credits.setdefault("normal_wins", {})
    return _wins_bucket("normal_wins", guild_id)

def add_normal_win(user_id: int, guild_id: str):
    wins = get_normal_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_test_wins(guild_id=None):
    if guild_id is None:
        return user_credits.setdefault("test_wins", {})
    return _wins_bucket("test_wins", guild_id)

def add_test_win(user_id: int, guild_id: str):
    wins = get_test_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()
    
NEWS_JSON_PATH = os.getenv("NEWS_JSON_PATH", "mugoff_news.json")

def load_news_store():
    try:
        with open(NEWS_JSON_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"news_banter": []}

def save_news_store(store):
    with open(NEWS_JSON_PATH, "w", encoding="utf-8") as f:
        json.dump(store, f, ensure_ascii=False, indent=2)

import re

def tidy_news_line(text: str) -> str:
    # prefer short, punchy—trim whitespace, collapse spaces
    line = text.strip()
    # remove discord markdown pings/basic formatting artefacts
    line = re.sub(r"<@!?\d+>", "@user", line)         # anonymise mentions
    line = re.sub(r"<#\d+>", "#channel", line)        # channel mentions
    line = re.sub(r"\s+", " ", line)                  # collapse whitespace
    # limit length so it fits your embeds neatly
    return (line[:220] + "…") if len(line) > 221 else line


# ==============================
# Chapters
# ==============================
if os.path.exists(CHAPTER_FILE):
    with open(CHAPTER_FILE, "r", encoding="utf-8") as f:
        chapter_data = json.load(f)
else:
    chapter_data = {}
normal_chapters = chapter_data.get("normal_chapters", ["The VU Vanity"])  # used in normal/tourney/test-normal

def chapter_for_mode(guild_id: str):
    if test.get(guild_id, False):
        return "Test – No Crowns this time"
    if tournament_mode.get(guild_id, {}).get("active", False):
        return random.choice(chapter_data.get("tournament_chapters", ["MugWar Circuit"]))
    if dark_mode.get(guild_id, False):
        return random.choice(chapter_data.get("dark_chapters", ["After Hours Arena"]))
    return random.choice(normal_chapters)

def _unstick_session(gid: str):
    """If the per-guild session looks stuck, nudge it back to idle."""
    s = sessions.get(gid)
    if not s:
        return
    phase = s.get("phase")
    # If phase says busy but nothing is actually running (or no players),
    # treat it as stale and reset to idle.
    if phase in ("joining", "running"):
        if not s.get("running") or not s.get("players"):
            s["phase"] = "idle"


# ==============================
# Banter source
# ==============================
def get_banter_source(guild_id: str):
    """
    Picks the correct file for the current mode (normal vs dark/AP vs test-dark),
    and returns the live-reloaded dict from the per-path cache.
    """
    # Decide mode
    if dark_mode.get(guild_id, False):
        use_dark = True
    elif test.get(guild_id, False):
        style = test_style.get(guild_id, "normal")
        use_dark = (style == "dark")
    else:
        use_dark = False

    # Resolve the path (env overrides allowed)
    raw_path = BANTER_AP_PATH if use_dark else BANTER_PATH
    path = _path(raw_path)  # keep your existing helper to resolve relative to this file
    data = _load_banter_for_path(str(path))

    # Fallback (same as your original) — only if file failed to load
    if not data:
        print(f"[banter] load failed at {path} — using fallback")
        return {
            "join_prompt": ["Tap ⚔️ to join."],
            "one_liners": ["Almost time...", "Last call..."],
            "winner_burns": ["[player] wins by pure sauce."],
            "players_left": ["[x] left | Keep rinsing."],
            "clapback_miss": ["[player] tried a clapback and missed."],
            "solo_kills": ["[killer] erased [victim] like they were a bad edit."],
            "one_kill": ["[killer] packed [victim] neatly."],
            "two_kills": ["[killer] and [killer2] tag-teamed [victim1] & [victim2]."],
            "self_kill": ["[player] tripped over their own ego."],
            "revive_banter": ["[player] clawed back from the archive."],
            "players_locked": ["Players locked."]
        }

    return data

# ==============================
# Utility
# ==============================
def safe_embed(title: str = None, description: str = None, color: int = 0x2b2d31):
    if not description or not str(description).strip():
        description = "\u200b"
    else:
        # Remove ONLY the stray prize line if some other file adds it
        if isinstance(description, str) and "Each win adds" in description:
            description = "\n".join(
                ln for ln in description.splitlines() if "Each win adds" not in ln
            ).strip() or "\u200b"
    return discord.Embed(title=title, description=description, color=color)


def safe_name(name: str):
    n = (name or "").strip()
    return n if n else "Someone"

def mode_colour(guild_id: str):
    if tournament_mode.get(guild_id, {}).get("active", False):
        return discord.Color.gold()
    if dark_mode.get(guild_id, False):
        return discord.Color.purple()
    if test.get(guild_id, False):
        return discord.Color.teal()
    return discord.Color.blurple()

def resolve_placeholders(text: str, guild_id: str) -> str:
    """Replace any leftover [tokens] with real participant names.
    Different tokens ([a], [b], [x], etc.) get different names when possible.
    The same token repeated uses the same chosen name."""
    tokens = re.findall(r"\[([^\[\]]+)\]", text)
    if not tokens:
        return text

    sess = sessions.get(guild_id, {}) or {}
    roster = (sess.get("players") or sess.get("original_players") or [])[:]  # [(id, name)]
    name_cache = sess.get("name_cache", {})
    # Build a pool of unique participants (by id)
    pool = roster[:]
    random.shuffle(pool)

    mapping = {}  # token -> replacement string
    used_ids = set()

    def pick_name():
        # Prefer unused players so tokens map to different people
        for i, (uid, nm) in enumerate(pool):
            if uid not in used_ids:
                used_ids.add(uid)
                return f"**{name_cache.get(str(uid), safe_name(nm))}**", i
        # If we run out, allow reuse
        if roster:
            uid, nm = random.choice(roster)
            return f"**{name_cache.get(str(uid), safe_name(nm))}**", None
        return "player", None

    for tok in tokens:
        if tok in mapping:
            continue
        rep, idx = pick_name()
        mapping[tok] = rep
        if idx is not None:
            # optional: keep pool small so we don’t reuse same name too often
            pool.pop(idx)

    for tok, rep in mapping.items():
        text = text.replace(f"[{tok}]", rep)
    return text


# ==============================
# Collector (join window + warnings)
# ==============================
@bot.event
async def on_message(message: discord.Message):
    # keep your existing on_message logic—just insert this guard early
    if message.author.bot:
        return

    # If it's the news channel, harvest it
    if NEWS_CHANNEL_ID and message.channel.id == NEWS_CHANNEL_ID:
        store = load_news_store()
        seen = set(store.get("news_banter", []))

        candidates = []
        if message.embeds:
            for e in message.embeds:
                if e.title: candidates.append(e.title)
                if e.description: candidates.append(e.description)
        if message.content:
            candidates.append(message.content)

        changed = False
        for c in candidates:
            line = tidy_news_line(c)
            if len(line) >= 8 and line not in seen:
                store["news_banter"].append(line)
                seen.add(line)
                changed = True

        if changed:
            # Optional: keep only the freshest N items
            MAX_NEWS = int(os.getenv("MAX_NEWS_LINES", "120"))
            store["news_banter"] = store["news_banter"][-MAX_NEWS:]
            save_news_store(store)

    # IMPORTANT: keep processing commands after custom on_message
    await bot.process_commands(message)

async def collect_reactions(interaction: discord.Interaction, join_message: discord.Message, guild_id: str):
    guild_id = str(guild_id)
    banter = sessions[guild_id]["banter"]
    one_liners = banter.get("one_liners", [])

    # 60s window, one set of warnings
    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION
    warned_30 = False
    warned_15 = False

    exp_no = sessions[guild_id].get("expected_game_no")
    game_text = f" (Game {exp_no})" if exp_no else ""

    # use the real join embed URL for “Slide here”
    slide_url = getattr(join_message, "jump_url", None) or sessions[guild_id].get("slide_url") or ""

    def check(reaction, user):
        valid = {"⚔", "⚔️"}
        try:
            msg_ok = reaction.message.id == join_message.id
        except AttributeError:
            msg_ok = False
        return msg_ok and str(reaction.emoji) in valid and not user.bot

    seen = set(uid for uid, _ in sessions[guild_id]["players"])

    while True:
        now = discord.utils.utcnow().timestamp()
        remaining = int(end_time - now)
        if remaining <= 0:
            break

        # non-blocking “wait_for”; we tick every 1s regardless
        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=1.0, check=check)
            if user.id not in seen:
                display = getattr(user, "display_name", user.name)
                sessions[guild_id]["players"].append((user.id, display))
                sessions[guild_id].setdefault("name_cache", {})[str(user.id)] = display
                seen.add(user.id)
        except asyncio.TimeoutError:
            pass
        except Exception:
            pass

        # 30s warning (fires once)
        if (not warned_30) and (remaining <= 30) and (remaining > 15):
            warned_30 = True
            desc = f"{random.choice(one_liners) if one_liners else 'Almost time...'}\n\n🔗 [Slide here]({slide_url})"
            await interaction.channel.send(embed=safe_embed(
                title=f"⏳ 30 Seconds Left!{game_text}",
                description=desc,
                color=mode_colour(guild_id)
            ))

        # 15s warning (fires once)
        if (not warned_15) and (remaining <= 15):
            warned_15 = True
            desc = f"{random.choice(one_liners) if one_liners else 'Last call...'}\n\n🔗 [Slide here]({slide_url})"
            await interaction.channel.send(embed=safe_embed(
                title=f"⏳ 15 Seconds Left!{game_text}",
                description=desc,
                color=mode_colour(guild_id)
            ))

    # final reconciliation: include anyone who reacted
    try:
        fresh = await interaction.channel.fetch_message(join_message.id)
        for rxn in fresh.reactions:
            if str(rxn.emoji) in {"⚔", "⚔️"}:
                async for u in rxn.users(limit=None):
                    if not u.bot and u.id not in seen:
                        display = getattr(u, "display_name", u.name)
                        sessions[guild_id]["players"].append((u.id, display))
                        sessions[guild_id].setdefault("name_cache", {})[str(u.id)] = display
                        seen.add(u.id)
    except Exception:
        pass

    # lock players
    players = list(dict.fromkeys(sessions[guild_id]["players"]))
    if len(players) < MIN_PLAYERS:
        await interaction.channel.send(embed=safe_embed(
            title="🪞 Not Enough Mugs to Rinse",
            description="You can’t have a mug-off with just one poser. Grab a few more delulus first."
        ))
        sessions[guild_id]["running"] = False
        sessions[guild_id]["phase"] = "idle"
        return False

    sessions[guild_id]["players"] = players
    return True


# ==============================
# Slash Commands
# ==============================
@bot.tree.command(name="sync", description="Resync slash commands (admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def sync_cmd(interaction: discord.Interaction):
    try:
        await bot.tree.sync(guild=interaction.guild)
        await interaction.response.send_message("✅ Commands re-synced.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Sync failed: {e}", ephemeral=True)

@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)

    # init session
    sessions.setdefault(guild_id, {
        "players": [], "ranks": [], "running": False, "revived_roles": {},
        "revived_players": [], "immunity_rounds": {}, "revenge_targets": {},
        "revivals_used": 0, "original_players": [], "used_revenge": set(),
        "round_num": 0, "banter": get_banter_source(guild_id), "phase": "idle",
    })

    if sessions[guild_id].get("phase") in ("joining", "running"):
        await interaction.response.send_message("A Mug-Off is already in progress. Please wait for it to finish.", ephemeral=True)
        return

    # We DO NOT increment any game counters until players are locked.
    # Compute the *expected* game number (for titles/warnings only).
    expected_no = None
    if tournament_mode.get(guild_id, {}).get("active", False):
        expected_no = tournament_mode[guild_id].get("game_numbers", 0) + 1
    elif dark_mode.get(guild_id, False):
        expected_no = dark_games.get(guild_id, 0) + 1
    elif test.get(guild_id, False):
        expected_no = test_games.get(guild_id, 0) + 1
    sessions[guild_id]["expected_game_no"] = expected_no

    sessions[guild_id]["players"] = []
    sessions[guild_id]["ranks"] = []
    sessions[guild_id]["running"] = True
    sessions[guild_id]["revived_roles"] = {}
    sessions[guild_id]["revived_players"] = []
    sessions[guild_id]["immunity_rounds"] = {}
    sessions[guild_id]["revenge_targets"] = {}
    sessions[guild_id]["revivals_used"] = 0
    sessions[guild_id]["original_players"] = []
    sessions[guild_id]["used_revenge"] = set()
    sessions[guild_id]["round_num"] = 0
    sessions[guild_id]["banter"] = get_banter_source(guild_id)
    sessions[guild_id]["name_cache"] = {}

    # Join prompt text & the mode-specific title
    banter = sessions[guild_id]["banter"]
    join_prompt = random.choice(banter.get("join_prompt", ["60 seconds — tap ⚔️ to join."]))

    # Per-mode numbering in title uses expected number; counters are not incremented yet
    if expected_no:
        jt = f" (Game {expected_no})"
    else:
        jt = ""

    # Title logic per mode (tournament > dark > test > normal)
    if tournament_mode.get(guild_id, {}).get("active", False):
        title = f"💀 MUG-OFF Live{jt} 💀"
    elif dark_mode.get(guild_id, False):
        title = f"💀 MUG-OFF AP Edition{jt} 💀"
    elif test.get(guild_id, False):
        pretty = {"normal": "Test Edition", "tournament": "Test Tournament", "dark": "Test AP Edition"}.get(
            test_style.get(guild_id, "normal"), "Test Edition")
        title = f"💀 MUG-OFF {pretty}{jt} 💀"
    else:
        title = f"💀 MUG-OFF Live 💀"

    # mark session as joining
    sessions[guild_id]["phase"] = "joining"

    embed = safe_embed(title=title, description=f"{join_prompt}", color=mode_colour(guild_id))
    await interaction.response.send_message(embed=embed)

    join_msg = await interaction.original_response()
    # Persist the real jump URL from the first embed (join prompt)
    sessions[guild_id]["slide_url"] = getattr(join_msg, "jump_url", None) or sessions[guild_id].get("slide_url")
    try:
        await join_msg.add_reaction("⚔️")
    except Exception:
        pass

    sessions[guild_id]["join_message_id"] = join_msg.id

    # Collect
    ok = await collect_reactions(interaction, join_msg, guild_id)
    if not ok:
        sessions[guild_id]["phase"] = "idle"
        return

    # increment game number now that players are locked
    expected_no = sessions[guild_id].get("expected_game_no")
    if expected_no:
        if tournament_mode.get(guild_id, {}).get("active", False):
            tournament_mode[guild_id]["game_numbers"] = expected_no
        elif dark_mode.get(guild_id, False):
            dark_games[guild_id] = expected_no
        elif test.get(guild_id, False):
            test_games[guild_id] = expected_no
        sessions[guild_id]["current_game_no"] = expected_no

    sessions[guild_id]["phase"] = "running"

    # Cache names
    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()
    for uid, nm in sessions[guild_id]["original_players"]:
        sessions[guild_id].setdefault("name_cache", {})[str(uid)] = safe_name(nm)

    try:
        await run_mugoff(interaction.channel, guild_id)
    except Exception as e:
        await interaction.channel.send(f"❌ Mug-Off crashed: `{e}`")
        sessions[guild_id]["running"] = False
        sessions[guild_id]["phase"] = "idle"
#news

@bot.command(name="refresh_news")
@commands.has_permissions(manage_guild=True)
async def refresh_news(ctx, limit: int = 50):
    """Backfill recent news lines from the configured news channel."""
    if not NEWS_CHANNEL_ID:
        return await ctx.reply("NEWS_CHANNEL_ID is not set.")
    ch = bot.get_channel(NEWS_CHANNEL_ID)
    if not ch:
        return await ctx.reply("I can't see the news channel. Check permissions/ID.")

    store = load_news_store()
    seen = set(store.get("news_banter", []))  # simple de-dup
    added = 0

    async for m in ch.history(limit=limit, oldest_first=False):
        # prefer headline text from embed if present, else message content
        candidates = []
        if m.embeds:
            for e in m.embeds:
                if e.title: candidates.append(e.title)
                if e.description: candidates.append(e.description)
        if m.content:
            candidates.append(m.content)

        for c in candidates:
            line = tidy_news_line(c)
            if len(line) < 8:  # skip too-short bits
                continue
            if line in seen:
                continue
            store["news_banter"].append(line)
            seen.add(line)
            added += 1
            if added >= limit:  # cap inserts
                break

        if added >= limit:
            break

    save_news_store(store)
    await ctx.reply(f"News refreshed. Added {added} line(s). Total: {len(store['news_banter'])}.")

@bot.tree.command(name="mugwar_on", description="Start a new tournament")
async def mugwar_on(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    # NEW: clear any stale 'joining/running' phase
    _unstick_session(guild_id)
    
    if sessions.get(guild_id, {}).get("phase") in ("joining", "running"):
        await interaction.response.send_message(
            "A game is currently in progress. Finish it before switching to Tournament.", ephemeral=True
        )
        return

    # Enable tournament; disable other modes and reset their counters
    tournament_mode[guild_id] = {"active": True, "game_numbers": 0}
    dark_mode[guild_id] = False
    dark_games[guild_id] = 0
    test[guild_id] = False
    test_games[guild_id] = 0

    # 🔁 NEW: clear this guild's previous tournament wins so Game 1 shows only one winner
    tw = get_tourney_wins(guild_id)
    tw.clear()
    save_credits()

    await interaction.response.send_message("🏁 MugWar Tournament started!", ephemeral=True)


@bot.tree.command(name="mugwar_off", description="End the current tournament")
async def mugwar_off(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)  # ✅ ack within 3s

    try:
        guild_id = str(interaction.guild_id)  # ✅ consistent id
        tourney = get_tourney_wins(guild_id)

        # --- ensure session is idle in this guild ---
        s = sessions.setdefault(guild_id, {})
        s["running"] = False
        s["phase"] = "idle"
        s.setdefault("players", [])


        # 🏆 Top 3
        champs_embed = safe_embed(title="🏆 Top 3 MugWar Champs")
        top_3 = sorted(tourney.items(), key=lambda x: x[1], reverse=True)[:3]
        if top_3:
            champs_embed.description = "\n".join(
                f"**{(interaction.guild.get_member(int(uid)).display_name if interaction.guild.get_member(int(uid)) else 'Player ' + uid)}** — {w} win{'s' if w != 1 else ''}"
                for uid, w in top_3
            )
        await interaction.channel.send(embed=champs_embed)

        # 👑 Crown Holder — wishlist gifts
        lines, total_gifts = [], 0
        for uid, w in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
            if w:
                m = interaction.guild.get_member(int(uid))
                name = m.display_name if m else f"Player {uid}"
                gifts = w * 2
                total_gifts += gifts
                lines.append(f"**{name}** — {w} win{'s' if w != 1 else ''} = {gifts} wishlist gifts 🎁")

        if lines:
            crown_embed = safe_embed(
                title="👑 Crown Holder 👑",
                description="\n".join(lines) + f"\n\n**Total wishlist gifts awarded:** {total_gifts}",
                color=discord.Color.gold()
            )
            await interaction.channel.send(embed=crown_embed)

        # ✅ Closing message
        final_embed = safe_embed(
            title="✅ MugWar is officially over",
            description=(
                "Legends today, lobby snacks tomorrow. 😏\n"
                "🏆 Enjoy the crown—timer's ticking. "
                "Sip your victory while it's hot; claim with @YaEli before the caffeine kicks in and she upgrades emotes ☕💃"
            ),
            color=discord.Color.green()
        )
        await interaction.channel.send(embed=final_embed)

        # reset tournament counter/state (robust if key missing)
        tm = tournament_mode.setdefault(guild_id, {"active": False, "game_numbers": 0})
        tm["active"] = False
        tm["game_numbers"] = 0

        await interaction.followup.send("✅ MugWar Tournament ended!", ephemeral=True)  # ✅ always replies
    except Exception as e:
        await interaction.followup.send(f"❌ MugWar off failed: `{e}`", ephemeral=True)



# ----- Dark Mode toggles -----
@bot.tree.command(name="dark_on", description="Enable Dark (AP+) Edition mode for this server.")
async def dark_on_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    if sessions.get(guild_id, {}).get("phase") in ("joining", "running"):
        await interaction.response.send_message("A game is currently in progress. Finish it before switching to Dark mode.", ephemeral=True)
        return
    # Enable dark; disable other modes and reset their counters
    dark_mode[guild_id] = True
    dark_games[guild_id] = 0
    tournament_mode[guild_id] = {"active": False, "game_numbers": 0}
    test[guild_id] = False
    test_games[guild_id] = 0
    await interaction.response.send_message("🌑 Dark (AP+) Edition is now enabled for this server.", ephemeral=True)

@bot.tree.command(name="dark_off", description="Disable Dark (AP+) Edition mode for this server.")
async def dark_off_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    dark_mode[guild_id] = False
    dark_games[guild_id] = 0
    await interaction.response.send_message("🌞 Dark (AP+) Edition is now disabled for this server.", ephemeral=True)

# ----- Test toggles -----
@bot.tree.command(name="test_on", description="Enable Test mode (no crowns; thank-you prizes)")
@app_commands.describe(style="Visual style: normal, tournament, or dark")
@app_commands.choices(style=[
    app_commands.Choice(name="Normal", value="normal"),
    app_commands.Choice(name="Tournament", value="tournament"),
    app_commands.Choice(name="Dark/AP", value="dark"),
])
async def test_on(interaction: discord.Interaction, style: app_commands.Choice[str] = None):
    gid = str(interaction.guild_id)
    if sessions.get(gid, {}).get("phase") in ("joining", "running"):
        await interaction.response.send_message("A game is currently in progress. Finish it before switching to Test mode.", ephemeral=True)
        return
    # Enable test; disable other modes and reset their counters
    test[gid] = True
    test_games[gid] = 0
    tournament_mode[gid] = {"active": False, "game_numbers": 0}
    dark_mode[gid] = False
    dark_games[gid] = 0
    test_style[gid] = (style.value if style else "normal")
    pretty = {"normal": "Normal", "tournament": "Tournament", "dark": "Dark/AP"}[test_style[gid]]
    await interaction.response.send_message(
        f"⚔️ Test mode enabled — style: **{pretty}**.\nChapters show *Test – No Crowns this time*.",
        ephemeral=True
    )

@bot.tree.command(name="test_style", description="Change the Test visual style")
@app_commands.describe(style="normal / tournament / dark")
@app_commands.choices(style=[
    app_commands.Choice(name="Normal", value="normal"),
    app_commands.Choice(name="Tournament", value="tournament"),
    app_commands.Choice(name="Dark/AP", value="dark"),
])
async def test_style_cmd(interaction: discord.Interaction, style: app_commands.Choice[str]):
    gid = str(interaction.guild_id)
    if not test.get(gid, False):
        await interaction.response.send_message("Test isn't enabled.", ephemeral=True)
        return
    test_style[gid] = style.value
    await interaction.response.send_message(f"🧪 Test style set to **{style.name}**.", ephemeral=True)

@bot.tree.command(name="test_off", description="Disable Test mode")
async def test_off(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)  # ✅ ack quickly

    try:
        gid = str(interaction.guild_id)
        test[gid] = False
        test_games[gid] = 0

        tw = get_test_wins(gid)
        champs = sorted(tw.items(), key=lambda x: x[1], reverse=True)[:3]
        champs_embed = safe_embed(title="🏆 Top 3 Test Champs")
        if champs:
            champs_embed.description = "\n".join(
                f"**{(interaction.guild.get_member(int(uid)).display_name if interaction.guild.get_member(int(uid)) else 'Player ' + uid)}** — {w}"
                for uid, w in champs
            )
        await interaction.channel.send(embed=champs_embed)

        results = safe_embed(title="📜 Test Run Results")
        if tw:
            results.description = "\n".join(
                f"{(interaction.guild.get_member(int(uid)).display_name if interaction.guild.get_member(int(uid)) else 'Player ' + uid)} — {w}"
                for uid, w in sorted(tw.items(), key=lambda x: x[1], reverse=True)
            )
        await interaction.channel.send(embed=results)

        await interaction.followup.send("⚔️ Test run complete.", ephemeral=True)  # ✅ guaranteed reply
    except Exception as e:
        await interaction.followup.send(f"❌ Test off failed: `{e}`", ephemeral=True)

@bot.tree.command(name="force_reset", description="Force-clear a stuck Mug-Off session (admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def force_reset(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    sessions[gid] = {"phase": "idle", "running": False, "players": []}
    await interaction.response.send_message("🔄 Session force-reset.", ephemeral=True)

# ==============================
# GAME LOOP
# ==============================
async def run_mugoff(channel: discord.TextChannel, guild_id: str):
    guild_id = str(guild_id)
    banter = sessions[guild_id]["banter"]

    headcount = len(sessions[guild_id]["players"])  # initial count

    # Prize Pool (mode-specific formatting)
    is_tourney = tournament_mode.get(guild_id, {}).get("active", False)
    is_dark = dark_mode.get(guild_id, False)
    is_test = test.get(guild_id, False)

    chapter = CHAPTER_LOCK or chapter_for_mode(guild_id)
    reward_text = "**Reward:** 1 WIN = 2 wishlist gifts 🎁" 

    if is_dark:
        disclaimer = random.choice(banter.get("disclaimer", ["Adults only. Proceed if you like it spicy."]))
        desc = f"{reward_text}\n**Headcount:** {headcount}\n**Chapter:** {chapter}\n**Disclaimer:** {disclaimer}"
        
    elif is_tourney:
        # Pull from live cache (normal banter file is the source for bragging_rights)
        base_banter = _load_banter_for_path(str(_path(BANTER_PATH)))
        brag = random.choice(base_banter.get("bragging_rights", ["Bragging rights secured."]))
        desc = f"{reward_text}\n**Headcount:** {headcount}\n**Chapter:** {chapter}\n**Bragging Rights:** {brag}"
    
        pool = safe_embed(title="💰 Mug-Off Prize Pool 💰", description=desc, color=mode_colour(guild_id))
        await channel.send(embed=pool)

    # Players locked banner (after pool) — compute game_text for ALL modes
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_no = tournament_mode[guild_id].get("game_numbers", 1)
        game_text = f" (Game {game_no})"
    elif dark_mode.get(guild_id, False):
        game_no = dark_games.get(guild_id, 1)
        game_text = f" (Game {game_no})"
    elif test.get(guild_id, False):
        game_no = test_games.get(guild_id, 1)
        game_text = f" (Game {game_no})"
    else:
        game_text = ""

    locked_line_raw = random.choice(banter.get("players_locked", banter.get("one_liners", ["Players locked."])))
    locked_line = resolve_placeholders(locked_line_raw, guild_id)
    await channel.send(embed=safe_embed(
        title=f"🔒 Players Locked{game_text}",
        description=f"{locked_line}",
        color=mode_colour(guild_id)
    ))

    # Pools
    def get_pool(key):
        lst = banter.get(key, [])[:]
        random.shuffle(lst)
        return lst

    miss_pool = get_pool("clapback_miss")
    revive_pool = get_pool("revive_banter")
    solo_pool = get_pool("solo_kills")
    one_kill_pool = get_pool("one_kill")
    two_kill_pool = get_pool("two_kills")
    self_kill_pool = get_pool("self_kill")
    players_left_lines = banter.get("players_left", ["[x] left | Keep rinsing."])

    # State
    sessions[guild_id]["round_num"] = 0
    sessions[guild_id]["revivals_used"] = 0
    total_kills = 0
    pending_revival = False
    revival_ready_round = -1

    # Clapback rounds
    while len(sessions[guild_id]["players"]) > 1:
        sessions[guild_id]["round_num"] += 1
        clapback_count = sessions[guild_id]["round_num"]
        players_now = len(sessions[guild_id]["players"])
        eliminations_this_embed = 0
        lines_out = []

        # pace
        await asyncio.sleep(CLAPBACK_INTERVAL)

        # dynamic 1–3 per round, cap by players
        clapbacks_this_round = random.randint(2, 3) if players_now >= 9 else random.randint(1, 3)

        for _ in range(clapbacks_this_round):
            if len(sessions[guild_id]["players"]) <= 1:
                break
            if eliminations_this_embed >= (3 if players_now >= 10 else 2):
                break

            roll = random.randint(0, 10)

            def fmt(emoji, text):
                return f"{emoji} | {text}"

            def fill(text, **kw):
                t = text
                for k, v in kw.items():
                    t = t.replace(f"[{k}]", str(v))
                return t

            # Miss
            if roll <= 2 and miss_pool:
                player = random.choice(sessions[guild_id]["players"])  # (id, name)
                pname = sessions[guild_id]["name_cache"].get(str(player[0]), safe_name(player[1]))
                raw = random.choice(miss_pool)
                out_line = fill(raw, player=f"**{pname}**")
                if out_line.strip():
                    lines_out.append(fmt("🫗", out_line))
                continue

            # Self-kill
            if roll >= 9 and self_kill_pool and len(sessions[guild_id]["players"]) > 2:
                victim = random.choice(sessions[guild_id]["players"])  # (id, name)
                vname = sessions[guild_id]["name_cache"].get(str(victim[0]), safe_name(victim[1]))
                raw = random.choice(self_kill_pool)
                out_line = fill(raw, player=f"~~{vname}~~")
                # ensure victim is visibly struck even if template lacks [player]
                if "[player]" not in raw and "~~" not in out_line:
                    out_line = f"{out_line} — ~~{vname}~~"
                sessions[guild_id]["ranks"].insert(0, victim)
                sessions[guild_id]["players"].remove(victim)
                eliminations_this_embed += 1
                total_kills += 1
                lines_out.append(fmt("💥", out_line))
                continue

            # Solo kill
            if solo_pool:
                victim = random.choice(sessions[guild_id]["players"])  # (id, name)
                remaining = [p for p in sessions[guild_id]["players"] if p != victim]
                killer = random.choice(remaining)
                kname = sessions[guild_id]["name_cache"].get(str(killer[0]), safe_name(killer[1]))
                vname = sessions[guild_id]["name_cache"].get(str(victim[0]), safe_name(victim[1]))
                raw = random.choice(solo_pool)
                out_line = fill(raw, killer=f"**{kname}**", victim=f"~~{vname}~~")
                # ensure victim is visibly struck even if template lacks [victim]
                if "[victim]" not in raw and "~~" not in out_line:
                    out_line = f"{out_line} — ~~{vname}~~"
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                total_kills += 1
                lines_out.append(fmt("☠️", out_line))

            # Optional two-kill burst (rare)
            if two_kill_pool and random.random() < 0.15 and len(sessions[guild_id]["players"]) > 3 and eliminations_this_embed < (3 if players_now >= 10 else 2):
                v1 = random.choice(sessions[guild_id]["players"]) ; remaining = [p for p in sessions[guild_id]["players"] if p != v1]
                v2 = random.choice(remaining)
                killer = random.choice([p for p in sessions[guild_id]["players"] if p not in (v1, v2)])
                kname = sessions[guild_id]["name_cache"].get(str(killer[0]), safe_name(killer[1]))
                n1 = sessions[guild_id]["name_cache"].get(str(v1[0]), safe_name(v1[1]))
                n2 = sessions[guild_id]["name_cache"].get(str(v2[0]), safe_name(v2[1]))
                raw = random.choice(two_kill_pool)
                out_line = fill(raw, killer=f"**{kname}**", victim1=f"~~{n1}~~", victim2=f"~~{n2}~~")
                # ensure both victims are struck even if template lacks victim tokens
                if ("[victim1]" not in raw and "[victim2]" not in raw) and "~~" not in out_line:
                    out_line = f"{out_line} — ~~{n1}~~ & ~~{n2}~~"
                sessions[guild_id]["players"].remove(v1)
                sessions[guild_id]["players"].remove(v2)
                sessions[guild_id]["ranks"].insert(0, v1)
                sessions[guild_id]["ranks"].insert(0, v2)
                eliminations_this_embed += 2
                total_kills += 2
                lines_out.append(fmt("🗡️", out_line))

        # Revival scheduling & trigger
        revival_possible = len(sessions[guild_id]["ranks"]) >= 2 and sessions[guild_id]["revivals_used"] < 2
        if revival_possible and not pending_revival and total_kills >= 5 and sessions[guild_id]["revivals_used"] == 0:
            pending_revival = True
            revival_ready_round = sessions[guild_id]["round_num"] + 2  # skip next round
        if revival_possible and pending_revival and sessions[guild_id]["round_num"] >= revival_ready_round:
            a = sessions[guild_id]["ranks"].pop(0)
            b = sessions[guild_id]["ranks"].pop(0)
            sessions[guild_id]["players"].append(a)
            sessions[guild_id]["players"].append(b)
            sessions[guild_id]["revivals_used"] += 1
            pending_revival = False

            an = sessions[guild_id]["name_cache"].get(str(a[0]), safe_name(a[1]))
            bn = sessions[guild_id]["name_cache"].get(str(b[0]), safe_name(b[1]))
            raw = random.choice(revive_pool) if revive_pool else "[player] rose from the dead."
            rline = raw.replace("[player]", f"**{an}** & **{bn}**").replace("[a]", f"**{an}**").replace("[b]", f"**{bn}**")
            rev_embed = safe_embed(title="🧟 Rise from the Dead", description=rline, color=mode_colour(guild_id))
            await channel.send(embed=rev_embed)

        # Send clapback bundle
        if lines_out:
            left_line = random.choice(players_left_lines).replace("[x]", str(len(sessions[guild_id]["players"])))
            lines_out.append(f"\n\n*{left_line}*")
            # normalize lines, ensure any leftover [tokens] become real names
            formatted = []
            for l in lines_out:
                l = l.rstrip().rstrip("|").strip()
                if " " in l:
                    emoji, rest = l.split(" ", 1)
                else:
                    emoji, rest = "•", l
                rest = resolve_placeholders(rest, guild_id)
                formatted.append(f"{emoji} {rest}")

            desc = "\n".join(formatted) if formatted else "—"
            await channel.send(embed=safe_embed(
                title=f"⚔️ Clapback {clapback_count}",
                description=desc,
                color=mode_colour(guild_id)
            ))

    # Winner
    champ = sessions[guild_id]["players"][0]
    winner_name = sessions[guild_id]["name_cache"].get(str(champ[0]), safe_name(champ[1]))

    if tournament_mode.get(guild_id, {}).get("active", False):
        total_prize = 500
        add_tourney_win(champ[0], guild_id)
    elif dark_mode.get(guild_id, False):
        total_prize = 500
        add_ap_win(champ[0], guild_id)
    elif test.get(guild_id, False):
        total_prize = 0
        add_test_win(champ[0], guild_id)
    else:
        total_prize = 50 * len(sessions[guild_id]["original_players"])
        add_normal_win(champ[0], guild_id)

    # Game number in title for modes only
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_no = tournament_mode[guild_id].get("game_numbers", 1)
        game_text = f" (Game {game_no})"
    elif dark_mode.get(guild_id, False):
        game_no = dark_games.get(guild_id, 1)
        game_text = f" (Game {game_no})"
    elif test.get(guild_id, False):
        game_no = test_games.get(guild_id, 1)
        game_text = f" (Game {game_no})"
    else:
        game_text = ""

    burn = random.choice(banter.get("winner_burns", ["[player] wins by pure sauce."]))
    burn = burn.replace("[player]", f"**{winner_name}**")
    last = safe_embed(title=f"👑 Last Laugh{game_text}", description=burn, color=mode_colour(guild_id))
    await channel.send(embed=last)

    # ---- Crown summaries (mid-game) ----
    gid = guild_id
    is_tourney = tournament_mode.get(gid, {}).get("active", False)
    is_dark = dark_mode.get(gid, False)
    is_test = test.get(gid, False)
    
    if is_tourney:
        # List everyone with tourney wins so far (this tournament)
        tw = get_tourney_wins(gid)
        lines = []
        for uid, w in sorted(tw.items(), key=lambda x: x[1], reverse=True):
            if w:
                m = channel.guild.get_member(int(uid)) if channel.guild else None
                name = m.display_name if m else f"Player {uid}"
                lines.append(f"**{name}** — {w} win{'s' if w != 1 else ''}")
        desc = "\n".join(lines) if lines else f"**{winner_name}** — 1 win"
        await channel.send(embed=safe_embed(
            title="👑 Crown Holder 👑",
            description=desc,
            color=discord.Color.gold()
        ))
    
    elif is_dark:
        # List everyone with AP/Dark wins so far
        aw = get_ap_wins(gid)
        lines = []
        for uid, w in sorted(aw.items(), key=lambda x: x[1], reverse=True):
            if w:
                m = channel.guild.get_member(int(uid)) if channel.guild else None
                name = m.display_name if m else f"Player {uid}"
                lines.append(f"**{name}** — {w} win{'s' if w != 1 else ''}")
        desc = "\n".join(lines) if lines else f"**{winner_name}** — 1 win"
        await channel.send(embed=safe_embed(
            title="👑 AP Crown Holder 👑",
            description=desc,
            color=discord.Color.purple()
        ))
    
    elif is_test:
        # Keep test simple (per-game listing)
        disp_no = sessions.get(gid, {}).get("current_game_no")
        title_txt = f"🧪 Test Game Winners (Game {disp_no})" if disp_no else "🧪 Test Game Winners"
        await channel.send(embed=safe_embed(
            title=title_txt,
            description=f"• {winner_name}",
            color=discord.Color.teal()
        ))


    # Normal Top Rinsers
    if not is_tourney and not is_dark and not is_test:
        top_rinsers = sessions.get(gid, {}).get("ranks", [])[-3:]
        if top_rinsers:
            top_text = "\n".join(
                f"🥇 {safe_name(r[1])}" if i == 2 else
                f"🥈 {safe_name(r[1])}" if i == 1 else
                f"🥉 {safe_name(r[1])}"
                for i, r in enumerate(reversed(top_rinsers))
            )
            await channel.send(embed=safe_embed(
                title="🔥 Top Rinsers 👌",
                description=top_text,
                color=discord.Color.orange()
            ))

    # final prize shout (show wishlist gifts instead of credits)
    if total_prize > 0:  # keep this as the gate so Test mode still hides the prize
        await channel.send(embed=safe_embed(
            title="🎁 Winner's Prize",
            description=(
                f"**{winner_name}** — 1 WIN = 2 wishlist gifts 🎁"
                
            )
        ))

    sessions[guild_id]["running"] = False
    sessions[guild_id]["phase"] = "idle"

# ==============================
# Help (optional)
# ==============================
@bot.tree.command(name="reload_banter", description="Reload banter files (normal/AP) and report their mtimes")
async def reload_banter(interaction: discord.Interaction):
    # Touch both paths; loader will decide if it needs to re-read
    norm = _load_banter_for_path(str(_path(BANTER_PATH)))
    ap   = _load_banter_for_path(str(_path(BANTER_AP_PATH)))

    # Peek mtimes from the bank (nice to see in logs)
    ap_norm = os.path.abspath(str(_path(BANTER_PATH)))
    ap_ap   = os.path.abspath(str(_path(BANTER_AP_PATH)))
    mtn = _BANTER_BANK.get(ap_norm, {}).get("mtime")
    mta = _BANTER_BANK.get(ap_ap, {}).get("mtime")
    await interaction.response.send_message(
        f"✅ Reloaded.\n• normal: `{ap_norm}` mtime={mtn}\n• AP: `{ap_ap}` mtime={mta}",
        ephemeral=True
    )

@bot.tree.command(name="mughelp", description="Show the Mug-Off command summary")
async def mughelp(interaction: discord.Interaction):
    txt = (
        "**/mugoff** — start a game.\n"
        "**/mugwar_on**, **/mugwar_off** — tournament controls.\n"
        "**/dark_on**, **/dark_off** — Dark (AP) mode.\n"
        "**/test_on** [style], **/test_style** [style], **/test_off** — Test mode controls.\n"
    )
    await interaction.response.send_message(txt, ephemeral=True)

@bot.event
async def on_ready():
    try:
        n_path = os.path.abspath(str(_path(BANTER_PATH)))
        a_path = os.path.abspath(str(_path(BANTER_AP_PATH)))

        import hashlib
        def _md5(p):
            with open(p, "rb") as f:
                return hashlib.md5(f.read()).hexdigest()

        print(f"[READY] {bot.user} online | guilds={len(bot.guilds)}")
        print(f"[BANTER] normal: {n_path} md5={_md5(n_path)}")
        print(f"[BANTER] AP    : {a_path} md5={_md5(a_path)}")

        # optional: make sure slash commands are in every guild
        for g in bot.guilds:
            try:
                await bot.tree.sync(guild=g)
            except Exception as e:
                print(f"[SYNC] {g.name} ({g.id}) failed: {e}")

    except Exception as e:
        print("[READY] boot checks error:", e)


# ===== Banter utilities (owner) =====

EXPECTED_KEYS = [
    "join_prompt","one_liners","winner_burns","players_left","clapback_miss",
    "solo_kills","one_kill","two_kills","self_kill","revive_banter","players_locked"
]


# make sure BANTER is global at the top
BANTER = {}

# ... your original load here
with open("banter.json", "r", encoding="utf-8") as f:
    BANTER = json.load(f)

class Admin(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(name="reload_banter", description="Reload banter.json without restarting the bot.")
    @app_commands.checks.has_permissions(administrator=True)
    async def reload_banter(self, interaction: discord.Interaction):
        global BANTER
        with open("banter.json", "r", encoding="utf-8") as f:
            BANTER = json.load(f)
        await interaction.response.send_message("Banter reloaded ✅", ephemeral=True)

async def setup(bot):
    await bot.add_cog(Admin(bot))


@bot.command(name="banter_where")
@commands.is_owner()
async def banter_where(ctx):
    gid = str(ctx.guild.id)
    use_dark = dark_mode.get(gid, False) or (test.get(gid, False) and test_style.get(gid, "normal") == "dark")
    from pathlib import Path
    p = (_path(BANTER_ADULT_FILE if use_dark else BANTER_FILE)).resolve()
    await ctx.send(f"📦 loading from: `{p}`\n🌓 mode file: `{'banter_adult.json' if use_dark else 'banter.json'}`")

# Guarded: prevent duplicate registration on double-import
if not bot.get_command("banter_preview"):
    @bot.command(name="banter_preview")
    @commands.is_owner()
    async def banter_preview(ctx, key: str = "winner_burns", idx: int = 0):
        src = get_banter_source(str(ctx.guild.id))  # reads from disk right now
        pool = src.get(key, [])
        if not pool:
            return await ctx.send(f"ℹ️ `{key}` missing or empty.")
        idx = max(0, min(idx, len(pool)-1))
        await ctx.send(f"🔎 {key}[{idx}]: {pool[idx][:190]}")

@bot.command(name="banter_check")
@commands.is_owner()
async def banter_check(ctx):
    src = get_banter_source(str(ctx.guild.id))
    missing = [k for k in EXPECTED_KEYS if k not in src]
    counts = ", ".join(f"{k}:{len(src.get(k, []))}" for k in EXPECTED_KEYS if k in src and isinstance(src[k], list))
    msg = []
    if missing:
        msg.append("❌ Missing keys: " + ", ".join(missing))
    if counts:
        msg.append("✅ Counts: " + counts)
    if not msg:
        msg.append("⚠️ banter file loaded but shape looks odd.")
    await ctx.send("\n".join(msg))

# prime the cache on boot (safe if files missing)
_load_banter_for_path(str(_path(BANTER_PATH)))
_load_banter_for_path(str(_path(BANTER_AP_PATH)))

# ==============================
# Run
# ==============================
if __name__ == "__main__":
    if not TOKEN:
        print("DISCORD_TOKEN env var not set.")
    else:
        bot.run(TOKEN)









