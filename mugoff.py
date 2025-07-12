import discord
from discord import app_commands
from discord.ext import commands
import random
import asyncio
import json

import os

TEST_GUILD = discord.Object(id=1393133787629752464)  # Replace with your actual server ID 

WIN_FILE = "wins.json"

# Load or initialize user credits
if os.path.exists(WIN_FILE):
    with open(WIN_FILE, "r") as f:
        user_credits = json.load(f)
        # Convert keys back to int (JSON saves them as str)
        user_credits = {int(k): v for k, v in user_credits.items()}
else:
    user_credits = {}


# ==== BOT TOKEN ====
TOKEN = "MTM5MzEzMzc4NzYyOTc1MjQ2NA.GnXZYk.iEIpgW1QhK9xeMCXddk8M1003Zbo4C9X5PioAY"  # Replace with Railway Secret or local .env

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)

sessions = {}
JOIN_DURATION = 60
ELIMINATION_INTERVAL = 5

with open("banter.json") as f:
    banter = json.load(f)

solo_kills = banter["solo"]
two_kills = banter["twokills"]
one_kills = banter["onekill"]
self_kills = banter["self"]

one_liners = [
    "The only thing smaller than your credits is your backbone…",
    "The only thing shinier than your avatar is your fake loyalty…",
    "The only thing thicker than your lashes is your drama…",
    "The only thing longer than your captions is your list of excuses…",
    "The only thing emptier than your inbox is your threat to leave…",
    "The only thing colder than my read receipts is your social life…",
    "The only thing louder than your pose spam is your silence when called out…",
    "The only thing cheaper than your look is your storyline…",
    "The only thing drier than your feed is your personality…",
    "The only thing worse than your lag is your banter — and that’s saying something…"
]

clapbacks = [
    "Who’s getting rinsed then, eh?",
    "Whose ego’s about to get proper battered?",
    "Don’t pout now, you asked for it.",
    "Who fancies a public mugging off today?",
    "Better grab a cuppa, this’ll sting.",
    "New pose, same cringe, mate.",
    "Who’s flex is next to flop?",
    "Dry banter? Allow it.",
    "Gonna cry or log off first?",
    "Same old feed spam, new roast incoming.",
    "Who’s next to get served cold?",
    "Less pose, more personality please.",
    "Who’s catching strays for fun?",
    "Who’s feed’s due a tidy up?",
    "Next poser up for a rinse.",
    "Bit muggy, innit?",
    "Who’s clout’s about to collapse?",
    "That flex? Tragic.",
    "Still spamming? Cute. Here’s your clapback.",
    "Your drip’s dripping with disappointment.",
    "WOC pickers ignoring you? We clocked it.",
    "Bring tissues, we’re not gentle.",
    "Who’s lurking? Come get your rinse.",
    "Spam harder, get mugged harder.",
    "Pose spam? I’ve seen better in Poundland.",
    "Who’s next on the chopping block then?",
    "Same flex, same roast. Boring.",
    "Got banter? Didn’t think so.",
    "Here’s your sign to log off, love.",
    "Alright, last rinse — who’s it gonna be?"
]

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user}!")
    try:
        await bot.tree.sync()
        print("🔁 Global slash commands synced.")
    except Exception as e:
        print(f"Error syncing commands: {e}")

