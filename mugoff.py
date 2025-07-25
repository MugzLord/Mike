import discord
from discord import app_commands
from discord.ext import commands
import random
import asyncio
import json
import os

TOKEN = os.getenv("DISCORD_TOKEN")
WIN_FILE = "wins.json"
CHAPTER_FILE = "chapters.json"   # <<-- Add this

tournament_mode = {"active": False}

if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r") as f:
        user_credits = json.load(f)

    # 🧠 If it's using the old flat format, convert it to structured
    if all(isinstance(k, str) and k.isdigit() for k in user_credits.keys()):
        # It's the old format, convert it
        user_credits = {
            "global": {k: v for k, v in user_credits.items()},
            "servers": {},
            "tourney_wins": {}
        }
else:
    user_credits = {
        "global": {},
        "servers": {},
        "tourney_wins": {}
    }
# Load chapters.json (NEW)
if os.path.exists(CHAPTER_FILE):
    with open(CHAPTER_FILE, "r") as f:
        chapter_data = json.load(f)
        normal_chapters = chapter_data.get("normal_chapters", [])
        tournament_chapters = chapter_data.get("tournament_chapters", [])
else:
    normal_chapters = []
    tournament_chapters = []


intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
sessions = {}
JOIN_DURATION = 60

with open("banter.json") as f:
    banter = json.load(f)

solo_kills = banter["solo"]
two_kills = banter["twokills"]
one_kills = banter["onekill"]
self_kills = banter["self"]
one_liners = banter["one_liners"]
revive_banter = banter["revive_banter"]
winner_burns = banter["winner_burns"]

revived_roles = {}

ROLE_CONFIGS = [
    "ghost_flexer",       # +5 brag coins per elimination
    "delulu_shield",      # immune for 2 rounds
    "double_trouble",     # chance to take another victim with them
    "petty_avenger",      # revenge logic
    "spectral_camouflage" # 50% dodge solo kill
]
ROLE_EMOJIS = {
    "ghost_flexer": "👻",
    "delulu_shield": "🛡️",
    "double_trouble": "💣",
    "petty_avenger": "🗡️",
    "spectral_camouflage": "🪥",
    "early_bird": "🐣"
}

def assign_random_role(player):
    return random.choice(ROLE_CONFIGS)

def spooky_name(player, revived_players):
    return f"👻 {player[1]}" if player in revived_players else player[1]

def save_credits():
    with open(WIN_FILE, "w") as f:
        json.dump(user_credits, f)

def get_server_credits(guild_id):
    if "servers" not in user_credits:
        user_credits["servers"] = {}
    return user_credits["servers"].setdefault(str(guild_id), {})

def get_global_credits():
    return user_credits.setdefault("global", {})

def get_tourney_wins():
    return user_credits.setdefault("tourney_wins", {})

def add_tourney_win(user_id):
    tourney = get_tourney_wins()
    tourney[str(user_id)] = tourney.get(str(user_id), 0) + 1
    
def save_credits():
    with open(WIN_FILE, "w") as f:
        json.dump(user_credits, f)

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user}")
    try:
        synced = await bot.tree.sync()  # 🔹 Global sync (remove guild)
        print(f"✅ Synced {len(synced)} commands globally.")
    except Exception as e:
        print(f"❌ Failed to sync commands: {e}")

@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    try:
        guild_id = str(interaction.guild_id)

        # ✅ Check if a Mug-Off is already running in this server
        if guild_id in sessions and sessions[guild_id]["running"]:
            # Only block non-tournament mode games
            if not tournament_mode.get(guild_id, {}).get("active", False):
                await interaction.response.send_message(
                    "A Mug-Off is already running! Wait your turn, mug.", ephemeral=True
                )
                return

        # ✅ Tournament game number (server-specific)
        if tournament_mode.get(guild_id, {}).get("active", False):
            # Increment this server's game number
            tournament_mode[guild_id]["game_numbers"] += 1
            game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})"
        else:
            game_text = ""

        # ✅ Create session for this server
        sessions[guild_id] = {
            "players": [],
            "ranks": [],
            "running": True,
            "revived_roles": {},
            "revived_players": [],
            "immunity_rounds": {},
            "revenge_targets": {},
            "revival_enabled": random.random() < 0.15,
            "revived_once": False,
            "original_players": [],
            "used_revenge": set()
        }

        # Start message
        await interaction.response.send_message(
            f"💀 **MUG-OFF IS LIVE!{game_text}** 💀\n"
            "React with ⚔️ to join - you’ve got 60 seconds."
        )

        join_message = await interaction.original_response()
        await asyncio.sleep(1)
        await join_message.add_reaction("⚔️")

        # Call collector
        await collect_reactions(interaction, join_message, guild_id)

    except Exception as e:
        print(f"[ERROR] mugoff crashed: {e}")
        if not interaction.response.is_done():
            await interaction.response.send_message("❌ Mug-Off crashed. Check logs.", ephemeral=True)

