import discord
from discord import app_commands
from discord.ext import commands
import random
import asyncio
import json
import os

# Load token and optional test guild from environment
TOKEN = os.getenv("DISCORD_TOKEN")
GUILD_ID = int(os.getenv("DISCORD_GUILD_ID", 0))  # Optional test server

WIN_FILE = "wins.json"

# Load win tracking file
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

# Load banter lines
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
        if GUILD_ID:
            synced = await bot.tree.sync(guild=discord.Object(id=GUILD_ID))
            print(f"✅ Synced {len(synced)} command(s) to TEST GUILD.")
        else:
            synced = await bot.tree.sync()
            print(f"✅ Synced {len(synced)} global command(s).")
    except Exception as e:
        print(f"❌ Error syncing commands: {e}")

# 📚 Help command
@bot.tree.command(name="helpmate", description="Show all available commands")
async def helpmate(interaction: discord.Interaction):
    help_text = (
        "🧠 **Mug-Off Commands Guide**\n\n"
        "`/mugoff` - Start a Mug-Off game and rinse your friends.\n"
        "`/delulumeter` - Check your total wins and flex.\n"
        "`/helpmate` - Show this command guide.\n"
    )
    embed = discord.Embed(title="📚 Command Menu", description=help_text, color=discord.Color.red())
    await interaction.response.send_message(embed=embed, ephemeral=True)

# 📊 Wins checker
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

# ☕ Mug-Off trigger command
@bot.tree.command(name="mugoff", description="Start a Mug-Off game and rinse your friends")
async def mugoff(interaction: discord.Interaction):
    try:
        clap = random.choice(clapbacks)
        await interaction.response.send_message(f"☕ Mug-Off Started!\n\n{clap}")
    except Exception as e:
        print(f"❌ Error in /mugoff command: {e}")
        await interaction.response.send_message("Something went wrong in the Mug-Off. Blame the bot dev.", ephemeral=True)



bot.run(TOKEN)
