import discord
from discord import app_commands
from discord.ext import commands
import random
import asyncio
import json
import os

TOKEN = os.getenv("DISCORD_TOKEN")
TEST_GUILD = discord.Object(id=1393133787629752464)
WIN_FILE = "wins.json"

if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r") as f:
        user_credits = json.load(f)
        user_credits = {int(k): v for k, v in user_credits.items()}
else:
    user_credits = {}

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

one_liners = [
    "Your loyalty’s faker than that sparkle filter you never turn off.",
    "Your lashes are thick, yeah, must be hiding all that main character syndrome.",
    "Your captions read like a breakup letter to your last follower, still no likes though.",
    "Your inbox is emptier than your friend list after a whisper scandal.",
    "Colder than a ghosted whisper, even your alt’s avoiding you.",
    "Your pose spam louder than your mic, still silent when it's time to back yourself.",
    "Your fit’s cheap, but not as budget as your backstory. ‘Born a baddie’? Behave.",
    "Dry feed, dry chat, dry vibe, moisturise your presence, babe.",
    "You lagged so hard your clapback buffered, still didn’t land.",
    "Discover would rather feature a headless torso in a bed than your 'handmade' outfit.",
    "That caption slapped, too bad your post didn’t. Potato-dress won again.",
    "Used the hashtag? Cute. So did 400 others, but only the glitch queen made it.",
    "You tried effort, they featured a JPEG with legs. Unlucky.",
    "Your fit said art, the algorithm said alt. Try again, love.",
    "You sacrificed dignity, tagged everyone, stayed the whole party, still flopped. That’s talent.",
    "You served, they swerved. Maybe crop your furniture next time.",
    "They preach diversity and picked the same NPC four times. Iconic.",
    "Your aesthetic was clean, their choice? Screenshot from 2016. Bit of nostalgia, innit.",
    "Effort: 100. Result: Got beat by a pixellated fishnet sock.",
    "Told you might get featured, and then they picked someone still loading. Painful.",
    "You smiled, you spun, you slayed, then got skipped harder than a crasher’s song queue.",
    "Why do glitchy posts win? Because drama beats drip, babe.",
    "Bias? Nah. You just didn’t lag hard enough to get noticed.",
    "Who’s up for emotional damage disguised as ‘game night’?",
    "Bring your ego to the front. It’s about to get clapped.",
    "Aw, don’t look sad now. You uploaded this mess willingly.",
    "Wanna be humbled or fully dismantled? We offer both.",
    "Hope you stretched, love, this roast don’t hold back.",
    "New pose, same delusion. Stunning work.",
    "Next up for the flex-to-flop pipeline.",
    "That banter? Expired. Like your shop’s last sale.",
    "Gonna cry or blame the co-host?",
    "Posting again? That’s brave after last time.",
    "Next poser for the bonfire of vanity.",
    "Who’s due a pixel-borne identity crisis?",
    "Who’s clout’s about to collapse faster than their alt’s backstory?",
    "That flex? Smelled like last week’s drama.",
    "Still spamming? Cute. We brought sarcasm.",
    "Your avatar’s hot. Your personality? Still on pending.",
    "WOC pickers ignoring you? Relatable. Try a full moon next time.",
    "Hope you came moisturised, cause the roast is dry and disrespectful.",
    "Still lurking? We see that 'seen 2 mins ago'.",
    "Spam harder. Mug-off faster. Math’s mathing.",
    "Pose spam so stiff I thought your avatar crashed.",
    "Back again? Must’ve lost your last shred of self-awareness.",
    "Clout-chasing with expired bait. Brave move.",
    "You posted 12 times today. We blocked you on principle.",
    "Here's your reminder: log off before the next mug lands.",
    "Alright, last roast, who wants to go out screaming?"
]

revive_banter = [
    "Came back like a wishlist request from 2009.",
    "Wasn't done flexing yet, now they’re back.",
    "Resurrected harder than a bugged outfit.",
    "Plot twist: you thought they were gone? Glitch says nope.",
    "Back like a party crasher with nothing to lose.",
    "Revived like someone just bought fake followers and felt unstoppable.",
    "Like a zombie alt account after a permaban, unhinged and unbothered.",
    "They left the room, but the lag kept them spiritually present.",
    "Brought back like your ex’s outfit from the dead catalog.",
    "Offline? Nah. Just farming pity likes on old posts.",
    "Returned stronger than a noob flexing with borrowed credits.",
    "Back like an unskippable intro ad, you didn’t ask, but here they are.",
    "Ghosted the squad, now reborn with a new username and same drama.",
    "More alive than someone fake-crashing their game to dodge hosting.",
    "Back from the digital abyss, and still wearing last year’s badge.",
    "Revived just to check if their selfie made the WOC feed… it didn’t.",
    "Got kicked, lagged, crashed, still came back with no mic and full sass.",
    "They vanished mid flex. Now they’re here with a new fit and unresolved trauma.",
    "Respawned like someone who just rage deleted their account… then re-logged in.",
    "Like that one friend who leaves the chat, then reacts to every message anyway."
]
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

