# mugoff.py
import discord
from discord import app_commands
from discord.ext import commands
import asyncio
import random
import json
import os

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
test = {}               # {guild_id: bool}  # optional test toggle

# ==============================
# Persistent Credits / Wins
# ==============================
if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r", encoding="utf-8") as f:
        user_credits = json.load(f)
    # migrate old flat format if needed
    if isinstance(user_credits, dict) and user_credits and all(isinstance(k, str) and k.isdigit() for k in user_credits.keys()):
        user_credits = {"global": user_credits, "servers": {}, "tourney_wins": {}}
else:
    user_credits = {"global": {}, "servers": {}, "tourney_wins": {}}

def save_credits():
    with open(WIN_FILE, "w", encoding="utf-8") as f:
        json.dump(user_credits, f, ensure_ascii=False, indent=2)

def get_server_credits(guild_id: str):
    return user_credits.setdefault("servers", {}).setdefault(str(guild_id), {})

def get_global_credits():
    return user_credits.setdefault("global", {})

def get_tourney_wins(guild_id=None):
    tw = user_credits.setdefault("tourney_wins", {})
    if guild_id is None:
        return tw
    return tw.setdefault(str(guild_id), {})

def add_tourney_win(user_id: int, guild_id: str):
    wins = get_tourney_wins(guild_id)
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
normal_chapters = chapter_data.get("normal_chapters", ["The VU Vanity"])
tournament_chapters = chapter_data.get("tournament_chapters", ["MugWar Circuit"])

# ==============================
# Banter (from file only)
# ==============================
def get_banter_source(guild_id: str):
    """Choose banter file by mode and load fresh each game start."""
    path = BANTER_DARK if dark_mode.get(guild_id, False) else BANTER_NORMAL
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
        if isinstance(data, dict):
            return data
    # safety fallback if file missing/bad
    return {
        "join_prompt": ["Tap ⚔️ to join."],
        "one_liners": ["Slide in or slide out."],
        "players_locked": ["Roster locked. [player] made it. 🔒"],
        "clapback_miss": ["[player] swung and missed. Crowd silent."],
        "self_kill": ["[player] tripped on their own flex. Out."],
        "one_kill": ["[killer] folded [victim]. Night night."],
        "two_kills": ["[killer] rinsed [victim1] and [victim2] in one swipe."],
        "solo_kills": ["Audience booed—[player] vanished."],
        "revive_banter": ["Rise from the dead: [a] & [b] stumble back in. 🧟"],
        "winner_burns": ["[player] kept receipts and wrote the ending."],
        "bragging_rights": ["Pinned at the top till the next rinse."],
        "players_left": ["[x] left | One by one..."]
    }

# ==============================
# Small helpers (unchanged names)
# ==============================
ROLE_CONFIGS = ["ghost_flexer", "delulu_shield", "double_trouble", "petty_avenger", "spectral_camouflage"]
ROLE_EMOJIS = {
    "ghost_flexer": "👻", "delulu_shield": "🛡️", "double_trouble": "💣",
    "petty_avenger": "🗡️", "spectral_camouflage": "🪥", "early_bird": "🐣"
}

def assign_random_role(player):
    return random.choice(ROLE_CONFIGS)

def spooky_name(player, revived_players):
    return f"👻 {player[1]}" if player in revived_players else player[1]

def mode_colour(guild_id: str):
    # All embeds per mode color (your rule)
    if test.get(guild_id, False):
        return discord.Color.greyple()
    if tournament_mode.get(guild_id, {}).get("active", False):
        return discord.Color.gold()
    if dark_mode.get(guild_id, False):
        return discord.Color.purple()
    return discord.Color.orange()

def prize_for_mode(guild_id: str, start_count: int):
    # Prize logic (your rule)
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
    embed.add_field(name="Headcount", value=str(headcount), inline=False)
    embed.add_field(name="Chapter", value=current_chapter(guild_id), inline=False)
    embed.add_field(name="Winner's Prize", value=prize_for_mode(guild_id, headcount), inline=False)
    if tournament_mode.get(guild_id, {}).get("active", False):
        brags = sessions[guild_id]["banter"].get("bragging_rights", [])
        if brags:
            embed.add_field(name="Bragging Rights", value=random.choice(brags), inline=False)

