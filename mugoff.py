# mugoff.py
import discord
from discord import app_commands
from discord.ext import commands
import asyncio
import random
import json
import os
import re

# ==============================
# Config / Files
# ==============================
TOKEN = os.getenv("DISCORD_TOKEN")
WIN_FILE = "wins.json"
CHAPTER_FILE = "chapters.json"
BANTER_NORMAL = "banter.json"
BANTER_DARK = "banter_adult.json"
SUBMITTED_BANTERS = "submitted_banters.json"

JOIN_DURATION = 60  # seconds

# ==============================
# Bot / Intents
# ==============================
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)

# ==============================
# Global State (keep names/keys)
# ==============================
sessions = {}           # per-guild game session
tournament_mode = {}    # {guild_id: {"active": bool, "game_numbers": int}}
dark_mode = {}          # {guild_id: bool}
test = {}               # {guild_id: bool}
test_style = {}         # {guild_id: "normal" | "tournament" | "dark"}
test_games = {}  # {guild_id: int} — counts Mug-Off games while Test mode is ON


# ==============================
# Persistent Credits / Wins
# ==============================
if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r", encoding="utf-8") as f:
        user_credits = json.load(f)
    # migrate old flat format if needed
    if isinstance(user_credits, dict) and user_credits and all(isinstance(k, str) and k.isdigit() for k in user_credits.keys()):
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

def get_server_credits(guild_id: str):
    return user_credits.setdefault("servers", {}).setdefault(str(guild_id), {})

def get_global_credits():
    return user_credits.setdefault("global", {})

# ---- per-mode wins (kept separate) ----
def get_tourney_wins(guild_id=None):
    tw = user_credits.setdefault("tourney_wins", {})
    if guild_id is None:
        return tw
    return tw.setdefault(str(guild_id), {})

def add_tourney_win(user_id: int, guild_id: str):
    wins = get_tourney_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_ap_wins(guild_id=None):
    ap = user_credits.setdefault("ap_wins", {})
    if guild_id is None:
        return ap
    return ap.setdefault(str(guild_id), {})

def add_ap_win(user_id: int, guild_id: str):
    wins = get_ap_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_normal_wins(guild_id=None):
    nw = user_credits.setdefault("normal_wins", {})
    if guild_id is None:
        return nw
    return nw.setdefault(str(guild_id), {})

def add_normal_win(user_id: int, guild_id: str):
    wins = get_normal_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

def get_test_wins(guild_id=None):
    tw = user_credits.setdefault("test_wins", {})
    if guild_id is None:
        return tw
    return tw.setdefault(str(guild_id), {})

def add_test_win(user_id: int, guild_id: str):
    wins = get_test_wins(guild_id)
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1
    save_credits()

# ==============================
# Chapters
# ==============================
if os.path.exists(CHAPTER_FILE):
    with open(CHAPTER_FILE, "r", encoding="utf-8") as f:
        chapter_data = json.load(f)
else:
    chapter_data = {}
normal_chapters = chapter_data.get("normal_chapters", ["The VU Vanity"])  # Prize Pool only
tournament_chapters = chapter_data.get("tournament_chapters", ["MugWar Circuit"])

# ==============================
# Banter (from file only)
# ==============================
def get_banter_source(guild_id: str):
    # In Test mode, the style can force which banter file we use
    if test.get(guild_id, False):
        style = test_style.get(guild_id, "normal")
        use_dark = (style == "dark")
    else:
        use_dark = dark_mode.get(guild_id, False)

    path = BANTER_DARK if use_dark else BANTER_NORMAL
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
        return data if isinstance(data, dict) else {}


# ==============================
# Small helpers (keep names)
# ==============================
def mode_colour(guild_id: str):
    if test.get(guild_id, False):
        style = test_style.get(guild_id, "normal")
        if style == "tournament":
            return discord.Color.gold()
        if style == "dark":
            return discord.Color.purple()
        return discord.Color.greyple()
    if tournament_mode.get(guild_id, {}).get("active", False):
        return discord.Color.gold()
    if dark_mode.get(guild_id, False):
        return discord.Color.purple()
    return discord.Color.orange()

def prize_for_mode(guild_id: str, start_count: int):
    if test.get(guild_id, False):
        return "1000 thank yous 😂"
    if tournament_mode.get(guild_id, {}).get("active", False):
        return "500"
    if dark_mode.get(guild_id, False):
        return "500"
    return str(50 * max(0, start_count))

def current_chapter(guild_id: str):
    if test.get(guild_id, False):
        return "Test – No Crowns this time"
    if tournament_mode.get(guild_id, {}).get("active", False):
        return random.choice(tournament_chapters) if tournament_chapters else "Tournament"
    if dark_mode.get(guild_id, False):
        return "AP+ Edition"
    return random.choice(normal_chapters) if normal_chapters else "The VU Vanity"

def add_pool_fields(embed: discord.Embed, guild_id: str, headcount: int):
    # ONLY for Prize Pool card
    embed.add_field(name="Headcount", value=str(headcount), inline=False)
    embed.add_field(name="Chapter", value=current_chapter(guild_id), inline=False)
    embed.add_field(name="Winner's Prize", value=prize_for_mode(guild_id, headcount), inline=False)
    if tournament_mode.get(guild_id, {}).get("active", False):
        brags = sessions[guild_id]["banter"].get("bragging_rights", [])
        if brags:
            embed.add_field(name="Bragging Rights", value=random.choice(brags), inline=False)