@bot.tree.command(name="mugoff", description="Start a Mug-Off")
async def mugoff(interaction: discord.Interaction):
    guild_id = interaction.guild_id

    if guild_id in sessions and sessions[guild_id]["running"]:
        await interaction.response.send_message(
            "A Mug-Off is already running! Wait your turn, mug.", ephemeral=True)
        return

    sessions[guild_id] = {"players": [], "ranks": [], "running": True}

    await interaction.response.send_message(
        f"💀 **MUG-OFF IS LIVE!** 💀\nReact with ⚔️ to join — you’ve got 60 seconds."
    )

    join_message = await interaction.original_response()
    await join_message.add_reaction("⚔️")

    def check(reaction, user):
        return (
            reaction.message.id == join_message.id and
            str(reaction.emoji) == "⚔️" and
            not user.bot
        )

    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION

    async def collect_reactions():
        while discord.utils.utcnow().timestamp() < end_time:
            try:
                reaction, user = await bot.wait_for("reaction_add", timeout=JOIN_DURATION, check=check)
                # Store user as tuple (id, name)
                if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                    sessions[guild_id]["players"].append((user.id, user.display_name))
            except asyncio.TimeoutError:
                break

    bot.loop.create_task(collect_reactions())

    await asyncio.sleep(30)
    embed1 = discord.Embed(
        title="Mug-Off starting in 30 seconds...",
        description=random.choice(one_liners),
        color=discord.Color.blue()
    )
    await interaction.channel.send(embed=embed1)

    await asyncio.sleep(15)
    embed2 = discord.Embed(
        title="Mug-Off starting in 15 seconds...",
        description=random.choice(one_liners),
        color=discord.Color.blue()
    )
    await interaction.channel.send(embed=embed2)

    await asyncio.sleep(15)

    num_players = len(sessions[guild_id]["players"])
    total_prize = num_players * 10
    per_brag = 25

    final_embed = discord.Embed(
        title="💰 Mug-Off Prize Pool 💰",
        description=(
            f"**Number of participants:** {num_players}\n"
            f"**Chapter:** The Vanity\n"
            f"**Prize:** {total_prize} VU Creds 💸\n"
            f"**Creds Per Brag:** {per_brag} VU Creds ⚔️"
        ),
        color=discord.Color.gold()
    )
    await interaction.channel.send(embed=final_embed)

    await interaction.channel.send(
        f"Players locked in. Let’s mug ‘em off!"
    )
    await run_mugoff(interaction.channel, guild_id)

def save_credits():
    with open(WIN_FILE, "w") as f:
        json.dump(user_credits, f)


async def run_mugoff(channel, guild_id):
    round_num = 1

    # Delay before first clapback
    await asyncio.sleep(5)

    while len(sessions[guild_id]["players"]) > 1:
        if round_num > 1:
            await asyncio.sleep(10)  # 10s delay for second round onwards

        roll = random.randint(1, 10)
        clapback_line = random.choice(clapbacks)
        lines = []

        if roll == 1 and len(sessions[guild_id]["players"]) > 2:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(self_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"💥 {line}")

        # continue with the rest of your logic...

        elif roll <= 4 and len(sessions[guild_id]["players"]) > 3:
            killer = random.choice(sessions[guild_id]["players"])
            victims = random.sample([p for p in sessions[guild_id]["players"] if p != killer], 2)
            line = random.choice(two_kills)\
                .replace("[killer]", f"**{killer[1]}**")\
                .replace("[victim1]", f"~~{victims[0][1]}~~")\
                .replace("[victim2]", f"~~{victims[1][1]}~~")
            sessions[guild_id]["players"].remove(victims[0])
            sessions[guild_id]["players"].remove(victims[1])
            sessions[guild_id]["ranks"].insert(0, victims[0])
            sessions[guild_id]["ranks"].insert(0, victims[1])
            lines.append(f"🔪 {line}")

        elif roll <= 6 and len(sessions[guild_id]["players"]) > 2:
            killer = random.choice(sessions[guild_id]["players"])
            victim = random.choice([p for p in sessions[guild_id]["players"] if p != killer])
            line = random.choice(one_kills)\
                .replace("[killer]", f"**{killer[1]}**")\
                .replace("[victim]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"⚔️ {line}")

        else:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(solo_kills).replace("[player]", f"~~{victim[1]}~~")
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"☠️ {line}")

        embed = discord.Embed(
            title=f"__**Clapback {round_num}**__",
            description=f"{clapback_line}\n\n" + "\n".join(lines),
            color=discord.Color.dark_purple()
        )
        await channel.send(embed=embed)
        round_num += 1