# ==============================
# Ready
# ==============================
@bot.event
async def on_ready():
    try:
        synced = await bot.tree.sync()
        print(f"✅ Logged in as {bot.user} | Synced {len(synced)} commands")
    except Exception as e:
        print(f"❌ Failed to sync commands: {e}")

# ==============================
# JOIN WINDOW
# ==============================
async def collect_reactions(interaction: discord.Interaction, join_message: discord.Message, guild_id: str):
    guild_id = str(guild_id)
    banter = sessions[guild_id]["banter"]  # snapshot for this game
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
            if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                sessions[guild_id]["players"].append((user.id, user.display_name))
        except asyncio.TimeoutError:
            pass

        # 30s warning
        if not warned_30 and 15 < remaining <= 30 and len(sessions[guild_id]["players"]) >= 2:
            warned_30 = True
            jump_url = join_message.jump_url
            desc = f"{teasers[0]}\n\n⬇️ **Slide in here:**\n{jump_url}"
            embed = discord.Embed(title=f"⏱ 30 Seconds Left!{game_text}", description=desc, color=discord.Color.orange())
            await interaction.channel.send(embed=embed)
        # 15s warning
        if not warned_15 and remaining <= 15 and len(sessions[guild_id]["players"]) >= 2:
            warned_15 = True
            jump_url = join_message.jump_url
            desc = f"{teasers[-1]}\n\n⬇️ **Slide in here:**\n{jump_url}"
            embed = discord.Embed(title=f"⏱ 15 Seconds Remaining!{game_text}", description=desc, color=discord.Color.red())
            await interaction.channel.send(embed=embed)

    # Cancel if not enough players
    if len(sessions[guild_id]["players"]) <= 1:
        embed = discord.Embed(
            title="🪞 Not Enough Mugs to Rinse",
            description="You can’t have a mug-off with just one poser. Grab a few more delulus first.",
            color=discord.Color.greyple()
        )
        await interaction.channel.send(embed=embed)
        sessions[guild_id]["running"] = False
        return

    # Locked line
    locked = random.choice(banter.get("players_locked", ["Roster locked. [player] made it."]))
    random_player = random.choice(sessions[guild_id]["players"])[1]
    locked = locked.replace("[player]", f"**{random_player}**")
    await interaction.channel.send(f"{locked} {game_text}")

    await asyncio.sleep(2)

    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()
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
    banter = sessions[guild_id]["banter"]  # use the same source for the whole game

    # Prize Pool (opening)
    headcount = len(sessions[guild_id]["players"])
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
    one_liner_pool = pool("one_liners")
    revive_pool = pool("revive_banter")
    solo_pool = pool("solo_kills")
    one_kill_pool = pool("one_kill")
    two_kills_pool = pool("two_kills")
    self_kill_pool = pool("self_kill")
    players_left_lines = banter.get("players_left", ["[x] left | One by one..."])

    # Revival control (0–2)
    max_revives = random.choice([0, 1, 2])
    sessions[guild_id]["revivals_used"] = 0
    sessions[guild_id]["round_num"] = 0
    clapback_count = 0

    while len(sessions[guild_id]["players"]) > 1:
        clapback_count += 1
        lines = []
        eliminations_this_embed = 0
        players_now = len(sessions[guild_id]["players"])

        await asyncio.sleep(5 if players_now < 5 else 8)

        # How many events bundled this round
        clapbacks_this_round = random.randint(2, 3) if players_now >= 9 else random.randint(1, 3)

        for _ in range(clapbacks_this_round):
            if len(sessions[guild_id]["players"]) <= 1:
                break
            if eliminations_this_embed >= 3:
                break  # max 3 eliminated per embed

            roll = random.randint(0, 10)

            # Clapback Miss
            if roll == 0 and len(sessions[guild_id]["players"]) > 0:
                if not miss_pool: miss_pool = pool("clapback_miss")
                target = random.choice(sessions[guild_id]["players"])
                name = target[1]
                line = random.choice(miss_pool).replace("[player]", name).replace("[name]", name)
                lines.append(f"🤡 {line} |")
                continue

            # Self Kill
            if roll == 1 and len(sessions[guild_id]["players"]) >= 2:
                if not self_kill_pool: self_kill_pool = pool("self_kill")
                victim = random.choice(sessions[guild_id]["players"])

                role = sessions[guild_id]["revived_roles"].get(victim[0], None)
                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(f"👻 {victim[1]} ghosted the mug with **Spectral Camouflage**! |")
                    continue
                if role == "delulu_shield":
                    remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**! |")
                        continue

                out_line = random.choice(self_kill_pool).replace("[player]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                lines.append(f"🔪 {out_line} |")
                continue

            # Two Kills
            if 2 <= roll <= 4 and len(sessions[guild_id]["players"]) >= 3:
                killer = random.choice(sessions[guild_id]["players"])
                others = [p for p in sessions[guild_id]["players"] if p != killer]
                victims = random.sample(others, 2)
                if not two_kills_pool: two_kills_pool = pool("two_kills")
                line = random.choice(two_kills_pool)\
                    .replace("[killer]", f"**{killer[1]}**")\
                    .replace("[victim1]", f"~~{victims[0][1]}~~")\
                    .replace("[victim2]", f"~~{victims[1][1]}~~")\
                    .replace("[victim]", f"~~{victims[0][1]}~~")
                for v in victims:
                    sessions[guild_id]["players"].remove(v)
                    sessions[guild_id]["ranks"].insert(0, v)
                eliminations_this_embed += 2
                lines.append(f"💀🪦 {line} |")
                continue

            # One Kill
            if 5 <= roll <= 6 and len(sessions[guild_id]["players"]) >= 2:
                killer = random.choice(sessions[guild_id]["players"])
                candidates = [p for p in sessions[guild_id]["players"] if p != killer]
                victim = random.choice(candidates)
                if not one_kill_pool: one_kill_pool = pool("one_kill")

                role = sessions[guild_id]["revived_roles"].get(victim[0], None)
                if role == "delulu_shield":
                    remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**! |")
                        continue
                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(f"👻 {victim[1]} ghosted the mug with **Spectral Camouflage**! |")
                    continue

                out_line = random.choice(one_kill_pool)\
                    .replace("[killer]", f"**{killer[1]}**")\
                    .replace("[victim1]", f"~~{victim[1]}~~")\
                    .replace("[victim]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                lines.append(f"☠️ {out_line} |")
                continue

            # Solo Kill Fallback
            if len(sessions[guild_id]["players"]) > 1:
                if not solo_pool: solo_pool = pool("solo_kills")
                victim = random.choice(sessions[guild_id]["players"])
                out_line = random.choice(solo_pool).replace("[player]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                eliminations_this_embed += 1
                lines.append(f"☠️ {out_line} |")

        # Possibly trigger a revival (single embed, 0–2 total)
        if sessions[guild_id]["revivals_used"] < max_revives and len(sessions[guild_id]["ranks"]) >= 2:
            if random.random() < 0.15:
                if not revive_pool: revive_pool = pool("revive_banter")
                a = sessions[guild_id]["ranks"].pop(0)
                b = sessions[guild_id]["ranks"].pop(0)
                sessions[guild_id]["players"].append(a)
                sessions[guild_id]["players"].append(b)
                sessions[guild_id]["revivals_used"] += 1
                rline = random.choice(revive_pool).replace("[a]", f"**{a[1]}**").replace("[b]", f"**{b[1]}**")
                rev_embed = discord.Embed(
                    title="🧟 Rise from the Dead",
                    description=rline,
                    color=mode_colour(guild_id)
                )
                add_pool_fields(rev_embed, guild_id, len(sessions[guild_id]["players"]))
                await channel.send(embed=rev_embed)

        # Send clapback bundle (single embed)
        if lines:
            left_line = random.choice(players_left_lines).replace("[x]", str(len(sessions[guild_id]["players"])))
            lines.append(left_line)
            desc = "\n".join(lines) if lines else "—"
            embed = discord.Embed(
                title=f"⚔️ Clapback {clapback_count}",
                description=desc,
                color=mode_colour(guild_id)
            )
            add_pool_fields(embed, guild_id, len(sessions[guild_id]["players"]))
            await channel.send(embed=embed)

        sessions[guild_id]["round_num"] += 1

    # Winner stage
    champ = sessions[guild_id]["players"][0]
    winner_name = champ[1]
    game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})" if tournament_mode.get(guild_id, {}).get("active", False) else ""

    # Last Laugh (must include (Game #) in title)
    burn = random.choice(banter.get("winner_burns", ["[player] wins by pure sauce."])).replace("[player]", winner_name)
    last_laugh = discord.Embed(
        title=f"👑 Last Laugh 👑{game_text}",
        description=burn,
        color=mode_colour(guild_id)
    )
    add_pool_fields(last_laugh, guild_id, 1)
    await channel.send(embed=last_laugh)

    # Prize crediting per mode
    member = discord.utils.get(channel.guild.members, display_name=winner_name)
    champ_mention = member.mention if member else winner_name

    # Prize logic
    if tournament_mode.get(guild_id, {}).get("active", False):
        total_prize = 500
        add_tourney_win(champ[0], guild_id)   # track wins (used for Tournament Wins)
    elif dark_mode.get(guild_id, False):
        total_prize = 500
        # Reuse same wins store to show **AP Wins** (keeps your snippet behavior)
        add_tourney_win(champ[0], guild_id)
    elif test.get(guild_id, False):
        total_prize = 0  # thank yous only text
    else:
        total_prize = 50 * len(sessions[guild_id]["original_players"])

    if total_prize > 0:
        get_global_credits()[str(champ[0])] = get_global_credits().get(str(champ[0]), 0) + total_prize
        get_server_credits(guild_id)[str(champ[0])] = get_server_credits(guild_id).get(str(champ[0]), 0) + total_prize
        save_credits()

    await announce_winner(channel, champ_mention, total_prize, guild_id, champ)

    # After Test run finale message (your copy)
    if test.get(guild_id, False):
        msg = (
            "*No crowns today, just drama testing. 🧃😏\n"
            "Appreciate the rinse run, go flex that test win like it's canon. 😉 See you rinsed and ready for the next tournament.\n"
            "📅 Click here to view the next tournament*"
        )
        await channel.send(embed=discord.Embed(title="🧪 Test Run Complete", description=msg, color=discord.Color.greyple()))

    # cleanup session
    sessions.pop(guild_id, None)

# ==============================
# Winner Announce (EXACT layout by mode)
# ==============================
async def announce_winner(channel: discord.TextChannel, champ_mention: str, total_prize: int, guild_id: str, champ: tuple):
    gid = str(guild_id)
    is_tourney = tournament_mode.get(gid, {}).get("active", False)
    is_dark = dark_mode.get(gid, False)
    is_test = test.get(gid, False)

    # ----- Compute extra line per mode -----
    extra_line = ""
    if is_tourney:
        tourney_wins = get_tourney_wins(gid)
        wins = tourney_wins.get(str(champ[0]), 0)
        extra_line = f"\n**Tournament Wins:** {wins} 🏆"
    elif is_dark:
        tourney_wins = get_tourney_wins(gid)
        wins = tourney_wins.get(str(champ[0]), 0)
        extra_line = f"\n**AP Wins:** {wins} 🏆"
    else:
        extra_line = ""

    # ----- Winner Card Embed (same text, mode color) -----
    mode_color = mode_colour(gid)
    await channel.send(embed=discord.Embed(
        title="💪 __WINNER!__",
        description=f"{champ_mention} 🎉\n\n**Reward:** {total_prize} 🪙{extra_line}",
        color=mode_color
    ))

    # --- Crown / AP Holder boards ---
    if is_tourney:
        # Tournament Crown Holder board (ALL GOLD embeds per your rule)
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
        # AP Crown Holder board (DARK MODE ONLY, purple)
        crown_data = get_tourney_wins(gid)  # sharing same store per your snippet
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

    # --- Top Rinsers (Normal only) ---
    if not is_tourney and not is_dark and not is_test:
        top_rinsers = sessions.get(gid, {}).get("ranks", [])[-3:]
        if top_rinsers:
            top_text = "\n".join(
                f"🥇 {r[1]}" if i == 2 else f"🥈 {r[1]}" if i == 1 else f"🥉 {r[1]}"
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
@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)

    # init container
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

    # Tournament game number should START AT 1
    if tournament_mode.get(guild_id, {}).get("active", False):
        tournament_mode[guild_id]["game_numbers"] = tournament_mode[guild_id].get("game_numbers", 0) + 1
        game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})"
    else:
        game_text = ""

    # Reset session for a fresh game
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

    banter = sessions[guild_id]["banter"]
    join_prompt = random.choice(banter.get("join_prompt", ["Tap ⚔️ to join."]))
    join_title = f"💀 MUG-OFF{game_text} 💀"
    embed = discord.Embed(title=join_title, description=join_prompt, color=mode_colour(guild_id))
    await interaction.response.send_message(embed=embed)
    join_message = await interaction.original_response()
    try:
        await join_message.add_reaction("⚔️")
    except Exception:
        pass

    await collect_reactions(interaction, join_message, guild_id)