def safe_name(name: str):
    n = (name or "").strip()
    return n if n else "Someone"

# --- stable name resolution / formatting / placeholder fill ---
def name_from_cache(channel, guild_id: str, uid: int, fallback_name: str = None):
    member = channel.guild.get_member(int(uid)) if channel and channel.guild else None
    if member and getattr(member, "display_name", None):
        return member.display_name
    cache = sessions.get(guild_id, {}).get("name_cache", {})
    if cache.get(str(uid)):
        return cache[str(uid)]
    if fallback_name:
        return fallback_name
    return "Someone"

def fmt(emoji: str, body: str) -> str:
    body = body.strip()
    if body.endswith("|"):
        body = body[:-1].rstrip()
    return f"{emoji} | {body}"

def fill(text: str, **kw) -> str:
    repl = {
        "killer": kw.get("killer", "Someone"),
        "victim": kw.get("victim", "Someone"),
        "victim1": kw.get("victim1", kw.get("victim", "Someone")),
        "victim2": kw.get("victim2", kw.get("victim", "Someone")),
        "player": kw.get("player", "Someone"),
        "name":   kw.get("player", "Someone"),
        "a":      kw.get("a", kw.get("player", "Someone")),
        "b":      kw.get("b", kw.get("player", "Someone")),
    }
    for k, v in repl.items():
        text = text.replace(f"[{k}]", v)
    return re.sub(r"\[[^\[\]]+\]", "Someone", text)

# ==============================
# Ready + Sync
# ==============================
async def _sync_all():
    try:
        for g in bot.guilds:
            await bot.tree.sync(guild=g)
        await bot.tree.sync()
        print(f"✅ Commands synced for {len(bot.guilds)} guild(s).")
    except Exception as e:
        print(f"❌ Failed to sync commands: {e}")

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user}")
    await _sync_all()

@bot.event
async def on_guild_join(guild: discord.Guild):
    try:
        await bot.tree.sync(guild=guild)
        print(f"🔁 Synced commands to new guild: {guild.id}")
    except Exception as e:
        print(f"❌ Sync on join failed for {guild.id}: {e}")

# ==============================
# JOIN WINDOW
# ==============================
async def collect_reactions(interaction: discord.Interaction, join_message: discord.Message, guild_id: str):
    guild_id = str(guild_id)
    banter = sessions[guild_id]["banter"]
    one_liners = banter.get("one_liners", [])
    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION
    warned_30 = False
    warned_15 = False

    game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})" if tournament_mode.get(guild_id, {}).get("active", False) else ""

    teasers = random.sample(one_liners, k=min(2, len(one_liners))) or ["Slide fast.", "Last call."]
    while discord.utils.utcnow().timestamp() < end_time:
        remaining = int(end_time - discord.utils.utcnow().timestamp())

        def check(r, u):
            return (
                r.message.id == join_message.id and str(r.emoji) == "⚔️" and not u.bot and
                str(r.message.guild.id) == guild_id
            )
        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=2, check=check)
            sessions[guild_id].setdefault("players", [])
            disp = safe_name(getattr(user, "display_name", None) or getattr(user, "name", None))
            if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                sessions[guild_id]["players"].append((user.id, disp))
                sessions[guild_id].setdefault("name_cache", {})[str(user.id)] = disp  # cache
        except asyncio.TimeoutError:
            pass

        if not warned_30 and 15 < remaining <= 30 and len(sessions[guild_id]["players"]) >= 2:
            warned_30 = True
            jump_url = join_message.jump_url
            desc = f"{teasers[0]}\n\n⬇️ **Slide in here:**\n{jump_url}"
            embed = discord.Embed(title=f"⏱ 30 Seconds Left!{game_text}", description=desc, color=discord.Color.orange())
            await interaction.channel.send(embed=embed)

        if not warned_15 and remaining <= 15 and len(sessions[guild_id]["players"]) >= 2:
            warned_15 = True
            jump_url = join_message.jump_url
            desc = f"{teasers[-1]}\n\n⬇️ **Slide in here:**\n{jump_url}"
            embed = discord.Embed(title=f"⏱ 15 Seconds Remaining!{game_text}", description=desc, color=discord.Color.red())
            await interaction.channel.send(embed=embed)

        # --- Final verify: refetch reaction users to avoid missed events ---
        MIN_PLAYERS = sessions.get(guild_id, {}).get("min_players", 3)
    
        try:
            msg = await interaction.channel.fetch_message(join_message.id)
            users = []
            for r in msg.reactions:
                if str(r.emoji) == "⚔️":
                    try:
                        users = await r.users().flatten()  # discord.py <2.3 style
                    except AttributeError:
                        users = [u async for u in r.users()]  # discord.py 2.x style
                    break
    
            # merge into sessions list (non-bots, unique by id)
            sessions[guild_id].setdefault("players", [])
            seen = {uid for uid, _ in sessions[guild_id]["players"]}
            for u in users:
                if getattr(u, "bot", False):
                    continue
                if u.id not in seen:
                    disp = safe_name(getattr(u, "display_name", None) or getattr(u, "name", None))
                    sessions[guild_id]["players"].append((u.id, disp))
                    sessions[guild_id].setdefault("name_cache", {})[str(u.id)] = disp
                    seen.add(u.id)
        except Exception as e:
            print(f"[join verify fallback] {e}")
    
        headcount = len(sessions[guild_id]["players"])
        if headcount < MIN_PLAYERS:
            embed = discord.Embed(
                title="🪞 Not Enough Mugs to Rinse",
                description="You can’t have a mug-off with just one poser. Grab a few more delulus first.",
                color=discord.Color.greyple()
            )
            await interaction.channel.send(embed=embed)
            sessions[guild_id]["running"] = False
            return

    locked = random.choice(banter.get("players_locked", ["Roster locked. [player] made it."]))
    random_player = safe_name(random.choice(sessions[guild_id]["players"])[1])
    locked = locked.replace("[player]", f"**{random_player}**")
    await interaction.channel.send(f"{locked} {game_text}")

    await asyncio.sleep(5)

    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()
    for uid, nm in sessions[guild_id]["original_players"]:
        sessions[guild_id].setdefault("name_cache", {})[str(uid)] = safe_name(nm)

    try:
        await run_mugoff(interaction.channel, guild_id)
    except Exception as e:
        await interaction.channel.send(f"❌ Mug-Off crashed: `{e}`")
        sessions[guild_id]["running"] = False