async def run_mugoff(channel, guild_id):
    # Track round number across revivals
    if "round_num" not in sessions[guild_id]:
        sessions[guild_id]["round_num"] = 1
    round_num = sessions[guild_id]["round_num"]

    # 🎯 NEW: Select chapter based on mode
    if tournament_mode.get(guild_id, {}).get("active", False):
        current_chapter = random.choice(tournament_chapters) if tournament_chapters else "Tournament Bragging Rights"
    else:
        current_chapter = random.choice(normal_chapters) if normal_chapters else "The VU Vanity"

    # 🎯 NEW: Jump Link
    jump_link = f"[👉 **slide in**]({channel.jump_url})"

    # 🎯 NEW: Send Prize Pool Embed before starting game logic
    if tournament_mode.get(guild_id, {}).get("active", False):
        embed = discord.Embed(
            title=f"💰 Mug-Off Prize Pool 💰 (Game {round_num})",
            color=discord.Color.gold()
        )
        embed.add_field(name="Number of participants", value=len(sessions[guild_id]["players"]), inline=False)
        embed.add_field(name="Chapter", value=current_chapter, inline=False)
        embed.add_field(name="Winner's Prize", value="1,000 VU Credits 🪙", inline=False)
        embed.add_field(
            name="Bragging Rights",
            value=" Tournament victories will be etched in the Hall of Fame. Win it or be forgotten!",
            inline=False
        )
    else:
        embed = discord.Embed(
            title="💰 Mug-Off Prize Pool 💰",
            color=discord.Color.gold()
        )
        embed.add_field(name="Number of participants", value=len(sessions[guild_id]["players"]), inline=False)
        embed.add_field(name="Chapter", value=current_chapter, inline=False)
        prize = 50 * len(sessions[guild_id]["players"])
        embed.add_field(name="Winner's Prize", value=f"{prize} VU Credits 🪙", inline=False)

    await channel.send(embed=embed)

    delay = 3  # Start with 3 seconds

    # Shuffle pools once
    one_liner_pool = one_liners.copy(); random.shuffle(one_liner_pool)
    revive_pool = revive_banter.copy(); random.shuffle(revive_pool)

    solo_pool = solo_kills.copy(); random.shuffle(solo_pool)
    onekill_pool = one_kills.copy(); random.shuffle(onekill_pool)
    twokill_pool = two_kills.copy(); random.shuffle(twokill_pool)
    selfkill_pool = self_kills.copy(); random.shuffle(selfkill_pool)

    while len(sessions[guild_id]["players"]) > 1:
        await asyncio.sleep(delay)
        delay += 5

        roll = random.randint(1, 10)
        lines = []

        if roll == 1 and len(sessions[guild_id]["players"]) > 1:
            victim = random.choice(sessions[guild_id]["players"])
            role = sessions[guild_id]["revived_roles"].get(victim[0])

            if role == "spectral_camouflage" and random.random() < 0.5:
                await channel.send(f"🫥 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                continue

            line = random.choice(self_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"💥 {line}")

            if role == "double_trouble" and len(sessions[guild_id]["players"]) > 1:
                target = random.choice(sessions[guild_id]["players"])
                sessions[guild_id]["players"].remove(target)
                sessions[guild_id]["ranks"].insert(0, target)
                lines.append(f"💣 {victim[1]} went down swinging and took out {target[1]}!")

        elif roll <= 4 and len(sessions[guild_id]["players"]) > 2:
            killer = random.choice(sessions[guild_id]["players"])
            victims = random.sample([p for p in sessions[guild_id]["players"] if p != killer], 2)
            line = random.choice(two_kills).replace("[killer]", f"**{killer[1]}**") \
                                           .replace("[victim1]", f"~~{victims[0][1]}~~") \
                                           .replace("[victim2]", f"~~{victims[1][1]}~~")
            for v in victims:
                sessions[guild_id]["players"].remove(v)
                sessions[guild_id]["ranks"].insert(0, v)

            lines.append(f"🔪 {line}")

        elif roll <= 6 and len(sessions[guild_id]["players"]) > 2:
            killer = random.choice(sessions[guild_id]["players"])
            victim = random.choice([p for p in sessions[guild_id]["players"] if p != killer])
            role = sessions[guild_id]["revived_roles"].get(victim[0])

            if role == "delulu_shield":
                remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 2)
                if remaining > 0:
                    sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                    await channel.send(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**!")
                    continue

            if role == "spectral_camouflage" and random.random() < 0.5:
                await channel.send(f"🫥 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                continue

            line = random.choice(one_kills).replace("[killer]", f"**{killer[1]}**").replace("[victim]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)

            lines.append(f"⚔️ {line}")
            sessions[guild_id]["revenge_targets"][victim[0]] = killer

        if "revived" in locals():
            revived_role = sessions[guild_id]["revived_roles"].get(revived[0])
            if revived_role == "petty_avenger" and revived[0] not in sessions[guild_id]["used_revenge"]:
                target = sessions[guild_id]["revenge_targets"].get(revived[0])
                if target:
                    target_player = next((p for p in sessions[guild_id]["players"] if p[0] == target[0]), None)
                    if target_player:
                        sessions[guild_id]["players"].remove(target_player)
                        sessions[guild_id]["ranks"].insert(0, target_player)
                        sessions[guild_id]["used_revenge"].add(revived[0])
                        await channel.send(
                            f"🗡️ **{revived[1]}** came back swinging with **Petty Avenger** and mugged off **{target_player[1]}** for revenge!"
                        )

        if "revived" in locals():
            revived_role = sessions[guild_id]["revived_roles"].get(revived[0])
            if revived_role == "double_trouble" and len(sessions[guild_id]["players"]) > 1:
                target = random.choice([p for p in sessions[guild_id]["players"] if p != revived])
                sessions[guild_id]["players"].remove(target)
                sessions[guild_id]["ranks"].insert(0, target)
                lines.append(f"💣 {revived[1]} went down swinging and took out {target[1]}!")

        if len(lines) == 0 and len(sessions[guild_id]["players"]) > 1:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(solo_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"☠️ {line}")

        if not lines:
            lines.append("🤷 The roast ran out of juice. Someone still got mugged, silently.")

        await channel.send(embed=discord.Embed(
            title=f"__**Clapback {round_num}**__",
            description="\n".join(lines),
            color=discord.Color.dark_purple()
        ))
        sessions[guild_id]["round_num"] += 1
        round_num = sessions[guild_id]["round_num"]

    # Revival chance after rounds
    if "revived" not in sessions[guild_id] and random.random() < 0.15 and len(sessions[guild_id]["ranks"]) > 0:
        await asyncio.sleep(10)

        revived = random.choice(sessions[guild_id]["ranks"])
        sessions[guild_id]["ranks"].remove(revived)
        sessions[guild_id]["players"].append(revived)
        sessions[guild_id]["revived"] = revived

        role = assign_random_role(revived)
        sessions[guild_id]["revived_roles"][revived[0]] = role
        sessions[guild_id]["revived_players"].append(revived)

        banter_line = random.choice(revive_banter).replace("[player]", f"**{revived[1]}**")

        await channel.send(embed=discord.Embed(
            title="⚡ BACK FROM THE DEAD ⚡",
            description=f"{banter_line}\n\n🧩 They've returned with a special role: `{role.replace('_', ' ').title()}`",
            color=discord.Color.magenta()
        ))

    # Declare winner
    champ = sessions[guild_id]["players"][0]
    sessions[guild_id]["ranks"].append(champ)

    if tournament_mode.get("active", False):
        total_prize = 1000
        add_tourney_win(champ[0])
        save_credits()
    else:
        total_prize = len(sessions[guild_id]["ranks"]) * 50

    global_credits = get_global_credits()
    server_credits = get_server_credits(guild_id)

    global_credits[str(champ[0])] = global_credits.get(str(champ[0]), 0) + total_prize
    server_credits[str(champ[0])] = server_credits.get(str(champ[0]), 0) + total_prize
    save_credits()

    member = discord.utils.get(channel.guild.members, display_name=champ[1])
    champ_mention = member.mention if member else champ[1]

    await announce_winner(channel, champ_mention, total_prize, guild_id, champ)

    # ✅ Clear session after winner so next game can start
    sessions.pop(guild_id, None)

async def collect_reactions(interaction, join_message, guild_id):
    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION
    warned_30 = False
    warned_15 = False

    # ✅ Build game_text only for tournaments in this server
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})"
    else:
        game_text = ""

    countdown_teasers = random.sample(one_liners, 2)

    def check(reaction, user):
        # ✅ Make sure the reaction is only from this server's join message
        return (
            reaction.message.id == join_message.id and
            str(reaction.emoji) == "⚔️" and
            not user.bot and
            reaction.message.guild.id == int(guild_id)   # ✅ Only same server
        )

    while discord.utils.utcnow().timestamp() < end_time:
        remaining = int(end_time - discord.utils.utcnow().timestamp())
        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=2, check=check)
            # Add players only for this server
            if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                sessions[guild_id]["players"].append((user.id, user.display_name))
        except asyncio.TimeoutError:
            pass
      
        # 30-second warning
        if not warned_30 and 15 < remaining <= 30 and len(sessions[guild_id]["players"]) >= 2:
            warned_30 = True
            title = "⏱ 30 Seconds Left!"
            if tournament_mode.get(guild_id, {}).get("active", False):
                title += f" {game_text}"

            jump_url = join_message.jump_url

            # Jump link at bottom
            description = f"{countdown_teasers[0]}\n\n⬇️ **Slide in here:**\n{jump_url}"

            await interaction.channel.send(embed=discord.Embed(
                title=title,
                description=description,
                color=discord.Color.orange()
            ))

        # 15-second warning
        if not warned_15 and remaining <= 15 and len(sessions[guild_id]["players"]) >= 2:
            warned_15 = True
            title = "⏱ 15 Seconds Remaining!"
            if tournament_mode.get(guild_id, {}).get("active", False):
                title += f" {game_text}"

            jump_url = join_message.jump_url

            # Jump link at bottom
            description = f"{countdown_teasers[1]}\n\n⬇️ **Slide in here:**\n{jump_url}"

            await interaction.channel.send(embed=discord.Embed(
                title=title,
                description=description,
                color=discord.Color.red()
            ))


    # If not enough players in this server
    if len(sessions[guild_id]["players"]) <= 1:
        await interaction.channel.send(embed=discord.Embed(
            title="🪞 Not Enough Mugs to Rinse",
            description="You can’t have a mug-off with just one poser. Grab a few more delulus first.",
            color=discord.Color.greyple()
        ))
        sessions[guild_id]["running"] = False
        return

    await interaction.channel.send(f"✅ Players locked in. Let’s mug ‘em off!{game_text}")
    await asyncio.sleep(5)

    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()

    try:
        # Run the game only for this server
        await run_mugoff(interaction.channel, guild_id)
    except Exception as e:
        await interaction.channel.send(f"❌ Mug-Off crashed: `{e}`")
        print(f"[Mug-Off Error] {e}")