@bot.tree.command(name="mugwar_on", description="Start a new tournament")
async def mugwar_on(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)
    # internal counter begins at 0; first /mugoff increments to 1 before display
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

    # 1) Top 3
    champs_embed = discord.Embed(title="🏆 Top 3 MugWar Champs", description="Season wrap.", color=discord.Color.gold())
    top_3 = sorted(tourney.items(), key=lambda x: x[1], reverse=True)[:3]
    for user_id, wins in top_3:
        member = interaction.guild.get_member(int(user_id))
        if member:
            champs_embed.add_field(name=f"{member.display_name}", value=f"{wins} MugWar win(s)", inline=False)
    await interaction.channel.send(embed=champs_embed)

    # 2) Results
    results_embed = discord.Embed(title="📜 MugWar Tournament Results", description="Final tally.", color=discord.Color.gold())
    for user_id, wins in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
        member = interaction.guild.get_member(int(user_id))
        if member:
            credits = wins * 1000
            results_embed.add_field(name=f"{member.display_name}", value=f"{wins} MugWar win(s) — **{credits} Thank Yous 🫶😁**", inline=False)
    await interaction.channel.send(embed=results_embed)

    # 3) Final message (your copy)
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

@bot.tree.command(name="dark_on", description="Enable Dark Edition banter.")
async def dark_on_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    dark_mode[guild_id] = True
    await interaction.response.send_message("✅ Dark Edition enabled. Mug-Off will now use banter_adult.json.", ephemeral=True)

