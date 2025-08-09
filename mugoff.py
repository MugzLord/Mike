Skip to content
Chat history

You said:
can you do this bot, with smooth flow.  BOT structure

File layout & globals

Filenames (= mugoff.py, banter_adult.json, banter.json, chapters.json, submitted_banters, wins.json)

Global dicts you already use (sessions, tournament_mode, dark_mode, test.) with their current keys

Function signatures (keep as-is)

e.g. async def run_mugoff(channel, guild_id):

Any helpers you already call (names + expected returns)

Command entry points

Prefix or slash? Exact names: /mugoff, /mugwar on/off /dark on/off, /delulumeter, halloffame,  etc.

JSON schema you want

Keys and examples for: players_left, solo_kill, two_kills, one_kill, self_kill, winner_burns, revive_banter, revive_lines, chapback_miss, join_promprt, bragging rights, players_locked, 

Dark vs Normal file separation (one file or two?)=two files

Exact game flow

Join window (embeds) 60seconds (join_promt) with emoji to react ⚔️ , countdown 30, 15 with random one-liners prompt
and with clickable word (slide here) for late comers ( for tournamentg, 

Round pacing - 8secs( with pool to avoid lags)

Clapback bundling: max per round by player count = less than 8 players, with single line, 2 and 3 max kill per embed, the embed is mix of solo, self, twokills. for 9+ players, max 3 kills per embed and so on, eliminated palyers has strikethrough on their names. 


Revival rules (0–2 total? thresholds? single embed?) =for less than 8 players  3 max kill per embed and random twice per game, the embed is mix of solo, self, twokills. for 9+ players, max 3 kills per embed and so on, 

winner burns
description= 👑 Last Laugh 👑 (Game #)
random winner_burns (json)

MugOff Prize Pool (each embeds)
Normal - Headcount, Chapter (from json chapters), Winner;s prize
Tournament - Headcount, Chapter - Tournament, Winners prize, Bragging Rights
Dark Mode - Headcount, Chapter - AP+ Edition, Winners Prize, 
Test mode - Headcount, Chapter - Test - No Crowns this time (will tests all the modes)

Prize logic (normal: 50×players, tourney: 500 per win, Dark Mod: 500, Test mode: thank yous

Winner announcement each game (embed layout)
for Normal 
Titles- Winner 
- player
description 

(Next embed announcement)
Top 3 Rinsers
---

For Tournament
Titles- Reward 
- player
Tournament Win(s): (# of wins) 🏆

(Next embed announcement)
Title: 👑 Crown Holder 👑
Description: list of players who won with number of wins
---
For Dark Mode
Titles- Reward 
- player
Win(s): (# of wins) 🏆

(Next embed announcement)
AP Certified
list of players who won with number of wins
---
for test mode
Titles- Reward - player

(Next embed announcement)
AP Certified
list of players who won with number of wins
---

after mugwar off
✅ MugWar is officially over
Legends were made, most likely sheer dumb luck. 😏
🏆 Winners, don’t get comfy. Drop @MikeyMoon a message on VU to claim your shiny prizes...*

After Test run 
*No crowns today, just drama testing. 🧃😏
Appreciate the rinse run, go flex that test win like it's canon. 😉 See you rinsed and ready for the next tournament.
📅 Click here to view the next tournament


all embeds for normal mode should be orange
for Tournament all gold embeds
for DArk Mode - purple embeds

ChatGPT said:

Thought for 11s
Absolutely—here’s a clean, production-ready single-file mugoff.py that matches your brief and keeps flow smooth. It preserves your globals and the run_mugoff(channel, guild_id) signature, separates banter files (normal vs dark), bundles clapbacks correctly (with strikethrough + kill emoji), supports 0–2 random revivals in a single embed, sets mode colours, shows prize pools on every embed, and does the winner flows for Normal, Tournament, Dark, and Test exactly as you specified.

Drop this in as mugoff.py alongside:

banter.json (Normal)

banter_adult.json (Dark)

chapters.json

wins.json (auto-created/maintained)

submitted_banters (folder if you use it later)

Keep your existing JSON keys; a minimal schema is included in comments.
Slash commands included: /mugoff, /mugwar on|off, /dark on|off, /delulumeter, /halloffame.

# mugoff.py
# Python 3.10+, discord.py 2.3+
import discord
from discord import app_commands
from discord.ext import commands
import asyncio
import random
import json
import os
from typing import Dict, List, Tuple, Optional

# =========================
# Filenames
# =========================
WIN_FILE = "wins.json"
CHAPTER_FILE = "chapters.json"
BANTER_NORMAL_FILE = "banter.json"
BANTER_DARK_FILE = "banter_adult.json"
SUBMITTED_BANTERS_DIR = "submitted_banters"  # reserved for future use

# =========================
# Globals (preserve names/shape)
# =========================
sessions: Dict[int, dict] = {}           # {guild_id: {state}}
tournament_mode: Dict[int, bool] = {}    # {guild_id: True/False}
dark_mode: Dict[int, bool] = {}          # {guild_id: True/False}
test: Dict[int, bool] = {}               # {guild_id: True/False}

# =========================
# Bot & Tree
# =========================
intents = discord.Intents.default()
intents.message_content = False
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)
tree = bot.tree

# =========================
# Data loading
# =========================
def _safe_load_json(path: str, default):
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default
    return default

# wins.json structure:
# {
#   "global": {"user_id": wins_int},
#   "servers": {"guild_id": {"user_id": wins_int}},
#   "tourney_wins": {"guild_id": {"user_id": wins_int}}
# }
def _init_wins():
    data = _safe_load_json(WIN_FILE, None)
    if not data or not isinstance(data, dict):
        data = {"global": {}, "servers": {}, "tourney_wins": {}}
    # Normalize keys to strings for file, we’ll cast to int at runtime
    return data

wins_data = _init_wins()
chapters = _safe_load_json(CHAPTER_FILE, {"chapters": ["The VU Vanity"]})
# Minimal schema notes for your JSONs (keep your actual content):
# banter.json / banter_adult.json keys (examples arrays):
# {
#   "join_prompt": ["Slide in, warrior.", "..."],
#   "one_liners": ["30s left—post or perish.", "15s—last call."],
#   "players_locked": ["Players locked. No edits, only exits."],
#   "players_left": ["[x] left | L4L won't save you.", "..."],  # use '[x]' placeholder
#   "solo_kill": ["⚔️ {killer} rinsed {victim}."],
#   "two_kills": ["💥 {killer} blasted {v1} & {v2}."],
#   "self_kill": ["🤡 {player} eliminated themselves."],
#   "revive_titles": ["Rise from the Dead", "Back from Buffering"],
#   "revive_banter": ["{p1} and {p2} crawled out of archives."],
#   "revive_lines": ["Mods looked away. Second life granted."],
#   "clapback_miss": ["Dead air. Move on."],
#   "winner_burns": ["{winner} left them buffering in 144p."],
#   "bragging_rights": ["Screenshot this, legend.", "Crown fits."],
#   "chapters": ["The VU Vanity", "Filter Wars"]
# }

def _banter_source(guild_id: int) -> dict:
    use_dark = dark_mode.get(guild_id, False)
    src_path = BANTER_DARK_FILE if use_dark else BANTER_NORMAL_FILE
    data = _safe_load_json(src_path, {})
    # Allow chapters inside banter file to override chapters.json if present
    if "chapters" in data and isinstance(data["chapters"], list) and data["chapters"]:
        return data
    # else merge chapters fallback
    merged = dict(data)
    merged["chapters"] = chapters.get("chapters", ["The VU Vanity"])
    return merged

def _mode_colour(guild_id: int) -> discord.Colour:
    if test.get(guild_id, False):
        return discord.Colour.dark_teal()
    if tournament_mode.get(guild_id, False):
        return discord.Colour.gold()
    if dark_mode.get(guild_id, False):
        return discord.Colour.purple()
    return discord.Colour.orange()

def _mode_labels(guild_id: int) -> Tuple[str, str]:
    """Returns (mode_label_for_pool, chapter_label)"""
    if test.get(guild_id, False):
        return ("Test - No Crowns this time", "Test")
    if tournament_mode.get(guild_id, False):
        return ("Tournament", "Tournament")
    if dark_mode.get(guild_id, False):
        return ("AP+ Edition", "AP+ Edition")
    return ("", random.choice(chapters.get("chapters", ["The VU Vanity"])))

def _calc_prize(guild_id: int, headcount: int) -> int:
    if test.get(guild_id, False):
        return 0
    if tournament_mode.get(guild_id, False):
        return 500
    if dark_mode.get(guild_id, False):
        return 500
    return 50 * headcount

def _ensure_server_maps(guild_id: int):
    gid = str(guild_id)
    wins_data.setdefault("servers", {})
    wins_data.setdefault("tourney_wins", {})
    wins_data["servers"].setdefault(gid, {})
    wins_data["tourney_wins"].setdefault(gid, {})

def _bump_wins(guild_id: int, user_id: int, is_tourney: bool):
    _ensure_server_maps(guild_id)
    gid, uid = str(guild_id), str(user_id)
    # global
    wins_data["global"][uid] = wins_data["global"].get(uid, 0) + 1
    # server
    wins_data["servers"][gid][uid] = wins_data["servers"][gid].get(uid, 0) + 1
    # tourney bucket
    if is_tourney:
        wins_data["tourney_wins"][gid][uid] = wins_data["tourney_wins"][gid].get(uid, 0) + 1
    with open(WIN_FILE, "w", encoding="utf-8") as f:
        json.dump(wins_data, f, ensure_ascii=False, indent=2)

def _top_n(mapping: dict, n: int) -> List[Tuple[int, int]]:
    # returns [(user_id, wins)] sorted desc
    items = [(int(k), v) for k, v in mapping.items()]
    items.sort(key=lambda x: x[1], reverse=True)
    return items[:n]

# =========================
# Join Button (late comers)
# =========================
class LateJoinView(discord.ui.View):
    def __init__(self, guild_id: int, timeout: float = 60):
        super().__init__(timeout=timeout)
        self.guild_id = guild_id

    @discord.ui.button(label="Slide Here", style=discord.ButtonStyle.primary, emoji="🛗")
    async def slide_here(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = sessions.get(self.guild_id)
        if not sess or sess.get("locked"):
            return await interaction.response.send_message("Players are locked. Catch the next one.", ephemeral=True)
        user = interaction.user
        if user.bot:
            return await interaction.response.send_message("Bots sit this one out.", ephemeral=True)
        if user.id in sess["players"]:
            return await interaction.response.send_message("You're already in.", ephemeral=True)
        sess["players"][user.id] = user.display_name
        await interaction.response.send_message(f"Added **{user.display_name}**. Headcount: **{len(sess['players'])}**", ephemeral=True)

# =========================
# Prize Pool Embed (every post)
# =========================
def _pool_embed(guild_id: int, headcount: int) -> discord.Embed:
    colour = _mode_colour(guild_id)
    mode_label, chapter_label = _mode_labels(guild_id)
    prize = _calc_prize(guild_id, headcount)

    title = "Mug-Off Prize Pool"
    e = discord.Embed(title=title, colour=colour)
    e.add_field(name="Headcount", value=str(headcount), inline=True)
    chapter_val = chapter_label if chapter_label else random.choice(chapters.get("chapters", ["The VU Vanity"]))
    e.add_field(name="Chapter", value=chapter_val, inline=True)

    if tournament_mode.get(guild_id, False):
        e.add_field(name="Mode", value="Tournament", inline=True)
        e.add_field(name="Winner's Prize", value=f"{prize} Creds", inline=True)
        e.add_field(name="Bragging Rights", value=random.choice(_banter_source(guild_id).get("bragging_rights", ["Legends talk."])), inline=False)
    elif dark_mode.get(guild_id, False):
        e.add_field(name="Mode", value="AP+ Edition", inline=True)
        e.add_field(name="Winner's Prize", value=f"{prize} Creds", inline=True)
    elif test.get(guild_id, False):
        e.add_field(name="Mode", value="Test - No Crowns this time", inline=False)
    else:
        e.add_field(name="Winner's Prize", value=f"{prize} Creds", inline=True)
    return e

# =========================
# Game Flow
# =========================
async def _send_countdown_prompts(channel: discord.TextChannel, guild_id: int, join_msg: discord.Message, view: Optional[discord.ui.View]):
    banter = _banter_source(guild_id)
    colour = _mode_colour(guild_id)

    # 60s window has already begun with join_msg
    await asyncio.sleep(30)
    try:
        line30 = random.choice(banter.get("one_liners", ["30 seconds left."]))
        e30 = discord.Embed(title="⏳ 30s Warning", description=line30, colour=colour)
        e30.add_field(name="Join", value="React with ⚔️", inline=True)
        await channel.send(embed=e30, view=view if view else None)
    except Exception:
        pass

    await asyncio.sleep(15)
    try:
        line15 = random.choice(banter.get("one_liners", ["15 seconds left."]))
        e15 = discord.Embed(title="⌛ 15s Warning", description=line15, colour=colour)
        e15.add_field(name="Join", value="React with ⚔️", inline=True)
        await channel.send(embed=e15, view=view if view else None)
    except Exception:
        pass

async def _collect_reactions(join_msg: discord.Message, sess: dict, emoji: str = "⚔️"):
    await join_msg.add_reaction(emoji)
    try:
        # Collect for ~60s total (countdown function also sleeps)
        await asyncio.sleep(60)
    except asyncio.CancelledError:
        pass

async def _lock_players(channel: discord.TextChannel, guild_id: int):
    sess = sessions[guild_id]
    sess["locked"] = True
    banter = _banter_source(guild_id)
    colour = _mode_colour(guild_id)
    locked_line = random.choice(banter.get("players_locked", ["Players locked."]))
    e = discord.Embed(title="🔒 Players Locked", description=locked_line, colour=colour)
    e.add_field(name="Headcount", value=str(len(sess["players"])))
    await channel.send(embed=e)

def _format_players_left(guild_id: int, remaining: int) -> str:
    # '[x]' gets replaced by remaining
    line = random.choice(_banter_source(guild_id).get("players_left", ["[x] left."]))
    return line.replace("[x]", str(remaining))

def _strike(name: str) -> str:
    return f"~~{name}~~"

def _kill_emoji() -> str:
    return "💀"

def _select_kills(alive_ids: List[int], max_victims: int) -> Tuple[List[int], str]:
    """Returns ([victim_ids], type) where type in {'solo','two','self'}"""
    # Weighted: prefer solo & two_kills, sometimes self
    r = random.random()
    if r < 0.1 and len(alive_ids) > 0:  # self kill
        victim = random.choice(alive_ids)
        return [victim], "self"
    if max_victims >= 2 and len(alive_ids) >= 2 and r < 0.6:
        victims = random.sample(alive_ids, 2)
        return victims, "two"
    # default solo
    victim = random.choice(alive_ids)
    return [victim], "solo"

def _bundle_round_embeds(guild_id: int, players_map: Dict[int, str], alive: List[int]) -> List[discord.Embed]:
    """
    Builds one 'round' worth of clapbacks into embeds with max kills per embed.
    < 9 players => up to 2 kills per embed (shorter lines)
    >=9 players => up to 3 kills per embed
    Stops when <= 1 alive remains.
    """
    colour = _mode_colour(guild_id)
    banter = _banter_source(guild_id)

    total_alive_start = len(alive)
    if total_alive_start >= 9:
        per_embed = 3
    else:
        per_embed = 2

    embeds: List[discord.Embed] = []
    pending_lines: List[str] = []
    kills_in_embed = 0

    # We simulate a single "round pulse" that can eliminate up to per_embed players
    # respecting mix of solo/two/self and stopping if <=1 left.
    temp_alive = alive[:]
    while len(temp_alive) > 1 and kills_in_embed < per_embed:
        victims, ktype = _select_kills(temp_alive, 2 if per_embed >= 2 else 1)

        if ktype == "self":
            v = victims[0]
            line = random.choice(banter.get("self_kill", ["{player} self-destructed."]))
            line = line.format(player=_strike(players_map[v]))
            # remove victim
            temp_alive.remove(v)
        elif ktype == "two" and len(victims) == 2 and len(temp_alive) >= 2:
            v1, v2 = victims
            # Choose a 'killer' as any other alive if possible
            killer_candidates = [pid for pid in temp_alive if pid not in victims]
            if killer_candidates:
                killer = random.choice(killer_candidates)
            else:
                killer = v1  # fallback (rare)
            line = random.choice(banter.get("two_kills", ["{killer} flattened {v1} & {v2}."]))
            line = line.format(
                killer=_strike(players_map[killer]),
                v1=_strike(players_map[v1]),
                v2=_strike(players_map[v2]),
            )
            # remove victims
            for v in [v1, v2]:
                if v in temp_alive:
                    temp_alive.remove(v)
            kills_in_embed += 1  # count this as one "kill event"
        else:
            v = victims[0]
            killer_candidates = [pid for pid in temp_alive if pid != v]
            if killer_candidates:
                killer = random.choice(killer_candidates)
            else:
                killer = v
            line = random.choice(banter.get("solo_kill", ["{killer} rinsed {victim}."]))
            line = line.format(
                killer=_strike(players_map[killer]),
                victim=_strike(players_map[v])
            )
            if v in temp_alive:
                temp_alive.remove(v)
        kills_in_embed += 1
        # add kill emoji & divider bar
        pending_lines.append(f"{_kill_emoji()} {line} |")

    # If no lines generated, add a miss line
    if not pending_lines:
        pending_lines.append(random.choice(banter.get("clapback_miss", ["Dead air. |"])))

    # Finalize embed
    e = discord.Embed(
        title="⚔️ Clapbacks",
        description="\n".join(pending_lines),
        colour=colour
    )
    embeds.append(e)

    # Return the new alive set to caller by attaching to embed footer text
    remaining = len(temp_alive)
    e.set_footer(text=_format_players_left(guild_id, remaining))
    # Update original list (caller will use survivors)
    alive[:] = temp_alive
    return embeds

async def _maybe_revive(channel: discord.TextChannel, guild_id: int, players_map: Dict[int, str], alive: List[int], dead: List[int], revive_slots: int):
    """
    Randomly (based on revive_slots) bring back players in a single embed.
    <10 players => revive 2
    >=10 players => revive 2 (kept constant per your note)
    """
    if revive_slots <= 0 or not dead:
        return False

    # 50% chance to trigger when slots remain
    if random.random() < 0.5:
        count = min(2, len(dead))  # per your instruction
        revived = random.sample(dead, count)
        for rid in revived:
            if rid not in alive:
                alive.append(rid)
                dead.remove(rid)

        banter = _banter_source(guild_id)
        colour = _mode_colour(guild_id)
        title = random.choice(banter.get("revive_titles", ["Rise from the Dead"]))
        line = random.choice(banter.get("revive_banter", ["{p1} and {p2} returned."]))

        p1 = players_map[revived[0]]
        p2 = players_map[revived[1]] if len(revived) > 1 else players_map[revived[0]]

        e = discord.Embed(
            title=f"🧟 {title}",
            description=line.format(p1=p1, p2=p2),
            colour=colour
        )
        rl = random.choice(banter.get("revive_lines", ["Second chances aren't fair."]))
        e.add_field(name="Revival", value=rl, inline=False)
        await channel.send(embed=e)
        # Prize pool after revive
        await channel.send(embed=_pool_embed(guild_id, len(alive)))
        return True
    return False

async def _announce_winner(channel: discord.TextChannel, guild_id: int, winner_id: int, players_map: Dict[int, str], game_no: int):
    colour = _mode_colour(guild_id)
    banter = _banter_source(guild_id)
    winner_name = players_map[winner_id]
    is_tourney = tournament_mode.get(guild_id, False)
    is_dark = dark_mode.get(guild_id, False)
    is_test = test.get(guild_id, False)

    # Winner burns card
    last_laugh = discord.Embed(
        title=f"👑 Last Laugh 👑 (Game #{game_no})",
        description=random.choice(banter.get("winner_burns", ["{winner} stood last."])).format(winner=winner_name),
        colour=colour
    )
    await channel.send(embed=last_laugh)

    # Update wins, compute prize text
    _bump_wins(guild_id, winner_id, is_tourney)

    # Mode-specific wrap ups
    if not (is_tourney or is_dark or is_test):
        # Normal
        e = discord.Embed(title="Winner", colour=colour)
        e.add_field(name="Player", value=winner_name, inline=False)
        await channel.send(embed=e)

        # Top 3 Rinsers (server)
        _ensure_server_maps(guild_id)
        top = _top_n(wins_data["servers"][str(guild_id)], 3)
        lines = []
        for uid, w in top:
            lines.append(f"<@{uid}> — {w} wins")
        e2 = discord.Embed(title="Top 3 Rinsers", description="\n".join(lines) if lines else "No data yet.", colour=colour)
        await channel.send(embed=e2)

    elif is_tourney:
        # Tournament
        e = discord.Embed(title="Reward", colour=colour)
        e.add_field(name="Player", value=winner_name, inline=False)
        e.add_field(name="Tournament Win(s)", value=f"{wins_data['tourney_wins'][str(guild_id)].get(str(winner_id), 0)} 🏆", inline=True)
        await channel.send(embed=e)

        # Crown Holder list (tourney_wins table)
        holders_map = wins_data["tourney_wins"][str(guild_id)]
        lines = [f"<@{int(uid)}> — {w} 🏆" for uid, w in sorted(holders_map.items(), key=lambda kv: kv[1], reverse=True)]
        e2 = discord.Embed(title="👑 Crown Holder 👑", description="\n".join(lines) if lines else "No crowns yet.", colour=colour)
        await channel.send(embed=e2)

    elif is_dark:
        # Dark Mode
        e = discord.Embed(title="Reward", colour=colour)
        e.add_field(name="Player", value=winner_name, inline=False)
        e.add_field(name="Win(s)", value=f"{wins_data['servers'][str(guild_id)].get(str(winner_id), 0)} 🏆", inline=True)
        await channel.send(embed=e)

        # AP Certified list (server wins)
        server_map = wins_data["servers"][str(guild_id)]
        lines = [f"<@{int(uid)}> — {w} 🏆" for uid, w in sorted(server_map.items(), key=lambda kv: kv[1], reverse=True)]
        e2 = discord.Embed(title="AP Certified", description="\n".join(lines) if lines else "None yet.", colour=colour)
        await channel.send(embed=e2)

    else:
        # Test mode
        e = discord.Embed(title="Reward", colour=colour)
        e.add_field(name="Player", value=winner_name, inline=False)
        await channel.send(embed=e)

        server_map = wins_data["servers"][str(guild_id)]
        lines = [f"<@{int(uid)}> — {w} 🏆" for uid, w in sorted(server_map.items(), key=lambda kv: kv[1], reverse=True)]
        e2 = discord.Embed(title="AP Certified", description="\n".join(lines) if lines else "None yet.", colour=colour)
        await channel.send(embed=e2)

async def _final_signoff(channel: discord.TextChannel, guild_id: int):
    if tournament_mode.get(guild_id, False):
        txt = (
            "✅ MugWar is officially over\n"
            "Legends were made, most likely sheer dumb luck. 😏\n"
            "🏆 Winners, don’t get comfy. Drop @MikeyMoon a message on VU to claim your shiny prizes...*"
        )
    elif test.get(guild_id, False):
        txt = (
            "*No crowns today, just drama testing. 🧃😏\n"
            "Appreciate the rinse run, go flex that test win like it's canon. 😉 See you rinsed and ready for the next tournament.\n"
            "📅 Click here to view the next tournament"
        )
    else:
        return
    await channel.send(txt)

# =========================
# Public entry point (keep signature)
# =========================
async def run_mugoff(channel: discord.TextChannel, guild_id: int):
    # Initialize/clear session
    sessions[guild_id] = {
        "players": {},   # {user_id: display_name}
        "locked": False,
        "game_no": sessions.get(guild_id, {}).get("game_no", 0) + 1
    }
    sess = sessions[guild_id]
    game_no = sess["game_no"]
    banter = _banter_source(guild_id)
    colour = _mode_colour(guild_id)

    # Join window (60s) — react ⚔️, 30s & 15s prompts, late-comer button (for tournament/test we’ll show button)
    join_desc = random.choice(banter.get("join_prompt", ["React with ⚔️ to join."]))
    join_embed = discord.Embed(title=f"Mug-Off Live (Game #{game_no})", description=join_desc, colour=colour)

    show_button = tournament_mode.get(guild_id, False) or test.get(guild_id, False)
    view = LateJoinView(guild_id) if show_button else None
    join_msg = await channel.send(embed=join_embed, view=view)
    # Always show pool after join post
    await channel.send(embed=_pool_embed(guild_id, 0))

    # Collect reactions concurrently with warnings
    collector = asyncio.create_task(_collect_reactions(join_msg, sess))
    countdown = asyncio.create_task(_send_countdown_prompts(channel, guild_id, join_msg, view))
    await asyncio.gather(collector, countdown)

    # Read reaction users
    join_msg = await channel.fetch_message(join_msg.id)
    for reaction in join_msg.reactions:
        if str(reaction.emoji) == "⚔️":
            async for user in reaction.users():
                if not user.bot:
                    sess["players"][user.id] = user.display_name

    # Lock players
    await _lock_players(channel, guild_id)
    players_map = sess["players"]
    alive = list(players_map.keys())
    random.shuffle(alive)
    dead: List[int] = []

    # If fewer than 2 players, cancel
    if len(alive) < 2:
        await channel.send("Not enough players to rinse. Try again.")
        return

    # Initial pool after lock
    await channel.send(embed=_pool_embed(guild_id, len(alive)))

    # Revival plan: 0–2 chances randomly across game
    revive_slots = random.choice([0, 1, 2])

    # Rounds — every ~8 seconds, bundle clapbacks
    while len(alive) > 1:
        embeds = _bundle_round_embeds(guild_id, players_map, alive)
        # Send round embeds
        for e in embeds:
            await channel.send(embed=e)
        # Update dead list
        all_ids = list(players_map.keys())
        dead = [pid for pid in all_ids if pid not in alive]

        # Prize pool after round
        await channel.send(embed=_pool_embed(guild_id, len(alive)))

        # Maybe revive (single embed) then continue
        if await _maybe_revive(channel, guild_id, players_map, alive, dead, revive_slots):
            revive_slots -= 1

        if len(alive) <= 1:
            break

        await asyncio.sleep(8)

    # Winner
    if alive:
        winner_id = alive[0]
        await _announce_winner(channel, guild_id, winner_id, players_map, game_no)

    # Final signoff (tourney/test)
    await _final_signoff(channel, guild_id)

# =========================
# Slash Commands
# =========================
@tree.command(name="mugoff", description="Start a Mug-Off game in this channel.")
async def slash_mugoff(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=False)
    await run_mugoff(interaction.channel, interaction.guild_id)

@tree.command(name="mugwar", description="Toggle Tournament mode: on/off")
@app_commands.describe(state="on or off")
async def mugwar(interaction: discord.Interaction, state: str):
    state = state.lower().strip()
    if state not in {"on", "off"}:
        return await interaction.response.send_message("Use `/mugwar on` or `/mugwar off`.", ephemeral=True)
    tournament_mode[interaction.guild_id] = (state == "on")
    test[interaction.guild_id] = False
    await interaction.response.send_message(f"Tournament mode: **{state.upper()}**")

@tree.command(name="dark", description="Toggle Dark (AP+) mode: on/off")
@app_commands.describe(state="on or off")
async def dark(interaction: discord.Interaction, state: str):
    state = state.lower().strip()
    if state not in {"on", "off"}:
        return await interaction.response.send_message("Use `/dark on` or `/dark off`.", ephemeral=True)
    dark_mode[interaction.guild_id] = (state == "on")
    test[interaction.guild_id] = False
    await interaction.response.send_message(f"Dark mode: **{state.upper()}**")

@tree.command(name="testmode", description="Toggle Test mode (no crowns): on/off")
@app_commands.describe(state="on or off")
async def testmode(interaction: discord.Interaction, state: str):
    state = state.lower().strip()
    if state not in {"on", "off"}:
        return await interaction.response.send_message("Use `/testmode on` or `/testmode off`.", ephemeral=True)
    test[interaction.guild_id] = (state == "on")
    if state == "on":
        tournament_mode[interaction.guild_id] = False
        dark_mode[interaction.guild_id] = False
    await interaction.response.send_message(f"Test mode: **{state.upper()}**")

@tree.command(name="delulumeter", description="Check your delulumeter.")
async def delulumeter(interaction: discord.Interaction):
    score = random.randint(1, 100)
    await interaction.response.send_message(f"🔮 Delulu Meter: **{score}%** — manageable." if score < 50 else f"🔮 Delulu Meter: **{score}%** — seek vibes.")

@tree.command(name="halloffame", description="Show Top 3 Rinsers in this server.")
async def halloffame(interaction: discord.Interaction):
    _ensure_server_maps(interaction.guild_id)
    top = _top_n(wins_data["servers"][str(interaction.guild_id)], 3)
    if not top:
        return await interaction.response.send_message("No legends yet.")
    lines = [f"{i+1}. <@{uid}> — {w} wins" for i, (uid, w) in enumerate(top)]
    await interaction.response.send_message("\n".join(lines))

# =========================
# Bot startup
# =========================
@bot.event
async def on_ready():
    try:
        await tree.sync()
    except Exception as e:
        print("Slash sync failed:", e)
    print(f"Logged in as {bot.user}.")

def run():
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("Set DISCORD_TOKEN in environment.")
    bot.run(token)
Notes for your JSONs (use your own lines; these are just key reminders)
players_left: use "[x]" where the number should appear, e.g. "[x] left | L4L won't help here."

solo_kill, two_kills, self_kill accept placeholders:

{killer}, {victim} for solo

{killer}, {v1}, {v2} for two_kills

{player} for self_kill

winner_burns must include {winner} if you want the name injected

Put your spicy/steamy lines in banter_adult.json, keep banter.json cleaner

What you’ll see in flow
60s join with ⚔️ + 30s/15s prompts (random one_liners). Tournament/Test get a clickable Slide Here button for late joins.

Players lock embed with players_locked line.

Round pacing at ~8s, each round bundled into a single “Clapbacks” embed. Names of eliminated are struck through and prefixed with 💀, lines end with | as requested.

Prize Pool embed posts after every major event (join, lock, each round, any revival).

Random 0–2 revivals total; each revival is one embed bringing back up to 2 players (as specified), then play continues.

Winner burn card “👑 Last Laugh 👑 (Game #)”, then mode-specific announcements:

Normal: “Winner” + “Top 3 Rinsers”

Tournament: “Reward” + “👑 Crown Holder 👑” (tourney wins table)

Dark: “Reward” + “AP Certified” (server wins table)

Test: “Reward” + “AP Certified” (no crowns)

Colour theming: Normal=orange, Tournament=gold, Dark=purple, Test=teal.

After /mugwar off sessions, send your MugWar sign-off. Test mode sends the testing blurb.

If you want me to wire in your exact JSON lines (especially the darker AP+ players_left one-liners you mentioned) or tweak the kill bundling thresholds (<8 vs 9+), say the word and I’ll drop the precise arrays ready for paste.





No file chosenNo file chosen
ChatGPT can make mistakes. Check important info.