# ==============================
# GAME LOOP
# ==============================
async def run_mugoff(channel: discord.TextChannel, guild_id: str):
    guild_id = str(guild_id)
    banter = sessions[guild_id]["banter"]
    # ---------- GAME NUMBER (Test & Tourney) ----------
    # (We already bump tourney number in /mugoff; if you prefer here, uncomment.)
    if test.get(guild_id, False):
        # ensure counter exists and bump
        global test_games
        test_games[guild_id] = test_games.get(guild_id, 0) + 1
        
    headcount = len(sessions[guild_id]["players"])  # initial count
    initial_player_count = headcount

    # Prize Pool (the ONLY embed with fields)
    pool_embed = discord.Embed(
        title="💰 Mug-Off Prize Pool 💰",
        description="Let the rinsing begin.",
        color=mode_colour(guild_id)
    )
    add_pool_fields(pool_embed, guild_id, headcount)
    await channel.send(embed=pool_embed)

    # Pools (shuffle and recycle)
    def pool(key):
        lst = banter.get(key, [])[:]
        random.shuffle(lst)
        return lst

    miss_pool = pool("clapback_miss")
    revive_pool = pool("revive_banter")
    solo_pool = pool("solo_kills")
    one_kill_pool = pool("one_kill")
    two_kills_pool = pool("two_kills")
    self_kill_pool = pool("self_kill")
    players_left_lines = banter.get("players_left", ["[x] left | One by one..."])

    # Revival control & triggers
    max_revives = random.choice([0, 1, 2])
    sessions[guild_id]["revivals_used"] = 0
    sessions[guild_id]["round_num"] = 0
    clapback_count = 0
    total_kills = 0
    test_triggers = {2, 4} if test.get(guild_id, False) else set()
    small_game = 5 < initial_player_count < 8
    kill_triggers = {5, 9} if small_game else set()

    while len(sessions[guild_id]["players"]) > 1:
        clapback_count += 1
        lines = []
        eliminations_this_embed = 0
        players_now = len(sessions[guild_id]["players"])

        # pacing
        await asyncio.sleep(8)

        clapbacks_this_round = random.randint(2, 3) if players_now >= 9 else random.randint(1, 3)

        for _ in range(clapbacks_this_round):
            if len(sessions[guild_id]["players"]) <= 1:
                break
            if eliminations_this_embed >= 3:
                break

            roll = random.randint(0, 10)

            # Clapback Miss (JSON: [player])
            if roll == 0 and len(sessions[guild_id]["players"]) > 0:
                if not miss_pool: miss_pool = pool("clapback_miss")
                target = random.choice(sessions[guild_id]["players"])
                tname = name_from_cache(channel, guild_id, target[0], target[1])
                raw = random.choice(miss_pool)
                line = fill(raw, player=tname, name=tname)
                if line.strip():
                    lines.append(fmt("🤡", line))
                continue

            # Self Kill (JSON: [player])
            if roll == 1 and len(sessions[guild_id]["players"]) >= 2:
                if not self_kill_pool: self_kill_pool = pool("self_kill")
                victim = random.choice(sessions[guild_id]["players"])
                vname = name_from_cache(channel, guild_id, victim[0], victim[1])

                role = sessions[guild_id].get("revived_roles", {}).get(victim[0])
                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(fmt("👻", f"{vname} ghosted the mug with **Spectral Camouflage**!"))
                    continue
                if role == "delulu_shield":
                    remaining = sessions[guild_id].get("immunity_rounds", {}).get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(fmt("🛡️", f"{vname} dodged the mug with **Delulu Shield**!"))
                        continue

                raw = random.choice(self_kill_pool)
                out_line = fill(raw, player=f"~~{vname}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                total_kills += 1
                if out_line.strip():
                    lines.append(fmt("🔪", out_line))
                continue

            # Two Kills (JSON: [killer] [victim1] [victim2])
            if 2 <= roll <= 4 and len(sessions[guild_id]["players"]) >= 3:
                killer = random.choice(sessions[guild_id]["players"])
                others = [p for p in sessions[guild_id]["players"] if p != killer]
                victims = random.sample(others, 2)
                kname = name_from_cache(channel, guild_id, killer[0], killer[1])
                v1 = name_from_cache(channel, guild_id, victims[0][0], victims[0][1])
                v2 = name_from_cache(channel, guild_id, victims[1][0], victims[1][1])
                if not two_kills_pool: two_kills_pool = pool("two_kills")
                raw = random.choice(two_kills_pool)
                line = fill(
                    raw,
                    killer=f"**{kname}**",
                    victim1=f"~~{v1}~~",
                    victim2=f"~~{v2}~~",
                    victim=f"~~{v1}~~"
                )
                for v in victims:
                    sessions[guild_id]["players"].remove(v)
                    sessions[guild_id]["ranks"].insert(0, v)
                eliminations_this_embed += 2
                total_kills += 2
                if line.strip():
                    lines.append(fmt("💀🪦", line))
                continue

            # One Kill (JSON: [killer] [victim])
            if 5 <= roll <= 6 and len(sessions[guild_id]["players"]) >= 2:
                killer = random.choice(sessions[guild_id]["players"])
                candidates = [p for p in sessions[guild_id]["players"] if p != killer]
                victim = random.choice(candidates)
                kname = name_from_cache(channel, guild_id, killer[0], killer[1])
                vname = name_from_cache(channel, guild_id, victim[0], victim[1])

                role = sessions[guild_id].get("revived_roles", {}).get(victim[0])
                if role == "delulu_shield":
                    remaining = sessions[guild_id].get("immunity_rounds", {}).get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(fmt("🛡️", f"{vname} dodged the mug with **Delulu Shield**!"))
                        continue
                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(fmt("👻", f"{vname} ghosted the mug with **Spectral Camouflage**!"))
                    continue

                if not one_kill_pool: one_kill_pool = pool("one_kill")
                raw = random.choice(one_kill_pool)
                out_line = fill(
                    raw,
                    killer=f"**{kname}**",
                    victim=f"~~{vname}~~",
                    victim1=f"~~{vname}~~"
                )
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                total_kills += 1
                if out_line.strip():
                    lines.append(fmt("☠️", out_line))
                continue

            # --- Solo Kill Fallback (JSON schema: [killer] / [victim]) ---
            if len(sessions[guild_id]["players"]) > 1:
                if not solo_pool:
                    solo_pool = pool("solo_kills")
            
                # choose victim and a killer that's not the victim
                victim = random.choice(sessions[guild_id]["players"])
                remaining = [p for p in sessions[guild_id]["players"] if p != victim]
                killer = random.choice(remaining)
            
                kname = name_from_cache(channel, guild_id, killer[0], killer[1])
                vname = name_from_cache(channel, guild_id, victim[0], victim[1])
            
                raw = random.choice(solo_pool)
                out_line = fill(
                    raw,
                    killer=f"**{kname}**",
                    victim=f"~~{vname}~~",
                    player=f"~~{vname}~~"   # in case some lines still use [player]
                )
            
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                total_kills += 1
            
                if out_line.strip():
                    lines.append(fmt("☠️", out_line))


        # --- Revival triggers (deterministic) ---
        revival_possible = len(sessions[guild_id]["ranks"]) >= 2 and sessions[guild_id]["revivals_used"] < max_revives
        should_revive = False
        if revival_possible and clapback_count in test_triggers:
            should_revive = True
        if revival_possible and total_kills in kill_triggers:
            should_revive = True

        if should_revive:
            if not revive_pool:
                revive_pool = pool("revive_banter")
            a = sessions[guild_id]["ranks"].pop(0)
            b = sessions[guild_id]["ranks"].pop(0)
            sessions[guild_id]["players"].append(a)
            sessions[guild_id]["players"].append(b)
            sessions[guild_id]["revivals_used"] += 1

            an = name_from_cache(channel, guild_id, a[0], a[1])
            bn = name_from_cache(channel, guild_id, b[0], b[1])
            raw = random.choice(revive_pool)
            rline = fill(raw, player=f"**{an}** & **{bn}**", a=f"**{an}**", b=f"**{bn}**")
            rev_embed = discord.Embed(
                title="🧟 Rise from the Dead",
                description=rline,
                color=mode_colour(guild_id)
            )
            await channel.send(embed=rev_embed)

        # Send clapback bundle (no prize fields)
        if lines:
            left_line = random.choice(players_left_lines).replace("[x]", str(len(sessions[guild_id]["players"])))
            lines.append(f"\n\n*{left_line}*")  # add extra space before players-left

            # normalize to EMOJI | text & sanitize any leftover brackets
            formatted = []
            for l in lines:
                l = l.rstrip().rstrip("|").strip()
                if " " in l:
                    emoji, rest = l.split(" ", 1)
                else:
                    emoji, rest = "•", l
                rest = re.sub(r"\[[^\[\]]+\]", "Someone", rest)
                formatted.append(fmt(emoji, rest))

            desc = "\n".join(formatted) if formatted else "—"
            embed = discord.Embed(
                title=f"⚔️ Clapback {clapback_count}",
                description=desc,
                color=mode_colour(guild_id)
            )
            await channel.send(embed=embed)

        sessions[guild_id]["round_num"] += 1

    # Winner stage
    champ = sessions[guild_id]["players"][0]
    winner_name = name_from_cache(channel, guild_id, champ[0], champ[1])
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_no = tournament_mode[guild_id]["game_numbers"]
        game_text = f" (Game {game_no})"
    elif test.get(guild_id, False):
        game_no = test_games.get(guild_id, 1)
        game_text = f" (Game {game_no})"
    else:
        game_text = ""

    burn = random.choice(banter.get("winner_burns", ["[player] wins by pure sauce."]))
    burn = fill(burn, player=winner_name)
    last_laugh = discord.Embed(
        title=f"👑 Last Laugh 👑{game_text}",
        description=burn,
        color=mode_colour(guild_id)
    )
    await channel.send(embed=last_laugh)

    member = discord.utils.get(channel.guild.members, id=int(champ[0]))
    champ_mention = member.mention if member else winner_name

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

    if total_prize > 0:
        get_global_credits()[str(champ[0])] = get_global_credits().get(str(champ[0]), 0) + total_prize
        get_server_credits(guild_id)[str(champ[0])] = get_server_credits(guild_id).get(str(champ[0]), 0) + total_prize
        save_credits()

    await announce_winner(channel, champ_mention, total_prize, guild_id, champ)

    sessions.pop(guild_id, None)

# ==============================
# Winner Announce (exact per mode)
# ==============================
async def announce_winner(channel: discord.TextChannel, champ_mention: str, total_prize: int, guild_id: str, champ: tuple):
    gid = str(guild_id)
    is_tourney = tournament_mode.get(gid, {}).get("active", False)
    is_dark = dark_mode.get(gid, False)
    is_test = test.get(gid, False)

    extra_line = ""
    if is_tourney:
        tourney_wins = get_tourney_wins(gid)
        wins = tourney_wins.get(str(champ[0]), 0)
        extra_line = f"\n**Tournament Wins:** {wins} 🏆"
    elif is_dark:
        ap_wins = get_ap_wins(gid)
        wins = ap_wins.get(str(champ[0]), 0)
        extra_line = f"\n**AP Wins:** {wins} 🏆"
    elif is_test:
        tw = get_test_wins(gid)
        wins = tw.get(str(champ[0]), 0)
        extra_line = f"\n**Test Wins:** {wins} 🧪"
    else:
        nw = get_normal_wins(gid)
        wins = nw.get(str(champ[0]), 0)
        extra_line = f"\n**Normal Wins:** {wins} 🏆"

    await channel.send(embed=discord.Embed(
        title="💪 __WINNER!__",
        description=f"{champ_mention} 🎉\n\n**Reward:** {total_prize} 🪙{extra_line}",
        color=mode_colour(gid)
    ))

    if is_tourney:
        crown_data = get_tourney_wins(gid)
        crown_lines = []
        for player_id, wins in sorted(crown_data.items(), key=lambda x: x[1], reverse=True):
            if wins > 0:
                member = channel.guild.get_member(int(player_id))
                name = member.display_name if member else f"Player {player_id}"
                crown_lines.append(f"**{name}** - {wins} win{'s' if wins > 1 else ''}")
        if crown_lines:
            await channel.send(embed=discord.Embed(
                title="👑 Crown Holder 👑",
                description="\n".join(crown_lines),
                color=discord.Color.gold()
            ))

    if is_dark:
        crown_data = get_ap_wins(gid)
        crown_lines = []
        for player_id, wins in sorted(crown_data.items(), key=lambda x: x[1], reverse=True):
            if wins > 0:
                member = channel.guild.get_member(int(player_id))
                name = member.display_name if member else f"Player {player_id}"
                crown_lines.append(f"**{name}** - {wins} win{'s' if wins > 1 else ''}")
        if crown_lines:
            await channel.send(embed=discord.Embed(
                title="👑 APCrown Holder 👑",
                description="\n".join(crown_lines),
                color=discord.Color.purple()
            ))

    # Normal mode still shows Top Rinsers (per game)
    if not is_tourney and not is_dark and not is_test:
        top_rinsers = sessions.get(gid, {}).get("ranks", [])[-3:]
        if top_rinsers:
            top_text = "\n".join(
                f"🥇 {safe_name(r[1])}" if i == 2 else f"🥈 {safe_name(r[1])}" if i == 1 else f"🥉 {safe_name(r[1])}"
                for i, r in enumerate(reversed(top_rinsers))
            )
            await channel.send(embed=discord.Embed(
                title="🔥 Top Rinsers 👌",
                description=top_text,
                color=discord.Color.orange()
            ))

# ==============================
# Slash Commands (prefix = slash)
# ==============================
@bot.tree.command(name="sync", description="Force re-sync of slash commands in this server (admin only)")
@app_commands.checks.has_permissions(administrator=True)
async def sync_cmd(interaction: discord.Interaction):
    try:
        await bot.tree.sync(guild=interaction.guild)
        await interaction.response.send_message("✅ Commands re-synced for this server.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message(f"❌ Sync failed: {e}", ephemeral=True)

@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)

    sessions.setdefault(guild_id, {
        "players": [], "ranks": [], "running": False, "revived_roles": {},
        "revived_players": [], "immunity_rounds": {}, "revenge_targets": {},
        "revival_enabled": False, "revived_once": False, "original_players": [],
        "used_revenge": set(), "round_num": 0, "dark_mode": dark_mode.get(guild_id, False),
        "test_mode": test.get(guild_id, False), "banter": get_banter_source(guild_id)
    })

    if sessions[guild_id]["running"] and not tournament_mode.get(guild_id, {}).get("active", False):
        await interaction.response.send_message("A Mug-Off is already running! Wait your turn, mug.", ephemeral=True)
        return

    if tournament_mode.get(guild_id, {}).get("active", False):
        # Game numbers start at 1
        tournament_mode[guild_id]["game_numbers"] = tournament_mode[guild_id].get("game_numbers", 0) + 1
        game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})"
    else:
        game_text = ""

    sessions[guild_id]["players"] = []
    sessions[guild_id]["ranks"] = []
    sessions[guild_id]["running"] = True
    sessions[guild_id]["revived_roles"] = {}
    sessions[guild_id]["revived_players"] = []
    sessions[guild_id]["immunity_rounds"] = {}
    sessions[guild_id]["revenge_targets"] = {}
    sessions[guild_id]["revival_enabled"] = True
    sessions[guild_id]["revived_once"] = False
    sessions[guild_id]["original_players"] = []
    sessions[guild_id]["used_revenge"] = set()
    sessions[guild_id]["round_num"] = 0
    sessions[guild_id]["dark_mode"] = dark_mode.get(guild_id, False)
    sessions[guild_id]["test_mode"] = test.get(guild_id, False)
    sessions[guild_id]["banter"] = get_banter_source(guild_id)
    sessions[guild_id]["name_cache"] = {}  # NEW: id -> name

    # Join prompt block with game number + mode support  ✅DROP-IN REPLACEMENT
    banter = sessions[guild_id]["banter"]
    join_prompt = random.choice(banter.get("join_prompt", ["60 seconds left – tap ⚔️ to join."]))
    
    # Ensure game numbers start at 1 for test mode
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_no = tournament_mode[guild_id]["game_numbers"]
        game_text = f"(Game {game_no})"
    elif test.get(guild_id, False):
        game_no = test_games.get(guild_id, 0) + 1  # start at 1
        test_games[guild_id] = game_no
        game_text = f"(Game {game_no})"
    else:
        game_text = ""
    
    # Build join title with mode styling
    if test.get(guild_id, False):
        pretty_mode = {
            "normal": "Test Edition",
            "tournament": "TEST",
            "dark": "Test AP Edition"
        }.get(test_style.get(guild_id, "normal"), "Test Edition")
        join_title = f"💀 MUG-OFF {pretty_mode} {game_text} 💀"
    elif tournament_mode.get(guild_id, {}).get("active", False):
        join_title = f"💀 MUG-OFF TEST {game_text} 💀"
    else:
        join_title = f"💀 MUG-OFF Live {game_text} 💀"
    
    # Keep a persistent slide link and min players for later checks
    # simplest: hardcode a link
    slide_url = sessions[guild_id].get("slide_url") or "https://YOUR_SLIDE_URL"

    sessions[guild_id]["slide_url"] = slide_url
    sessions[guild_id]["min_players"] = 3  # ensure threshold is 3+
    
    # Send join embed (keep Slide link in every message)
    embed = discord.Embed(
        title=join_title,
        description=f"{join_prompt}\n\n🔗 [Slide here]({slide_url})",
        color=mode_colour(guild_id)
    )
    await interaction.response.send_message(embed=embed)
    
    # Add ⚔️ reaction for joining
    join_message = await interaction.original_response()
    try:
        await join_message.add_reaction("⚔️")
    except Exception as e:
        print(f"Reaction error: {e}")
    
    # Remember join message id for reaction collection
    sessions[guild_id]["join_message_id"] = join_message.id
    
    # Warnings (30s + 15s) – keep Slide link
    await asyncio.sleep(30)
    await interaction.channel.send(embed=discord.Embed(
        title="⏳ 30 Seconds Left!",
        description=f"{random.choice(banter.get('one_liners', ['Quick! Tap ⚔️ to join.']))}\n\n🔗 [Slide here]({slide_url})",
        color=mode_colour(guild_id)
    ))
    
    await asyncio.sleep(15)
    await interaction.channel.send(embed=discord.Embed(
        title="⏳ 15 Seconds Left!",
        description=f"{random.choice(banter.get('one_liners', ['Last chance to tap ⚔️!']))}\n\n🔗 [Slide here]({slide_url})",
        color=mode_colour(guild_id)
    ))
    
    # Collect reactions (your function)
    await collect_reactions(interaction, join_message, guild_id)