@bot.tree.command(name="dark_off", description="Disable Dark Edition banter.")
async def dark_off_cmd(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    dark_mode[guild_id] = False
    await interaction.response.send_message("☑️ Dark Edition disabled. Back to regular roasting.", ephemeral=True)

@bot.tree.command(name="delulumeter", description="Check your total Mug-Off flex stats")
async def delulumeter(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    user_id = str(interaction.user.id)
    total_wins = get_tourney_wins(guild_id).get(user_id, 0)
    brag_coins = get_global_credits().get(user_id, 0)
    embed = discord.Embed(
        title="🧠 Delulu Meter: Maxing Out the Madness",
        description=(f"**Your Total Mug-Off Wins:** {total_wins} 🏆\n"
                     f"**Total Bragging Coins Earned:** {brag_coins} 💸\n\n"
                     "No filters. No facts. Just full-blown delusion.\n\n"
                     "🛠️ *This is a Beta Bot. Expect chaos, bugs, and unnecessary drama.*"),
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
        "\n🧾 **Utility**\n"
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
# (Optional) Test toggles if you want them from chat
# ==============================
@bot.tree.command(name="test_on", description="Enable Test mode (no crowns; thank yous copy).")
async def test_on(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    test[gid] = True
    await interaction.response.send_message("🧪 Test mode enabled. Chapters show 'Test – No Crowns this time'.", ephemeral=True)

@bot.tree.command(name="test_off", description="Disable Test mode.")
async def test_off(interaction: discord.Interaction):
    gid = str(interaction.guild_id)
    test[gid] = False
    await interaction.response.send_message("🧪 Test mode disabled.", ephemeral=True)

# ==============================
# Run
# ==============================
if __name__ == "__main__":
    if not TOKEN:
        print("Set DISCORD_TOKEN env var.")
    else:
        bot.run(TOKEN)