def get_tourney_wins():
    return user_credits.setdefault("tourney_wins", {})

def add_tourney_win(user_id):
    wins = get_tourney_wins()
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1

# ✅ Place this just below:
async def register_tourney_win(channel, champ, guild_id):
    if tournament_mode["active"]:
        add_tourney_win(champ[0])
        save_credits()

    # Mention the winner if possible
    member = discord.utils.get(channel.guild.members, display_name=champ[1])
    champ_mention = member.mention if member else champ[1]

    final_flairs = [
        {"title": "😮‍💨 Final Word", "color": discord.Color.dark_gold()},
        {"title": "👑 Delulu Reigns", "color": discord.Color.gold()},
        {"title": "🫥 The Last Roast", "color": discord.Color.dark_gray()},
        {"title": "🔥 One Mug to Rule Them All", "color": discord.Color.red()},
        {"title": "🎯 The Ultimate Clapback", "color": discord.Color.purple()},
        {"title": "🧼 Wiped Clean", "color": discord.Color.teal()},
        {"title": "📣 Last Laugh", "color": discord.Color.orange()},
        {"title": "🧠 Delulu Level: MAX", "color": discord.Color.blurple()},
        {"title": "🧃 All Juice, No Survivors", "color": discord.Color.green()},
        {"title": "🧊 Cold Flex Delivered", "color": discord.Color.blue()}
    ]

    flair = random.choice(final_flairs)
    final_burn = random.choice(winner_burns).replace("[player]", champ_mention)

    await channel.send(embed=discord.Embed(
        title=flair["title"],
        description=final_burn,
        color=flair["color"]
    ))

    sessions[guild_id]["running"] = False