def save_credits():
    with open(WIN_FILE, "w") as f:
        json.dump(user_credits, f)

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user}!")
    try:
        synced = await bot.tree.sync()
        print(f"✅ Synced {len(synced)} global command(s).")
    except Exception as e:
        print(f"❌ Error syncing commands: {e}")

@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    guild_id = interaction.guild_id
    if guild_id in sessions and sessions[guild_id]["running"]:
        await interaction.response.send_message("A Mug-Off is already running! Wait your turn, mug.", ephemeral=True)
        return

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
        "used_revenge": set()  # 🆕 added
    }
    await interaction.response.send_message("💀 **MUG-OFF IS LIVE!** 💀\nReact with ⚔️ to join - you’ve got 60 seconds.")
    join_message = await interaction.original_response()
    await join_message.add_reaction("⚔️")
    await collect_reactions(interaction, join_message, guild_id)


async def collect_reactions(interaction, join_message, guild_id):
    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION
    warned_30 = False  # 🛠️ added
    warned_15 = False  # 🛠️ added

    def check(reaction, user):
        return (
            reaction.message.id == join_message.id and
            str(reaction.emoji) == "⚔️" and
            not user.bot
        )

    while discord.utils.utcnow().timestamp() < end_time:
        remaining = int(end_time - discord.utils.utcnow().timestamp())

        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=2, check=check)
            if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                sessions[guild_id]["players"].append((user.id, user.display_name))
        except asyncio.TimeoutError:
            pass

        if not warned_30 and 15 < remaining <= 30 and len(sessions[guild_id]["players"]) >= 2:
            warned_30 = True
            await interaction.channel.send(embed=discord.Embed(
                title="⏳ 30 Seconds Left!",
                description=f"**{random.choice(one_liners)}**",
                color=discord.Color.orange()
        ))

        if not warned_15 and remaining <= 15 and len(sessions[guild_id]["players"]) >= 2:
            warned_15 = True
            await interaction.channel.send(embed=discord.Embed(
                title="⚠️ 15 Seconds Remaining!",
                description=f"**{random.choice(one_liners)}**",
                color=discord.Color.red()
        ))


    if len(sessions[guild_id]["players"]) <= 1:
        await interaction.channel.send(embed=discord.Embed(
            title="🪞 Not Enough Mugs to Rinse",
            description="You can’t have a mug-off with just one poser. Grab a few more delulus first.",
            color=discord.Color.greyple()
        ))
        sessions[guild_id]["running"] = False
        return

    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()

    await asyncio.sleep(10)  # 10-second cooldown before game start
  
    num_players = len(sessions[guild_id]["players"])
    total_prize = num_players * 10
    per_brag = 25

    await interaction.channel.send(embed=discord.Embed(
    title="💰 Mug-Off Prize Pool 💰",
    description=(f"**Number of participants:** {num_players}\n"
                 f"**Chapter:** The Vanity\n"
                 f"**Winner’s Prize:** {total_prize} Credits 💸\n"
                 f"**Brag Coins:** +100 per elimination ⚔️"),
    color=discord.Color.gold()
))

    await interaction.channel.send("Players locked in. Let’s mug ‘em off!")

    # 🔁 Re-scan reactions to make sure all players are counted
    msg = await interaction.channel.fetch_message(join_message.id)
    for reaction in msg.reactions:
        if str(reaction.emoji) == "⚔️":
            users = await reaction.users().flatten()
            for user in users:
                if not user.bot and not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                    sessions[guild_id]["players"].append((user.id, user.display_name))

      # Start the game
    # Start the game
    try:
        await interaction.channel.send("🛠 Starting Mug-Off logic...")  # 👈 ADD THIS
        await run_mugoff(interaction.channel, guild_id)
    except Exception as e:
        await interaction.channel.send(f"❌ Mug-Off crashed: `{e}`")
        print(f"[Mug-Off Error] {e}")