@bot.tree.command(name="mugwar_on", description="Start a new tournament")
async def mugwar_on(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)
    tournament_mode[guild_id] = {"active": True, "game_numbers": 0}
    await interaction.response.send_message("Mug-War is active! Don’t worry, we’ll remember your L forever. ✅", ephemeral=True)

@bot.tree.command(name="mugwar_off", description="End the current MugWar Tournament")
async def mugwar_off(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)
    if not tournament_mode.get(guild_id, {}).get("active", False):
        await interaction.response.send_message("⚠️ No active tournament to end!", ephemeral=True)
        return

    tournament_mode[guild_id]["active"] = False
    tourney = get_tourney_wins(guild_id)
    if not tourney:
        await interaction.response.send_message("No games played in this tournament.", ephemeral=True)
        return

    champs_embed = discord.Embed(title="🏆 Top 3 MugWar Champs", description="Season wrap.", color=discord.Color.gold())
    top_3 = sorted(tourney.items(), key=lambda x: x[1], reverse=True)[:3]
    for user_id, wins in top_3:
        member = interaction.guild.get_member(int(user_id))
        if member:
            champs_embed.add_field(name=f"{member.display_name}", value=f"{wins} MugWar win(s)", inline=False)
    await interaction.channel.send(embed=champs_embed)

    results_embed = discord.Embed(title="📜 MugWar Tournament Results", description="Final tally.", color=discord.Color.gold())
    for user_id, wins in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
        member = interaction.guild.get_member(int(user_id))
        if member:
            credits = wins * 1000
            results_embed.add_field(name=f"{member.display_name}", value=f"{wins} MugWar win(s) — **{credits} Thank Yous 🫶😁**", inline=False)
    await interaction.channel.send(embed=results_embed)

    final_embed = discord.Embed(
        title="✅ MugWar is officially over",
        description=(
            "Legends were made, most likely sheer dumb luck. 😏\n"
            "🏆 Winners, don’t get comfy. Drop @MikeyMoon a message on VU to claim your shiny prizes...*"
        ),
        color=discord.Color.gold()
    )
    await interaction.channel.send(embed=final_embed)
    await interaction.followup.send("✅ MugWar Tournament ended!", ephemeral=True)