async def announce_winner(channel, champ_mention, total_prize, guild_id, champ):
    # Tournament Mode
    if tournament_mode.get(guild_id, {}).get("active", False):
        total_prize = 1000  # fixed prize
        add_tourney_win(champ[0])

        # Tournament: show wins inline on winner card
        tourney_wins = get_tourney_wins()
        wins = tourney_wins.get(str(champ[0]), 0)
        extra_line = f"\n**Tournament Wins:** {wins} 🏆"
    else:
        extra_line = ""

    # Winner Card Embed
    await channel.send(embed=discord.Embed(
        title="💪 __WINNER!__",
        description=f"{champ_mention} 🎉\n\n**Reward:** {total_prize} 💸{extra_line}",
        color=discord.Color.green()
    ))

    # ---------------------------
    # Wrap-up section
    # ---------------------------
    if not tournament_mode.get(guild_id, {}).get("active", False):
        # Normal games: show Top Rinsers
        top_rinsers = sessions[guild_id]["ranks"][-3:]
        top_text = "\n".join(
            f"🥇 {r[1]}" if i == 2 else f"🥈 {r[1]}" if i == 1 else f"🥉 {r[1]}"
            for i, r in enumerate(reversed(top_rinsers))
        )
        await channel.send(embed=discord.Embed(
            title="🔥 Top Rinsers 👌",
            description=top_text,
            color=discord.Color.orange()
        ))

    else:
        # Tournament: Show Unflushables, Champs, and Final Results
        tourney = get_tourney_wins()

        # 1️⃣ The Unflushables (wins only)
        unflushables_embed = discord.Embed(
            title="🚽 The Unflushables",
            color=discord.Color.red()
        )
        for user_id, wins in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
            member = channel.guild.get_member(int(user_id))
            if member:
                unflushables_embed.add_field(
                    name=f"{member.display_name}",
                    value=f"{wins} MugWar win(s)",  # ✅ Wins only, no credits
                    inline=False
                )
        await channel.send(embed=unflushables_embed)

        # 2️⃣ Top 3 MugWar Champs (wins only)
        champs_embed = discord.Embed(
            title="🏆 Top 3 MugWar Champs",
            color=discord.Color.gold()
        )
        top_3 = sorted(tourney.items(), key=lambda x: x[1], reverse=True)[:3]
        for user_id, wins in top_3:
            member = channel.guild.get_member(int(user_id))
            if member:
                champs_embed.add_field(
                    name=f"{member.display_name}",
                    value=f"{wins} MugWar win(s)",
                    inline=False
                )
        await channel.send(embed=champs_embed)

        # 3️⃣ MugWar Tournament Results (wins + total credits)
        results_embed = discord.Embed(
            title="📜 MugWar Tournament Results",
            color=discord.Color.blue()
        )
        for user_id, wins in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
            member = channel.guild.get_member(int(user_id))
            if member:
                credits = wins * 1000  # ✅ Total credits only in this box
                results_embed.add_field(
                    name=f"{member.display_name}",
                    value=f"{wins} MugWar win(s) — **{credits} credits**",
                    inline=False
                )
        await channel.send(embed=results_embed)

        # 4️⃣ Final "MugWar is officially over" message with old line
        await channel.send(embed=discord.Embed(
            title="✅ MugWar is officially over",
            description=(
                "Legends were made, most likely sheer dumb luck. 😏\n"
                "🏆 Winners, don’t get comfy. Drop @MikeyMoon a message on VU to claim "
                "your shiny prizes before they mysteriously vanish like VU relationships after one photostream post."
            ),
            color=discord.Color.dark_green()
        ))

                # Reset tourney wins after displaying results (optional)
        reset_tourney_wins()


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
    await interaction.response.send_message(
        embed=discord.Embed(
            title="📚 Command Menu",
            description=help_text,
            color=discord.Color.red()
        ),
        ephemeral=True
    )
    
