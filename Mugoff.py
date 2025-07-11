import discord
from discord import app_commands
from discord.ext import commands
import random
import asyncio
import json

# ==== BOT TOKEN ====
TOKEN = "MTM5MzEzMzc4NzYyOTc1MjQ2NA.GnXZYk.iEIpgW1QhK9xeMCXddk8M1003Zbo4C9X5PioAY"  # 🔑 Use your actual token!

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
        synced = await bot.tree.sync()
        print(f"Slash commands synced: {len(synced)}")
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
                if user.display_name not in sessions[guild_id]["players"]:
                    sessions[guild_id]["players"].append(user.display_name)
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
    per_kill = 10

    final_embed = discord.Embed(
        title="💰 Mug-Off Prize Pool 💰",
        description=(
            f"**Number of participants:** {num_players}\n"
            f"**Era:** The Vanity Era\n"
            f"**Prize:** {total_prize} VU Creds 💸\n"
            f"**Creds Per Kill:** {per_kill} VU Creds ⚔️"
        ),
        color=discord.Color.gold()
    )
    await interaction.channel.send(embed=final_embed)

    await interaction.channel.send(
        f"Players locked in: {', '.join(sessions[guild_id]['players'])}.\nLet’s mug ‘em off!"
    )
    await run_mugoff(interaction.channel, guild_id)

async def run_mugoff(channel, guild_id):
    round_num = 1

    while len(sessions[guild_id]["players"]) > 1:
        await asyncio.sleep(ELIMINATION_INTERVAL)
        roll = random.randint(1, 10)
        clapback_line = random.choice(clapbacks)
        lines = []

        if roll == 1 and len(sessions[guild_id]["players"]) > 2:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(self_kills).replace("[player]", victim)
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"💥 {line}")

        elif roll <= 4 and len(sessions[guild_id]["players"]) > 3:
            killer = random.choice(sessions[guild_id]["players"])
            victims = random.sample([p for p in sessions[guild_id]["players"] if p != killer], 2)
            line = random.choice(two_kills).replace("[killer]", killer).replace("[victim1]", victims[0]).replace("[victim2]", victims[1])
            sessions[guild_id]["players"].remove(victims[0])
            sessions[guild_id]["players"].remove(victims[1])
            sessions[guild_id]["ranks"].insert(0, victims[0])
            sessions[guild_id]["ranks"].insert(0, victims[1])
            lines.append(f"🔪 {line}")

        elif roll <= 6 and len(sessions[guild_id]["players"]) > 2:
            killer = random.choice(sessions[guild_id]["players"])
            victim = random.choice([p for p in sessions[guild_id]["players"] if p != killer])
            line = random.choice(one_kills).replace("[killer]", killer).replace("[victim]", victim)
            sessions[guild_id]["players"].remove(victim)
            sessions[guild_id]["ranks"].insert(0, victim)
            lines.append(f"⚔️ {line}")

        else:
            victim = random.choice(sessions[guild_id]["players"])
            line = random.choice(solo_kills).replace("[player]", victim)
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

    champ = sessions[guild_id]["players"][0]
    sessions[guild_id]["ranks"].append(champ)

    num_players = len(sessions[guild_id]["ranks"])
    total_prize = num_players * 5

    # If you want to mention the winner
    member = discord.utils.get(channel.guild.members, display_name=champ)
    champ_mention = member.mention if member else champ

    winner_embed = discord.Embed(
        title="👑 __WINNER!__",
        description=(
            f"{champ_mention} 🎉\n\n"
            f"**Reward:** {total_prize} 💸\n"
            f"*Prize can be swapped for VU Creds (minimum 1k) - courtesy of MikeyMoon*\n\n"
            f"**Total Players:** {num_players}"
        ),
        color=discord.Color.green()
    )
    await channel.send(embed=winner_embed)

    sessions[guild_id]["running"] = False

bot.run(TOKEN)