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

tournament_mode = {}
dark_mode = {}  # server-specific toggles for Dark Edition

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

with open("banter_adult.json", "r") as f:
    banter_adult = json.load(f)  # 👈 This is the one missing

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
    await bot.tree.sync()
    print(f"Logged in as {bot.user}")


    # 🔥 Load banter files here
    global banter, banter_adult
    with open("banter.json", "r", encoding="utf-8") as f:
        banter = json.load(f)
    with open("banter_adult.json", "r", encoding="utf-8") as f:
        banter_adult = json.load(f)

    try:
        synced = await bot.tree.sync()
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

        # ✅ Tournament or Dark Mode game number setup
        if tournament_mode.get(guild_id, {}).get("active", False) or dark_mode.get(str(guild_id), False):
            if "game_numbers" not in tournament_mode.get(guild_id, {}):
                tournament_mode[guild_id] = tournament_mode.get(guild_id, {})
                tournament_mode[guild_id]["game_numbers"] = 1
            else:
                tournament_mode[guild_id]["game_numbers"] += 1
            game_number = tournament_mode[guild_id]["game_numbers"]
            game_text = f" (Game {game_number})"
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
            "revival_enabled": True,
            "revive_count": 0,
            "max_revives": random.choices([0, 1, 2], weights=[0.4, 0.4, 0.2])[0],
            "original_players": [],
            "used_revenge": set(),
            "round_num": 1,
            "lines": []  # ✅ Initialize lines list to prevent unbound error
        }

        # Join prompt from correct banter source
        join_prompt = random.choice(
            banter_adult["join_prompt"] if dark_mode.get(str(guild_id), False) else banter["join_prompt"]
        )

        title_text = f"**MUG-OFF Time!** 🫸{game_text}"
        if dark_mode.get(str(guild_id), False):
            title_text = f"**MUG-OFF Time - AP Edition** 🫽{game_text}"

        await interaction.response.send_message(f"{title_text}\n{join_prompt}")

        join_message = await interaction.original_response()
        await asyncio.sleep(0)
        await join_message.add_reaction("⚔️")

        # Call collector
        await collect_reactions(interaction, join_message, guild_id)

        print(f"[DEBUG] Starting run_mugoff for guild {guild_id}")

        # ✅ START THE GAME AFTER JOIN TIME
        await asyncio.sleep(60)
        await run_mugoff(interaction.channel, guild_id)

    except Exception as e:
        print(f"[ERROR] mugoff crashed: {e}")
        if not interaction.response.is_done():
            await interaction.response.send_message("❌ Mug-Off crashed. Check logs.", ephemeral=True)