@bot.tree.command(name="halloffame", description="Show top braggers in this server")
async def halloffame(interaction: discord.Interaction):
    guild_id = str(interaction.guild_id)
    scores = user_credits.get("servers", {}).get(guild_id, {})

    if not scores:
        await interaction.response.send_message("No braggers in this server yet. Still a dry feed.", ephemeral=True)
        return

    top = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:10]

    leaderboard_text = ""
    for i, (uid, coins) in enumerate(top, start=1):
        try:
            member = interaction.guild.get_member(int(uid))
            if member:
                name = member.display_name
            else:
                user = await bot.fetch_user(int(uid))
                name = user.name
        except:
            name = f"<@{uid}>"

        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        leaderboard_text += f"{medal} {name} — {coins} 💸\n"

    await interaction.response.send_message(embed=discord.Embed(
        title="🧠 Delulu Legends",
        description=leaderboard_text,
        color=discord.Color.gold()
    ))

@bot.tree.command(name="globalhalloffame", description="Show global top braggers")
async def globalhalloffame(interaction: discord.Interaction):
    scores = user_credits.get("global", {})
    if not scores:
        await interaction.response.send_message("No one's bragged globally yet. The world is still sane.", ephemeral=True)
        return

    top = sorted(scores.items(), key=lambda x: x[1], reverse=True)[:10]

    leaderboard_text = ""
    for i, (uid, coins) in enumerate(top, start=1):
        try:
            user = await bot.fetch_user(int(uid))
            name = user.name
        except:
            name = f"<@{uid}>"
        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"{i}."
        leaderboard_text += f"{medal} {name} — {coins} 💸\n"

    embed = discord.Embed(
        title="📆 Mug-Off Elite",
        description=leaderboard_text,
        color=discord.Color.blurple()
    )

    await interaction.response.send_message(embed=embed, ephemeral=False)