# ----- Dark Mode toggles (slash) -----
@bot.tree.command(name="dark_on", description="Enable Dark (AP+) Edition mode for this server.")
async def dark_on_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    dark_mode[guild_id] = True
    await interaction.response.send_message("🌑 Dark (AP+) Edition is now enabled for this server.", ephemeral=True)

@bot.tree.command(name="dark_off", description="Disable Dark (AP+) Edition mode for this server.")
async def dark_off_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    dark_mode[guild_id] = False
    await interaction.response.send_message("🌞 Dark (AP+) Edition is now disabled for this server.", ephemeral=True)

# ----- Test Mode toggles (slash) -----
@bot.tree.command(name="test_on", description="Enable Test mode (no crowns; thank yous copy).")
@app_commands.describe(style="Visual style while in Test mode")
@app_commands.choices(style=[
    app_commands.Choice(name="Normal (grey)", value="normal"),
    app_commands.Choice(name="Tournament (gold)", value="tournament"),
    app_commands.Choice(name="Dark/AP (purple)", value="dark"),
])
async def test_on(interaction: discord.Interaction, style: app_commands.Choice[str] = None):
    gid = str(interaction.guild_id)
    test[gid] = True
    test_games[gid] = 0   # <-- RESET COUNTER ON TEST START
    test_style[gid] = (style.value if style else "normal")
    pretty = {"normal":"Normal", "tournament":"Tournament", "dark":"Dark/AP"}[test_style[gid]]
    await interaction.response.send_message(
        f"🧪 Test mode enabled — style: **{pretty}**.\n"
        "Chapters show *Test – No Crowns this time*, prizes use thank-yous.",
        ephemeral=True
    )