async def run_mugoff(channel, guild_id):
    guild_id = str(guild_id)  # Ensure it's a string
    clapback_count = 0  # ✅ Prevents unbound error
    lines = []  # ✅ Prevent 'lines' reference error

    # Tournament game number (for "Game X")
    if tournament_mode.get(guild_id, {}).get("active", False) or dark_mode.get(str(guild_id), False):
        if "game_numbers" not in tournament_mode.get(guild_id, {}):
            tournament_mode[guild_id] = tournament_mode.get(guild_id, {})
            tournament_mode[guild_id]["game_numbers"] = 1
        else:
            tournament_mode[guild_id]["game_numbers"] += 1
    
        game_number = tournament_mode[guild_id]["game_numbers"]
        game_text = f"(Game {game_number})"
    else:
        game_text = ""

    # Round number (for Clapback 1, Clapback 2, etc.)
    if "round_num" not in sessions[guild_id]:
        sessions[guild_id]["round_num"] = 1
    round_num = sessions[guild_id]["round_num"]
    # Select chapter based on mode
    if tournament_mode.get(guild_id, {}).get("active", False):
        current_chapter = random.choice(tournament_chapters) if tournament_chapters else "Tournament Bragging Rights"
    else:
        current_chapter = random.choice(normal_chapters) if normal_chapters else "The VU Vanity"
   
    print("DARK MODE DEBUG — guild_id:", guild_id)
    print("DARK MODE DEBUG — current dict:", dark_mode)

    # Select banter source (normal or dark edition)
    if dark_mode.get(str(guild_id), False):
        banter_source = banter_adult  # Dark Edition
    else:
        banter_source = banter  # Normal Edition
    
    # Send Prize Pool Embed
    # Select Prize Pool Embed
    if dark_mode.get(str(guild_id), False):
        embed = discord.Embed(
            title="💀 Prize Pool – Dark Edition",
            color=discord.Color.dark_magenta()
        )
        embed.add_field(
            name="Headcount",
            value=len(sessions[guild_id]["players"]),
            inline=False
        )
        embed.add_field(
            name="Disclaimer",
            value=random.choice(banter_source["prize_disclaimers"]),
            inline=False
        )
    
    elif tournament_mode.get(guild_id, {}).get("active", False):
        embed = discord.Embed(
            title=f"⚔️ Mug-OFF Prize Pool 💰 (Game {game_number})",
            color=discord.Color.gold()
        )
        embed.add_field(
            name="Headcount",
            value=len(sessions[guild_id]["players"]),
            inline=False
        )
        embed.add_field(
            name="Chapter",
            value=current_chapter,
            inline=False
        )
        embed.add_field(
            name="Winner's Prize",
            value="VU Creds",
            inline=False
        )
        embed.add_field(
            name="Bragging Rights",
            value=random.choice(
                banter_adult["bragging_rights"] if dark_mode.get(str(guild_id), False) else banter["bragging_rights"]
            )

        )
    
    else:
        prize = 50 * len(sessions[guild_id]["players"])
        embed = discord.Embed(
            title="⚔️ Mug-OFF Prize Pool",
            color=discord.Color.gold()
        )
        embed.add_field(
            name="Headcount",
            value=len(sessions[guild_id]["players"]),
            inline=False
        )
        embed.add_field(
            name="Chapter",
            value=current_chapter,
            inline=False
        )
        embed.add_field(
            name="Winner's Prize",
            value=f"{prize} VU Creds",
            inline=False
        )
    
    await channel.send(embed=discord.Embed(
        title=f"💥 Clapback {clapback_count} {game_text}",
        description="\n".join(lines),
        color=discord.Color.dark_purple()
    ))


    delay = 3  # Start with 3 seconds
    # 💀 Randomise kill emoji for this game
    kill_emojis = ["🩸", "💀", "🪦", "🔪", "🧨", "👻", "🎯", "🗡️", "💣", "🧤"]
    kill_emojis = random.choice(kill_emojis)

    # Randomly either show number left or player's name
    remaining = len(sessions[guild_id]["players"])
    random_player = random.choice(sessions[guild_id]["players"])[1]
    left_text = f"{remaining} players left" if random.random() < 0.7 else f"{random_player} left"
    
    # Final line format
    if 'line' in locals():
        final_line = f"{kill_emojis} {line} | {left_text}"
        lines.append(final_line)



     # Shuffle pools once based on banter source
    miss_pool = banter_source["clapback_miss"].copy(); random.shuffle(miss_pool)
    one_liners_pool = banter_source["one_liners"].copy(); random.shuffle(one_liners_pool)
    revive_pool = banter_source["revive_banter"].copy(); random.shuffle(revive_pool)
    solo_pool = banter_source["solo_kills"].copy(); random.shuffle(solo_pool)
    one_kill_pool = banter_source["one_kill"].copy(); random.shuffle(one_kill_pool)
    two_kills_pool = banter_source["two_kills"].copy(); random.shuffle(two_kills_pool)
    self_kill_pool = banter_source["self_kill"].copy(); random.shuffle(self_kill_pool)
    players_left_pool = banter_source["players_left"].copy(); random.shuffle(players_left_pool)
   

    clapback_count = 0  # initialize before loop
    
    while len(sessions[guild_id]["players"]) > 1:
        clapback_count += 1
        line = None  # Ensure 'line' always has a default value

        
        if len(sessions[guild_id]["players"]) < 5:
            await asyncio.sleep(5)  # delay only when <5 players
    
        lines = []

        if len(sessions[guild_id]["players"]) >= 20:
            clapbacks_this_round = 3
            max_eliminations = 7
        elif len(sessions[guild_id]["players"]) >= 10:
            clapbacks_this_round = 3
            max_eliminations = 3
        else:
            clapbacks_this_round = 2
            max_eliminations = 2


        # ✅ Add hard elimination limit
        max_eliminations = 3
        eliminations_this_round = 0
        lines = []  # collect clapback lines here    
        
        for _ in range(clapbacks_this_round):
            if len(sessions[guild_id]["players"]) <= 1:
                break  # Stop if game is almost over

            roll = random.randint(0, 10)
            if clapbacks_this_round > 1:
                await asyncio.sleep(8)

            line = None  # ensure line has a default value

            # --- Clapback Miss ---
            if roll == 0 and len(sessions[guild_id]["players"]) > 0:
                if not miss_pool:
                    miss_pool = banter_source["clapback_miss"].copy(); random.shuffle(miss_pool)
                target = random.choice(sessions[guild_id]["players"])
                name = target[1] if isinstance(target, tuple) else str(target)
                line = random.choice(miss_pool).replace("[player]", name).replace("[name]", name)
                lines.append(f"🤡 {line}")

            # --- Self Kill ---
            elif roll == 1 and len(sessions[guild_id]["players"]) >= 2:
                if not self_kill_pool:
                    self_kill_pool = banter_source["self_kills"].copy(); random.shuffle(self_kill_pool)
                victim = random.choice(sessions[guild_id]["players"])
                role = sessions[guild_id]["revived_roles"].get(victim[0])

                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(f"👻 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                    continue

                if role == "delulu_shield":
                    remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**!")
                        continue

                line = random.choice(self_kill_pool).replace("[player]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                lines.append(f"🔪 {line}")

            # --- Two Kills ---
            elif 2 <= roll <= 4 and len(sessions[guild_id]["players"]) >= 3:
                killer = random.choice(sessions[guild_id]["players"])
                victims = random.sample([p for p in sessions[guild_id]["players"] if p != killer], 2)
                line = random.choice(two_kills_pool).replace("[killer]", f"**{killer[1]}**") \
                    .replace("[victim1]", f"~~{victims[0][1]}~~") \
                    .replace("[victim2]", f"~~{victims[1][1]}~~") \
                    .replace("[victim]", f"~~{victims[0][1]}~~")
                for v in victims:
                    sessions[guild_id]["players"].remove(v)
                    sessions[guild_id]["ranks"].insert(0, v)
                lines.append(f"🪦 {line}")

            # --- One Kill ---
            elif 5 <= roll <= 6 and len(sessions[guild_id]["players"]) >= 2:
                if not one_kill_pool:
                    one_kill_pool = banter_source["one_kills"].copy(); random.shuffle(one_kill_pool)
                killer = random.choice(sessions[guild_id]["players"])
                victim = random.choice([p for p in sessions[guild_id]["players"] if p != killer])
                role = sessions[guild_id]["revived_roles"].get(victim[0])

                if role == "delulu_shield":
                    remaining = sessions[guild_id]["immunity_rounds"].get(victim[0], 0)
                    if remaining > 0:
                        sessions[guild_id]["immunity_rounds"][victim[0]] = remaining - 1
                        lines.append(f"🛡️ {victim[1]} dodged the mug with **Delulu Shield**!")
                        continue

                if role == "spectral_camouflage" and random.random() < 0.5:
                    lines.append(f"👻 {victim[1]} ghosted the mug-off with **Spectral Camouflage**!")
                    continue

                line = random.choice(one_kill_pool).replace("[killer]", f"**{killer[1]}**") \
                    .replace("[victim1]", f"~~{victim[1]}~~") \
                    .replace("[victim]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                lines.append(f"☠️ {line}")

            # --- Solo Kill Fallback ---
            elif len(sessions[guild_id]["players"]) > 1:
                victim = random.choice(sessions[guild_id]["players"])
                line = random.choice(solo_pool).replace("[player]", f"~~{victim[1]}~~")
                sessions[guild_id]["players"].remove(victim)
                sessions[guild_id]["ranks"].insert(0, victim)
                emoji = random.choice(kill_emojis)
                players_left = len(sessions[guild_id]["players"])
                lines.append(f"{emoji} | {line}")


        # Send the Clapback embed
        if lines:
            players_left = len(sessions[guild_id]["players"])
            lines.append(f"\n**Players Left: {players_left}**")
            
            await channel.send(embed=discord.Embed(
                title=f"💅 Clapback {clapback_count}",
                description="\n".join(lines),
                color=discord.Color.dark_purple()
            ))

        sessions[guild_id]["round_num"] += 1
        round_num = sessions[guild_id]["round_num"]
        
        # ✅ MULTI-REVIVAL LOGIC (based on player count & random max_revives)
        if round_num > 1 and (
            sessions[guild_id]["revive_count"] < sessions[guild_id]["max_revives"] and
            len(sessions[guild_id]["ranks"]) >= 2
        ):
            total_players = len(sessions[guild_id]["original_players"])
            eliminated_pool = sessions[guild_id]["ranks"][:5]
        
            if total_players > 10:
                revive_count = min(3, len(eliminated_pool))  # Up to 3
            else:
                revive_count = min(2, len(eliminated_pool))  # Up to 2
        
            revived_list = random.sample(eliminated_pool, k=revive_count)
            sessions[guild_id]["revive_count"] += 1
        
            revival_lines = []
        
            for revived in revived_list:
                if revived not in sessions[guild_id]["players"]:
                    sessions[guild_id]["players"].append(revived)
                    sessions[guild_id]["revived_players"].append(revived)
        
                    line = random.choice(revive_pool).replace("[player]", f"**{revived[1]}**")
                    revival_lines.append(f"🧟 {line}")
        
                    role = assign_random_role(revived)
                    sessions[guild_id]["revived_roles"][revived[0]] = role
        
                    if role == "delulu_shield":
                        sessions[guild_id]["immunity_rounds"][revived[0]] = 2
                    elif role == "petty_avenger":
                        last_killer = sessions[guild_id].get("last_killer")
                        if last_killer:
                            sessions[guild_id]["revenge_targets"][revived[0]] = last_killer
        
            if revival_lines:
                await channel.send(embed=discord.Embed(
                    title=random.choice(
                        banter_source.get("revive_titles", [
                            "🧟 Rise from the Dead",
                            "💀 Back from the Shadow Realm",
                            "🧬 Mug-Off Mutation",
                            "🌑 Return of the Rinsed",
                            "🧃 Too Juicy to Stay Down",
                            "☠️ Resurrection Rumble",
                            "🔁 Plot Twist: They're Back",
                            "🎭 Delulu Reloaded",
                            "👻 Ghosts Got Game",
                            "🪦 Woke Up and Chose Violence"
                        ])
                    ),
                    description="\n".join(revival_lines),
                    color=discord.Color.dark_green()
                ))

    
    # Winner burn and final announcement stay the same
    # Winner burn and final announcement
    champ = sessions[guild_id]["players"][0]  # get winner
    await asyncio.sleep(5)
    
    burn_line = random.choice(banter_source["winner_burns"]).replace("[player]", champ[1])
    
    # Show Game number only in Tournament or Dark Mode
    if tournament_mode.get(guild_id, {}).get("active", False) or dark_mode.get(str(guild_id), False):
        game_number = tournament_mode[guild_id]["game_numbers"]
        game_text = f"(Game {game_number})"
    else:
        game_text = ""
    
    # Embed colour
    embed_colour = discord.Color.dark_magenta() if dark_mode.get(str(guild_id), False) else discord.Color.orange()
    
    # Send winner announcement
    await channel.send(embed=discord.Embed(
        title=f"👑 Last Laugh {game_text}",
        description=burn_line,
        color=embed_colour
    ))
    
    await asyncio.sleep(5)
    
    champ = sessions[guild_id]["players"][0]
    sessions[guild_id]["ranks"].append(champ)
    
    # Set prize amount
    if tournament_mode.get(guild_id, {}).get("active", False):
        total_prize = 500
    else:
        total_prize = 1
    
    # Award credits
    global_credits = get_global_credits()
    server_credits = get_server_credits(guild_id)
    
    global_credits[str(champ[0])] = global_credits.get(str(champ[0]), 0) + total_prize
    server_credits[str(champ[0])] = server_credits.get(str(champ[0]), 0) + total_prize
    save_credits()
    
    member = discord.utils.get(channel.guild.members, display_name=champ[1])
    champ_mention = member.mention if member else champ[1]


    await announce_winner(channel, champ_mention, total_prize, guild_id, champ)

    sessions.pop(guild_id, None)


async def collect_reactions(interaction, join_message, guild_id):
    guild_id = str(guild_id)  # ensure string consistency
    end_time = discord.utils.utcnow().timestamp() + JOIN_DURATION
    warned_30 = False
    warned_15 = False

    # Tournament game text
    if tournament_mode.get(guild_id, {}).get("active", False):
        game_text = f" (Game {tournament_mode[guild_id]['game_numbers']})"
    else:
        game_text = ""

    banter_source = banter_adult if dark_mode.get(str(guild_id), False) else banter
    countdown_teasers = random.sample(banter_source["one_liners"], 2)


    def check(reaction, user):
        print(f"[DEBUG] Reaction from {user.display_name}: emoji={reaction.emoji}, message_id={reaction.message.id}, expected={join_message.id}")
        return (
            reaction.message.id == join_message.id
            and str(reaction.emoji) == "⚔️"
            and not user.bot
            and str(reaction.message.guild.id) == guild_id
        )

    while discord.utils.utcnow().timestamp() < end_time:
        remaining = int(end_time - discord.utils.utcnow().timestamp())

        print(f"[DEBUG] Checking 15s warning: remaining={remaining}")
        # 30s warning
        if not warned_30 and 15 < remaining <= 30 and len(sessions[guild_id]["players"]) >= 2:
            warned_30 = True
            await interaction.channel.send(embed=discord.Embed(
                title=f"⏰ 30 Seconds Left!{game_text}",
                description=f"{random.choice(banter_source['one_liners'])}\n\n🔷 **Slide in here:**\n{join_message.jump_url}",
                color=discord.Color.orange()
            ))
    
        # 15s warning
        if not warned_15 and remaining <= 15 and len(sessions[guild_id]["players"]) >= 2:
            warned_15 = True
            await interaction.channel.send(embed=discord.Embed(
                title=f"⏰ 15 Seconds Remaining!{game_text}",
                description=f"{random.choice(banter_source['one_liners'])}\n\n🔷 **Slide in here:**\n{join_message.jump_url}",
                color=discord.Color.red()
            ))
    
        try:
            reaction, user = await bot.wait_for("reaction_add", timeout=2, check=check)
            if not any(uid == user.id for uid, _ in sessions[guild_id]["players"]):
                sessions[guild_id]["players"].append((user.id, user.display_name))
                print(f"[JOIN] {user.display_name} joined the game on guild {guild_id}")
        except asyncio.TimeoutError:
            # ✅ Force break if timer already expired
            if discord.utils.utcnow().timestamp() >= end_time:
                print(f"[DEBUG] Forced break due to timeout expiry for guild {guild_id}")
                break
    print(f"[DEBUG] Timer expired. Ending join phase for guild {guild_id}") 
    # Cancel if not enough players
    if len(sessions[guild_id]["players"]) <= 1:
        await interaction.channel.send(embed=discord.Embed(
            title="🪞 Not Enough Mugs to Rinse",
            description="You can’t have a mug-off with just one poser. Grab a few more delulus first.",
            color=discord.Color.greyple()
        ))
        sessions[guild_id]["running"] = False
        return

    # Pick a random players_locked line from JSON
    locked_line = random.choice(banter_source["players_locked"])
    random_player = random.choice(sessions[guild_id]["players"])[1]
    locked_line = locked_line.replace("[player]", f"**{random_player}**")
    
    await interaction.channel.send(f"{locked_line} {game_text}")

    await asyncio.sleep(8)

    # Save original players and start game
    sessions[guild_id]["original_players"] = sessions[guild_id]["players"].copy()

    try:
        print(f"[DEBUG] Starting Mug-Off with players: {sessions[guild_id]['players']}")
        await run_mugoff(interaction.channel, guild_id)
    except Exception as e:
        await interaction.channel.send(f"❌ Mug-OFF crashed: `{e}`")
        print(f"[Mug-OFF Error] {e}")

def get_tourney_wins(guild_id=None):
    all_wins = user_credits.setdefault("tourney_wins", {})
    if guild_id:
        return all_wins.setdefault(str(guild_id), {})   # ✅ server-specific
    return all_wins

def add_tourney_win(user_id, guild_id):
    wins = get_tourney_wins(guild_id)   # ✅ get wins for this server
    wins[str(user_id)] = wins.get(str(user_id), 0) + 1

# ✅ Place this just below:
async def register_tourney_win(channel, champ, guild_id):
    if tournament_mode["active"]:
        add_tourney_win(champ[0], guild_id)   # ✅ Pass the guild_id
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
    if tournament_mode.get(guild_id, {}).get("active", False):
        total_prize = 500  # fixed prize
        add_tourney_win(champ[0], guild_id)


        tourney_wins = get_tourney_wins(guild_id)   # ✅ Fetch wins for the current server
        wins = tourney_wins.get(str(champ[0]), 0)
        extra_line = f"\n**Tournament Wins:** {wins} 🏆"
    else:
        extra_line = ""

    # Winner Card Embed (unchanged)
    await channel.send(embed=discord.Embed(
        title="💪 __WINNER!__",
        description=f"{champ_mention} 🎉\n\n**Reward:** {total_prize} 🪙{extra_line}",
        color=discord.Color.green()
    ))
    # --- Crown Holder (Tournament Mode only) ---
    if tournament_mode.get(guild_id, {}).get("active", False) or dark_mode.get(str(guild_id), False):
        crown_data = get_tourney_wins(guild_id)  # <-- renamed to avoid conflicts
        crown_lines = []
    
        for player_id, wins in crown_data.items():
            if wins > 0:  # Only players with wins
                member = channel.guild.get_member(int(player_id))
                name = member.display_name if member else f"Player {player_id}"
                crown_lines.append(f"**{name}** - {wins} win{'s' if wins > 1 else ''}")
    
        if crown_lines:
            await channel.send(embed=discord.Embed(
                title="👑 Crown Holder 👑",
                description="\n".join(crown_lines),
                color=discord.Color.purple()
            ))

    # Only show Top Rinsers in normal games
    if not tournament_mode.get(guild_id, {}).get("active", False):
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
        "`/dark_on` - Dark mode activated.\n"
        "`/dark_off` - End of Dark mode.\n"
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

    print(f"DEBUG tournament_mode: {tournament_mode}")

    
@bot.tree.command(name="dark", description="Toggle Dark Edition on/off")
async def dark(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)  # ← move this first
    current = dark_mode.get(guild_id, False)
    dark_mode[guild_id] = not current

    if dark_mode[guild_id]:
        await interaction.response.send_message("⚠️ Dark Mode is now **ON** for this server.")
    else:
        await interaction.response.send_message("🌕 Dark Mode is now **OFF** for this server.")


@bot.tree.command(name="mugwar_on", description="Start a new tournament")
async def mugwar_on(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)

    # Initialize tournament for this guild only
    tournament_mode[guild_id] = {
        "active": True,
        "game_numbers": 0
    }

    await interaction.response.send_message(
        #"🎯 Mug-War Tournament is now **ACTIVE**! Let the chaos begin."
        #"Mug-Off Tournament live! Cute won’t cut it — only the cruel win. 👑🔪"
        "🧪 Mug-Off Tournament **Test Mode** activated! Let the chaos begin."
    )

@bot.tree.command(name="mugwar_off", description="End the current MugWar Tournament")
async def mugwar_off(interaction: discord.Interaction):
    guild_id = str(interaction.guild.id)

    if not tournament_mode.get(guild_id, {}).get("active", False):
        await interaction.response.send_message("⚠️ No active tournament to end!", ephemeral=True)
        return

    tournament_mode[guild_id]["active"] = False

    # Retrieve tournament wins
    tourney = get_tourney_wins(guild_id)


    if not tourney:
        await interaction.response.send_message("No games played in this tournament.", ephemeral=True)
        return

    # 1️⃣ Top 3 MugWar Champs (wins only)
    champs_embed = discord.Embed(
        title="🏆 Top 3 MugWar Champs",
        color=discord.Color.gold()
    )
    top_3 = sorted(tourney.items(), key=lambda x: x[1], reverse=True)[:3]
    for user_id, wins in top_3:
        member = interaction.guild.get_member(int(user_id))
        if member:
            champs_embed.add_field(
                name=f"{member.display_name}",
                value=f"{wins} MugWar win(s)",
                inline=False
            )
    await interaction.channel.send(embed=champs_embed)

    # 2️⃣ MugWar Tournament Results (wins + credits)
    results_embed = discord.Embed(
        title="📜 MugWar Tournament Results",
        color=discord.Color.blue()
    )
    for user_id, wins in sorted(tourney.items(), key=lambda x: x[1], reverse=True):
        member = interaction.guild.get_member(int(user_id))
        if member:
            credits = wins * 500
            results_embed.add_field(
                name=f"{member.display_name}",
                value=f"{wins} MugWar win(s) — **{credits} VU Creds **",
                inline=False
            )
    await interaction.channel.send(embed=results_embed)

    # 3️⃣ Final message
   # await interaction.channel.send(embed=discord.Embed( 
     #   title="✅ MugWar is officially over",
      #  description=(
       #     "Legends were born… probably by accident, but we move. 😏\n"
        #    "🏆 Winners, DM @MikeyMoon on VU to collect your prizes "
        #    "before they vanish like half your L4L crew after one dry edit."
      #  ),
      #  color=discord.Color.dark_green()
 #   ))

    event_link = "https://discordapp.com/events/1389230859353325669/1402328966861291531"  # paste your server event link here
    
    # 📣 Send MugWar end message
    await interaction.channel.send(embed=discord.Embed(
        title="✅ MugWar is officially over",
        description=(
            "No crowns today, just drama testing. 🧃😏\n\n"
            "**Appreciate the rinse run, go flex that test win like it's canon. 😉 See you rinsed and ready for the next tournament.**\n"
            f"📅 [Click here to view the next tournament event]({event_link})"
        ),
        color=discord.Color.dark_green()
    ))
    
    # 🧼 Only clear wins if this server actually had a tournament
    if tournament_mode.get(guild_id, {}).get("active", False) is False:
        tourney.clear()
        save_tourney_wins(tourney)
    
    # ✅ Send tournament end confirmation
    await interaction.followup.send("✅ MugWar Tournament ended!", ephemeral=True)

@bot.tree.command(name="submit_banter", description="Submit your own banter line for Mug-Off")
@app_commands.describe(banter="Enter your Mug-Off banter line")
async def submit_banter(interaction: discord.Interaction, banter: str):
    if len(banter) < 10:
        await interaction.response.send_message("❌ Banter too short. Give us something with more bite.", ephemeral=True)
        return

    try:
        # Load existing JSON
        with open("submitted_banter.json", "r", encoding="utf-8") as f:
            data = json.load(f)

        # Save to the default "solo_kills" list (you can change category manually later)
        data["solo_kills"].append(banter)

        # Write back to JSON
        with open("submitted_banter.json", "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)

        await interaction.response.send_message("✅ Cheers! Your banter’s been submitted for review.", ephemeral=True)

    except Exception as e:
        await interaction.response.send_message("⚠️ Couldn’t save your banter. Blame the tech gremlins.", ephemeral=True)
        print(f"[ERROR] Banter submit: {e}")

try:
    bot.run(TOKEN)
except Exception as e:
    print(f"❌ BOT CRASHED: {e}")




























































