# Revival chance (before winner declared)
if "revived" not in sessions[guild_id] and random.random() < 0.15:
    if len(sessions[guild_id]["ranks"]) > 0:
        revived = random.choice(sessions[guild_id]["ranks"])
        sessions[guild_id]["ranks"].remove(revived)
        sessions[guild_id]["players"].append(revived)
        sessions[guild_id]["revived"] = revived

        revival_embed = discord.Embed(
            title="⚡ I’m back, babes! ⚡",
            description=f"Looks like **{revived[1]}** wasn’t ready to log off just yet...\nThey’ve been revived and thrown back in!",
            color=discord.Color.magenta()
        )
        await channel.send(embed=revival_embed)

        return await run_mugoff(channel, guild_id)  # Restart loop with revived player included

    champ = sessions[guild_id]["players"][0]
    sessions[guild_id]["ranks"].append(champ)

    num_players = len(sessions[guild_id]["ranks"])  # << This must be aligned with the above
    total_prize = num_players * 5

    # ✅ Save to file
    user_credits[champ[0]] = user_credits.get(champ[0], 0) + total_prize
    save_credits()


    # If you want to mention the winner
    member = discord.utils.get(channel.guild.members, display_name=champ[1])
    champ_mention = member.mention if member else champ[1]


    winner_embed = discord.Embed(
        title="💪 __WINNER!__",
        description=(
            f"{champ_mention} 🎉\n\n"
            f"**Reward:** {total_prize} 💸\n"
            f"*Prize can be swapped for VU Creds (minimum 1k) - courtesy of MikeyMoon*\n\n"
            f"**Total Players:** {num_players}"
        ),
        color=discord.Color.green()
    )
        # Winner logic...
    await channel.send(embed=winner_embed)

    # Top Rinsers (moved inside async function)
    top_rinsers = sessions[guild_id]["ranks"][-3:] if len(sessions[guild_id]["ranks"]) >= 3 else sessions[guild_id]["ranks"]
    top_rinsers_text = "\n".join(
        [f"🥇 {r[1]}" if i == 2 else f"🥈 {r[1]}" if i == 1 else f"🥉 {r[1]}" for i, r in enumerate(reversed(top_rinsers))]
    )

    top_embed = discord.Embed(
        title="🔥 Top Rinsers 🔥",
        description=top_rinsers_text,
        color=discord.Color.orange()
    )
    await channel.send(embed=top_embed)

    # Revival chance (also should be inside the same function)
    if "revived" not in sessions[guild_id] and random.random() < 0.15:
        if len(sessions[guild_id]["ranks"]) > 0:
            revived = random.choice(sessions[guild_id]["ranks"])
            sessions[guild_id]["ranks"].remove(revived)
            sessions[guild_id]["players"].append(revived)
            sessions[guild_id]["revived"] = revived

            revival_embed = discord.Embed(
                title="⚡ BACK FROM THE DEAD ⚡",
                description=f"Looks like **{revived[1]}** wasn’t ready to log off just yet...\nThey’ve been revived and thrown back in!",                color=discord.Color.magenta()
            )
            await channel.send(embed=revival_embed)

    sessions[guild_id]["running"] = False

@bot.tree.command(name="helpmate", description="Show all available commands")
async def helpmate(interaction: discord.Interaction):
    help_text = (
        "🧠 **Mug-Off Commands Guide**\n\n"
        "`/mugoff` - Start a Mug-Off game and rinse your friends.\n"
        "`/delulumeter` - Check your total wins and flex.\n"
        "`/helpmate` - Show this command guide.\n"
    )

    embed = discord.Embed(
        title="📚 Command Menu",
        description=help_text,
        color=discord.Color.red()
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="delulumeter", description="Check your total wins and flex")
async def delulumeter(interaction: discord.Interaction):
    user_id = interaction.user.id
    wins = user_credits.get(user_id, 0)

    embed = discord.Embed(
        title="📊 Delulu Meter",
        description=f"You've got **{wins}** total wins. Keep flexin’.",
        color=discord.Color.blurple()
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


bot.run(TOKEN) 