# ✅ Send the embed, public
    await interaction.response.send_message(embed=embed, ephemeral=False)

@bot.tree.command(name="delulumeter", description="Check your total Mug-Off flex stats")
async def delulumeter(interaction: discord.Interaction):
    user_id = str(interaction.user.id)

    # Mug-Off Wins (accumulated from tournament wins)
    total_wins = user_credits.get("tourney_wins", {}).get(user_id, 0)

    # Bragging coins (stored in global user_credits)
    brag_coins = user_credits.get("global", {}).get(user_id, 0)

    embed = discord.Embed(
        title="🧠 Delulu Meter: Maxing Out the Madness",
        description=(
            f"**Your Total Mug-Off Wins:** {total_wins} 🏆\n"
            f"**Total Bragging Coins Earned:** {brag_coins} 💸\n\n"
            "No filters. No facts. Just full-blown delusion.\n\n"
           
            "🛠️ *This is a Beta Bot. Expect chaos, bugs, and unnecessary drama.*"
        ),
        color=discord.Color.purple()
    )

    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="mugwar_on", description="Start a new tournament")
async def mugwar_on(interaction: discord.Interaction):
    try:
        guild_id = str(interaction.guild_id)

        # Initialize tournament for this guild only
        tournament_mode[guild_id] = {
            "active": True,
            "game_numbers": 0
        }

        await interaction.response.send_message(
            "🎯 Mug-War Tournament is now **ACTIVE**! Let the chaos begin."
        )

    except Exception as e:
        import traceback
        error_details = "".join(traceback.format_exception_only(type(e), e))
        print(f"[ERROR] mugwar_on crashed: {e}")
        if not interaction.response.is_done():
            await interaction.response.send_message(
                f"❌ MugWar On crashed:\n```{error_details}```",
                ephemeral=True
            )