async def run_mugoff(channel, guild_id):
    use_combined_clapback = False
    combined_banter_pool = []
    
    round_num = 1
    delay = 3  # Start with 3 seconds
    brag_count = {}  # Tracks eliminations per user

    # Shuffle pools once
    clapback_pool = clapbacks.copy(); random.shuffle(clapback_pool)
    one_liner_pool = one_liners.copy(); random.shuffle(one_liner_pool)
    revive_pool = revive_banter.copy(); random.shuffle(revive_pool)

    solo_pool = solo_kills.copy(); random.shuffle(solo_pool)
    onekill_pool = one_kills.copy(); random.shuffle(onekill_pool)
    twokill_pool = two_kills.copy(); random.shuffle(twokill_pool)
    selfkill_pool = self_kills.copy(); random.shuffle(selfkill_pool)

    while len(sessions[guild_id]["players"]) > 1:
        await asyncio.sleep(delay)
        delay += 10

        # 👇 Get the dynamic clapback line
        if use_combined_clapback:
            if not combined_banter_pool:
                combined_banter_pool = solo_kills + one_kills + two_kills + self_kills
                random.shuffle(combined_banter_pool)
            clapback_line = combined_banter_pool.pop()
        else:
            if not clapback_pool:
                clapback_pool = clapbacks.copy()
                random.shuffle(clapback_pool)
            clapback_line = clapback_pool.pop()     

            # Auto-fill placeholders
            if 'killer' in locals():
                clapback_line = clapback_line.replace("[killer]", f"**{killer[1]}**")
            if 'victim' in locals():
                clapback_line = clapback_line.replace("[victim]", f"~~{victim[1]}~~")
            if 'victims' in locals():
                if len(victims) >= 2:
                    clapback_line = clapback_line.replace("[victim1]", f"~~{victims[0][1]}~~")
                    clapback_line = clapback_line.replace("[victim2]", f"~~{victims[1][1]}~~")
            if '[player]' in clapback_line and 'victim' in locals():
                clapback_line = clapback_line.replace("[player]", f"~~{victim[1]}~~")
      
            if not clapback_pool:
                clapback_pool = clapbacks.copy()
                random.shuffle(clapback_pool)
            clapback_line = clapback_pool.pop()

        roll = random.randint(1, 10)
        lines = []

        if roll == 1 and len(sessions[guild_id]["players"]) > 2:
            victim = random.choice(sessions[guild_id]["players"])
            role = sessions[guild_id]["revived_roles"].get(victim[0])

            # Spectral Camouflage — 50% dodge chance
            if role == "spectral_camouflage" and random.random() < 0.5:
                await channel.send(f"🫥 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                continue

            line = random.choice(self_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"💥 {line}")

            # Double Trouble — take another victim
            if role == "double_trouble" and len(sessions[guild_id]["players"]) > 1:
                target = random.choice(sessions[guild_id]["players"])
                sessions[guild_id]["players"].remove(target)
                sessions[guild_id]["ranks"].insert(0, target)
                lines.append(f"💣 {victim[1]} went down swinging and took out {target[1]}!")

        elif roll <= 4 and len(sessions[guild_id]["players"]) > 3:
            killer = random.choice(sessions[guild_id]["players"])
            victims = random.sample([p for p in sessions[guild_id]["players"] if p != killer], 2)
            line = random.choice(two_kills).replace("[killer]", f"**{killer[1]}**") \
                                           .replace("[victim1]", f"~~{victims[0][1]}~~") \
                                           .replace("[victim2]", f"~~{victims[1][1]}~~")
            for v in victims:
                sessions[guild_id]["players"].remove(v)
                sessions[guild_id]["ranks"].insert(0, v)

            brag_count[killer[0]] = brag_count.get(killer[0], 0) + 2
            lines.append(f"🔪 {line}")

        elif roll <= 6 and len(sessions[guild_id]["players"]) > 2:
            killer = random.choice(sessions[guild_id]["players"])
            victim = random.choice([p for p in sessions[guild_id]["players"] if p != killer])
            role = sessions[guild_id]["revived_roles"].get(victim[0])

            # Delulu Shield — immunity for 2 rounds
            if role == "delulu_shield":
                remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 2)
                if remaining > 0:
                    sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                    await channel.send(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**!")
                    continue

            # Spectral Camouflage — 50% dodge chance
            if role == "spectral_camouflage" and random.random() < 0.5:
                await channel.send(f"🫥 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                continue

            line = random.choice(one_kills).replace("[killer]", f"**{killer[1]}**").replace("[victim]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)

            brag_count[killer[0]] = brag_count.get(killer[0], 0) + 1
            lines.append(f"⚔️ {line}")

            sessions[guild_id]["revenge_targets"][victim[0]] = killer

        # 👉 Petty Avenger Revenge
        if "revived" in locals():
            role = sessions[guild_id]["revived_roles"].get(revived[0])
            if role == "petty_avenger" and revived[0] not in sessions[guild_id]["used_revenge"]:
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

        # 👉 Double Trouble after revival
        if "revived" in locals() and role == "double_trouble" and len(sessions[guild_id]["players"]) > 1:
            target = random.choice([p for p in sessions[guild_id]["players"] if p != revived])
            sessions[guild_id]["players"].remove(target)
            sessions[guild_id]["ranks"].insert(0, target)
            lines.append(f"💣 {revived[1]} went down swinging and took out {target[1]}!")

        # 👉 Fallback solo kill
        if len(lines) == 0 and len(sessions[guild_id]["players"]) > 1:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(solo_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"☠️ {line}")

        await channel.send(embed=discord.Embed(
            title=f"__**Clapback {round_num}**__",
            description="\n".join(lines),
            color=discord.Color.dark_purple()
        ))
        round_num += 1


    # ⚡ REVIVAL chance (only once per game)
    if "revived" not in sessions[guild_id] and random.random() < 0.15 and len(sessions[guild_id]["ranks"]) > 0:
        await asyncio.sleep(10)

        revived = random.choice(sessions[guild_id]["ranks"])
        sessions[guild_id]["ranks"].remove(revived)
        sessions[guild_id]["players"].append(revived)
        sessions[guild_id]["revived"] = revived

        # ✅ Assign a random role to the revived player
        role = assign_random_role(revived)
        sessions[guild_id]["revived_roles"][revived[0]] = role
        sessions[guild_id]["revived_players"].append(revived)

        # ✅ Use random IMVU-inspired revival banter
        banter_line = random.choice(revive_banter)
        if "[player]" in banter_line:
            banter_line = banter_line.replace("[player]", f"**{revived[1]}**")
        else:
            banter_line = f"**{revived[1]}** - {banter_line}"

        await channel.send(embed=discord.Embed(
            title="⚡ BACK FROM THE DEAD ⚡",
            description=f"{banter_line}\n\n🧩 They've returned with a special role: `{role.replace('_', ' ').title()}`",
            color=discord.Color.magenta()
        ))

        # 🔁 Continue the game after revival
        await run_mugoff(channel, guild_id)
        return



    # 🏆 WINNER declaration
    champ = sessions[guild_id]["players"][0]
    sessions[guild_id]["ranks"].append(champ)

    num_players = len(sessions[guild_id]["ranks"])
    total_prize = num_players * 25
    user_credits[champ[0]] = user_credits.get(champ[0], 0) + total_prize
    save_credits()

    member = discord.utils.get(channel.guild.members, display_name=champ[1])
    champ_mention = member.mention if member else champ[1]

    # Reward brag coins to all killers
    for uid, brags in brag_count.items():
        brag_coins = brags * 25
        user_credits[uid] = user_credits.get(uid, 0) + brag_coins


    await channel.send(embed=discord.Embed(
        title="💪 __WINNER!__",
        description=f"{champ_mention} 🎉\n\n**Reward:** {total_prize} 💸",
        color=discord.Color.green()
    ))

    # 🎖️ Top 3
    top_rinsers = sessions[guild_id]["ranks"][-3:]
    top_text = "\n".join([
        f"🥇 {r[1]}" if i == 2 else f"🥈 {r[1]}" if i == 1 else f"🥉 {r[1]}"
        for i, r in enumerate(reversed(top_rinsers))
    ])

    await channel.send(embed=discord.Embed(title="🔥 Top Rinsers 🔥", description=top_text, color=discord.Color.orange()))
    sessions[guild_id]["running"] = False

# 🆘 Help command
@bot.tree.command(name="helpmate", description="Show all available commands")
async def helpmate(interaction: discord.Interaction):
    help_text = (
        "🧠 **Mug-Off Commands Guide**\n\n"
        "`/mugoff` - Start a Mug-Off game and rinse your friends.\n"
        "`/delulumeter` - Check your total wins and flex.\n"
        "`/halloffame` - See who's drowning in brag coins.\n"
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
            name = member.display_name if member else f"<@{uid}>"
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

    await interaction.response.send_message(
    embed=discord.Embed(
        title="📆 Global Hall of Fame",
        description=leaderboard_text,
        color=discord.Color.blurple()
    ),
    ephemeral=True
)

# 🏆 Win check
@bot.tree.command(name="delulumeter", description="Check your total wins and flex")
async def delulumeter(interaction: discord.Interaction):
    user_id = interaction.user.id
    wins = user_credits.get(user_id, 0)
    
    await interaction.response.send_message(
        embed=discord.Embed(
            title="🧠 Delulu Meter: Maxing Out the Madness",
            description=(
                f"**Your Total Mug-Off Wins:** {wins}\n"
                f"**Total Bragging Coins Earned:** {user_credits.get(user_id, 0)} 💸\n\n"
                "No filters. No facts. Just full-blown delusion.\n\n"
                "💰 Swap your bragging rights for VU Creds (min. 1k)\n"
                "🎩 Courtesy of the overdressed menace: MikeyMoon.\n\n"
                "🔧 *This is a Beta Bot. Expect chaos, bugs, and unnecessary drama.*"
            ),
            color=discord.Color.blurple()
        ),
        ephemeral=True
    )
  
try:
    bot.run(TOKEN)
except Exception as e:
    print(f"❌ BOT CRASHED: {e}")