@bot.tree.command(name="test_style", description="Change the visual style while Test mode is on.")
@app_commands.describe(style="Visual style for Test mode")
@app_commands.choices(style=[
    app_commands.Choice(name="Normal (grey)", value="normal"),
    app_commands.Choice(name="Tournament (gold)", value="tournament"),
    app_commands.Choice(name="Dark/AP (purple)", value="dark"),
])
async def test_style_cmd(interaction: discord.Interaction, style: app_commands.Choice[str]):
    gid = str(interaction.guild_id)
    if not test.get(gid, False):
        await interaction.response.send_message("Test mode isn’t enabled. Use `/test_on` first.", ephemeral=True)
        return
    test_style[gid] = style.value
    pretty = {"normal":"Normal", "tournament":"Tournament", "dark":"Dark/AP"}[style.value]
    await interaction.response.send_message(f"🧪 Test mode style set to **{pretty}**.", ephemeral=True)

@bot.tree.command(name="test_off", description="Disable Test mode.")
async def test_off(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    was_on = test.get(gid, False)
    test[gid] = False
    test_games[gid] = 0  # reset game counter for this guild

    # acknowledge the slash action first
    await interaction.response.send_message("🧪 Test mode disabled.", ephemeral=True)

    if was_on:
        # 1) Post standings (like tournament off), using TEST wins only
        tw = get_test_wins(gid)  # {user_id: wins}

        if tw:
            # Top 3
            champs_embed = discord.Embed(
                title="🏁 Test Mode — Top 3 Champs",
                description="Final test standings.",
                color=discord.Color.greyple()
            )
            top_3 = sorted(tw.items(), key=lambda x: x[1], reverse=True)[:3]
            for user_id, wins in top_3:
                member = interaction.guild.get_member(int(user_id))
                if member:
                    champs_embed.add_field(
                        name=f"{member.display_name}",
                        value=f"{wins} test win(s)",
                        inline=False
                    )
            await interaction.channel.send(embed=champs_embed)

            # Full results
            results_embed = discord.Embed(
                title="📜 Test Mode Results",
                description="All players with test wins.",
                color=discord.Color.greyple()
            )
            for user_id, wins in sorted(tw.items(), key=lambda x: x[1], reverse=True):
                member = interaction.guild.get_member(int(user_id))
                if member:
                    results_embed.add_field(
                        name=f"{member.display_name}",
                        value=f"{wins} test win(s)",
                        inline=False
                    )
            await interaction.channel.send(embed=results_embed)

        # 2) “Test Run Complete” message
        msg = (
            "*No crowns today, just drama testing. 🧃😏*\n"
            "Appreciate the rinse run—go flex that test win like it's canon. 😉\n"
            "See you rinsed and ready for the next tournament.\n"
            "📅 [Click here to view the next tournament](https://discord.com/events/1389230859353325669/1402328966861291531)"
        )
        await interaction.channel.send(embed=discord.Embed(
            title="🧪 Test Run Complete",
            description=msg,
            color=discord.Color.greyple()
        ))


    await interaction.response.send_message("🧪 Test mode disabled.", ephemeral=True)


@bot.tree.command(name="delulumeter", description="Check your total Mug-Off flex stats")
async def delulumeter(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    user_id = str(interaction.user.id)
    tourney = get_tourney_wins(guild_id).get(user_id, 0)
    ap = get_ap_wins(guild_id).get(user_id, 0)
    normalw = get_normal_wins(guild_id).get(user_id, 0)
    testw = get_test_wins(guild_id).get(user_id, 0)
    brag_coins = get_global_credits().get(user_id, 0)
    style = test_style.get(guild_id, "normal")
    embed = discord.Embed(
        title="🧠 Delulu Meter: Maxing Out the Madness",
        description=(
            f"**Normal Wins:** {normalw} 🏆\n"
            f"**Tournament Wins:** {tourney} 🏆\n"
            f"**AP (Dark) Wins:** {ap} 👑\n"
            f"**Test Wins:** {testw} 🧪\n"
            f"**Test Style (if on):** {style}\n\n"
            f"**Total Bragging Coins Earned:** {brag_coins} 💸\n\n"
            "No filters. No facts. Just full-blown delusion.\n\n"
            "🛠️ *This is a Beta Bot. Expect chaos, bugs, and unnecessary drama.*"
        ),
        color=discord.Color.purple()
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="halloffame", description="Show top braggers in this server")
async def halloffame(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    scores = get_server_credits(guild_id)
    if not scores:
        await interaction.response.send_message("No braggers in this server yet. Still a dry feed.", ephemeral=True)
        return
    top = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:10]
    lines = []
    for i, (uid, coins) in enumerate(top, start=1):
        member = interaction.guild.get_member(int(uid))
        name = member.display_name if member else f"<@{uid}>"
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        lines.append(f"{medal} {name} — {coins} 💸")
    embed = discord.Embed(title="🧠 Delulu Legends", description="\n".join(lines), color=discord.Color.gold())
    await interaction.response.send_message(embed=embed, ephemeral=False)

@bot.tree.command(name="globalhalloffame", description="Show global top braggers")
async def globalhalloffame(interaction: discord.Interaction):
    scores = get_global_credits()
    if not scores:
        await interaction.response.send_message("No one's bragged globally yet. The world is still sane.", ephemeral=True)
        return
    top = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:10]
    lines = []
    for i, (uid, coins) in enumerate(top, start=1):
        try:
            user = await bot.fetch_user(int(uid))
            name = user.name
        except Exception:
            name = f"<@{uid}>"
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        lines.append(f"{medal} {name} — {coins} 💸")
    embed = discord.Embed(title="📆 Mug-Off Elite", description="\n".join(lines), color=discord.Color.blurple())
    await interaction.response.send_message(embed=embed, ephemeral=False)

@bot.tree.command(name="helpmate", description="Show all available commands")
async def helpmate(interaction: discord.Interaction):
    help_text = (
        "🧠 **Mug-Off Commands Guide**\n\n"
        "`/mugoff` - Start a Mug-Off game and rinse your friends.\n"
        "`/delulumeter` - Check your total wins and flex.\n"
        "`/halloffame` - See who's drowning in brag coins.\n"
        "`/globalhalloffame` - See global brag coin leaders.\n"
        "\n👑 **Tournament Commands**\n"
        "`/mugwar_on` - Start a new MugWar tournament.\n"
        "`/mugwar_off` - End the MugWar and show final results.\n"
        "\n🌫 **Modes**\n"
        "`/dark_on`, `/dark_off` — Toggle Dark (AP+) Edition.\n"
        "`/test_on` [style], `/test_style` [style], `/test_off` — Test mode controls.\n"
        "\n🧾 **Utility**\n"
        "`/sync` - Force re-sync commands (admin).\n"
        "`/helpmate` - Show this command guide.\n"
    )
    embed = discord.Embed(title="📚 Command Menu", description=help_text, color=discord.Color.red())
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="submit_banter", description="Submit your own banter line for Mug-Off")
@app_commands.describe(banter="Enter your Mug-Off banter line")
async def submit_banter(interaction: discord.Interaction, banter: str):
    if len(banter) < 10:
        await interaction.response.send_message("❌ Banter too short. Give us something with more bite.", ephemeral=True)
        return
    try:
        data = {}
        if os.path.exists(SUBMITTED_BANTERS):
            with open(SUBMITTED_BANTERS, "r", encoding="utf-8") as f:
                data = json.load(f)
        data.setdefault("solo_kill", []).append(banter)
        with open(SUBMITTED_BANTERS, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        await interaction.response.send_message("✅ Cheers! Your banter’s been submitted for review.", ephemeral=True)
    except Exception:
        await interaction.response.send_message("⚠️ Couldn’t save your banter. Blame the tech gremlins.", ephemeral=True)

# ==============================
# Run
# ==============================
if __name__ == "__main__":
    if not TOKEN:
        print("Set DISCORD_TOKEN env var.")
    else:
        bot.run(TOKEN)