@bot.tree.command(name="mugwar_off", description="End the current tournament and show final results")
async def mugwar_off(interaction: discord.Interaction):
    try:
        guild_id = str(interaction.guild_id)

        # ✅ Check if this server has an active tournament
        if guild_id not in tournament_mode or not tournament_mode[guild_id]["active"]:
            await interaction.response.send_message(
                "⚠️ No active MugWar tournament in this server.", ephemeral=True
            )
            return

        # Mark the tournament as inactive only for this server
        tournament_mode[guild_id]["active"] = False
        tournament_mode[guild_id]["game_numbers"] = 0

        tourney = get_tourney_wins()
        if not tourney or all(v == 0 for v in tourney.values()):
            await interaction.response.send_message("📉 MugWar ended, but no one scored a win.", ephemeral=False)
            return

        sorted_winners = sorted(tourney.items(), key=lambda x: x[1], reverse=True)

        top3_text = ""
        full_ranking_text = ""
        for i, (uid, wins) in enumerate(sorted_winners, start=1):
            try:
                user = await bot.fetch_user(int(uid))
                name = user.mention
            except:
                name = f"<@{uid}>"

            line = f"{i}. {name} — {wins} MugWar win(s)\n"
            if i == 1:
                line = f"🥇 {name} — {wins} MugWar win(s)\n"
            elif i == 2:
                line = f"🥈 {name} — {wins} MugWar win(s)\n"
            elif i == 3:
                line = f"🥉 {name} — {wins} MugWar win(s)\n"

            if i <= 3:
                top3_text += line
            full_ranking_text += line

        await interaction.response.send_message(embed=discord.Embed(
            title="🏆 Top 3 MugWar Champs",
            description=top3_text if top3_text else "No winners recorded.",
            color=discord.Color.green()
        ))

        await interaction.channel.send(embed=discord.Embed(
            title="📊 MugWar Tournament Results",
            description=full_ranking_text,
            color=discord.Color.blurple()
        ))

        user_credits["tourney_wins"] = {}  # Reset tourney wins globally for the next war
        save_credits()

        await interaction.channel.send(embed=discord.Embed(
            title="✅ MugWar is officially over",
            description="Legends were made, most likely sheer dumb luck. 😏\n\n"
                        "Winners, don’t get too cosy. Drop @MikeyMoon a DM on VU to claim your shiny prizes before they mysteriously disappear, like a VU relationship after one matching post on feed.",
            color=discord.Color.green()
        ))

    except Exception as e:
        import traceback
        error_details = "".join(traceback.format_exception_only(type(e), e))
        print(f"[ERROR] mugwar_off crashed: {e}")
        if not interaction.response.is_done():
            await interaction.response.send_message(
                f"❌ MugWar Off crashed:\n```{error_details}```",
                ephemeral=True
            )
@bot.tree.command(name="submit_banter", description="Submit your own banter line for Mug-Off")
@app_commands.describe(banter="Enter your Mug-Off banter line")
async def submit_banter(interaction: discord.Interaction, banter: str):
    if len(banter) < 10:
        await interaction.response.send_message("❌ Banter too short. Give us something with more bite.", ephemeral=True)
        return

    try:
        with open("submitted_banter.txt", "a", encoding="utf-8") as f:
            f.write(f"{banter}\n")
        await interaction.response.send_message("✅ Cheers! Your banter’s been lobbed into the chaos pile for review.", ephemeral=True)
    except Exception as e:
        await interaction.response.send_message("⚠️ Couldn’t save your banter. Blame the tech gremlins.", ephemeral=True)
        print(f"[ERROR] Banter submit: {e}")

try:
    bot.run(TOKEN)
except Exception as e:
    print(f"❌ BOT CRASHED: {e}")
