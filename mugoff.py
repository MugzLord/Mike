import os
import asyncio
import random
import sqlite3
import re
import traceback
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

import aiohttp
import discord
from discord.ext import commands

# ------------- Config & env -------------

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN env var not set")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
if not OPENAI_API_KEY:
    print("WARNING: OPENAI_API_KEY not set. Mug-Off banter will fall back to basic lines.")

MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")
TOTAL_TOURNEY_GAMES = int(os.getenv("MUGOFF_TOTAL_GAMES", "10"))

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)

# ------------- Member Cache & Retrieval (CRITICAL STUCK FIX) -------------

member_name_cache = {}

async def pre_cache_members(guild, user_ids: List[int]):
    """Fetch all players once at the start to avoid rate-limit crashes during the game."""
    for uid in user_ids:
        await get_display_name(guild, uid)

async def get_display_name(guild, user_id):
    cache_key = f"{guild.id}-{user_id}"
    if cache_key in member_name_cache:
        return member_name_cache[cache_key]

    m = guild.get_member(user_id)
    if not m:
        try:
            m = await guild.fetch_member(user_id)
        except:
            return f"User_{user_id}"
    
    name = m.display_name
    member_name_cache[cache_key] = name
    return name

# ------------- DB helpers (NON-BLOCKING FIX USING BUILT-IN SQLITE) -------------

def _sync_init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS wins (
                guild_id INTEGER NOT NULL,
                user_id  INTEGER NOT NULL,
                wins     INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (guild_id, user_id)
            )
            """
        )
        con.commit()

async def init_db():
    await asyncio.to_thread(_sync_init_db)

def _sync_record_win(guild_id, user_id, amount):
    with sqlite3.connect(DB_PATH) as con:
        con.execute(
            """
            INSERT INTO wins (guild_id, user_id, wins)
            VALUES (?, ?, ?)
            ON CONFLICT(guild_id, user_id)
            DO UPDATE SET wins = wins + excluded.wins
            """,
            (guild_id, user_id, amount),
        )
        con.commit()

async def record_win(guild_id: int, user_id: int, amount: int = 1):
    await asyncio.to_thread(_sync_record_win, guild_id, user_id, amount)

def _sync_get_wins(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute("SELECT user_id, wins FROM wins WHERE guild_id=? ORDER BY wins DESC", (guild_id,))
        return [dict(row) for row in cur.fetchall()]

async def get_wins_for_guild(guild_id: int):
    return await asyncio.to_thread(_sync_get_wins, guild_id)

def _sync_clear_wins(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.execute("DELETE FROM wins WHERE guild_id=?", (guild_id,))
        con.commit()

async def clear_wins_for_guild(guild_id: int):
    await asyncio.to_thread(_sync_clear_wins, guild_id)

def _sync_get_games_played(guild_id):
    with sqlite3.connect(DB_PATH) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute("SELECT COALESCE(SUM(wins),0) AS total FROM wins WHERE guild_id=?", (guild_id,))
        row = cur.fetchone()
        return int(row["total"]) if row else 0

async def get_games_played(guild_id: int) -> int:
    return await asyncio.to_thread(_sync_get_games_played, guild_id)

# ------------- Per-guild config & runtime state -------------

@dataclass
class GuildConfig:
    tournament_mode: bool = False
    dark_mode: bool = False
    survival_mode: bool = False
    topic: str = ""
    news_channel_id: Optional[int] = None
    total_games: Optional[int] = None

guild_configs: Dict[int, GuildConfig] = {}

def get_guild_config(guild_id: int) -> GuildConfig:
    if guild_id not in guild_configs:
        guild_configs[guild_id] = GuildConfig()
    return guild_configs[guild_id]

news_channels: Dict[int, int] = {}
guild_news_context: Dict[int, str] = {}
chat_buffers: Dict[int, List[str]] = {}
MAX_CHAT_LINES = 20

revive_beggars: Dict[int, Set[int]] = {}
loudness_tracker: Dict[int, Dict[int, int]] = {}

# ------------- Game state -------------

@dataclass
class GameConfig:
    dark_mode: bool
    tournament_mode: bool
    survival_mode: bool
    topic: str
    total_tourney_games: int
    current_game_number: Optional[int] = None

@dataclass
class GameState:
    guild_id: int
    channel_id: int
    host_id: int
    config: GameConfig
    players: List[int] = field(default_factory=list)
    alive_ids: List[int] = field(default_factory=list)
    dead_ids: List[int] = field(default_factory=list)
    round_number: int = 0
    death_round: Dict[int, int] = field(default_factory=dict)
    revived_once: Set[int] = field(default_factory=set)
    revive_shield: Set[int] = field(default_factory=set)
    started: bool = False

active_games: Dict[int, GameState] = {}

# ------------- Utility -------------

def mugoff_embed_colour(dark: bool):
    return discord.Colour.from_rgb(45, 0, 0) if dark else discord.Colour.blue()

def build_banter_context(channel):
    lines = chat_buffers.get(channel.id, [])
    return " ".join(lines[-5:]) if lines else ""

# ------------- OpenAI HTTP helper -------------

async def call_openai_chat(system_prompt: str, user_prompt: str) -> Optional[str]:
    if not OPENAI_API_KEY:
        return None

    url = "https://api.openai.com/v1/chat/completions"
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": "gpt-4o-mini",
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
        "max_tokens": 150, 
        "temperature": 1.0,
    }

    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, headers=headers, timeout=20) as resp:
                if resp.status != 200: return None
                data = await resp.json()
                return data["choices"][0]["message"]["content"].strip()
    except:
        return None

def basic_fallback_banter(event_type: str, killer_name: Optional[str] = None, victim_name: Optional[str] = None) -> str:
    k = killer_name or "Someone"
    v = victim_name or "the lobby"
    
    if event_type == "status_footer":
        return random.choice(["pure chaos", "ego check", "rising heat", "messy lobby", "absolute tension", "drama central"])

    if event_type.startswith("join_"):
        return random.choice([
            "Tap in before the swords lock.", "miss the entry, miss the drama.", 
            "The lobby is heating up.", "Last call for the brave."
        ])
    if event_type == "solo_kill":
        return f"{k} served {v} a reality check they weren't ready for."
    if event_type == "two_kill":
        return f"{k} wiped {v} in one go. Total carnage."
    if event_type == "self_kill":
        return f"{k} managed to mug themself off. Absolute embarrassment."
    if event_type == "players_locked":
        return f"The entry gate is shut. {k} looks like an easy target."
    
    return f"{k} just caused absolute chaos on purpose."

async def ai_banter(event_type: str, killer_name: Optional[str] = None, victim_name: Optional[str] = None, extra_context: str = "", dark_mode: bool = False) -> str:
    if not OPENAI_API_KEY: return basic_fallback_banter(event_type, killer_name, victim_name)

    if event_type == "status_footer":
        system_prompt = (
            "You are a snarky game commentator. Generate a 1-2 word vibe for the current round (e.g., 'total mayhem', 'pure tension'). "
            "STRICT: No punctuation, NO labels, NO questions. DO NOT mention 'mood', 'label', 'AI', 'OpenAI', or ask for context. Just the 1-2 words."
        )
        user_prompt = f"Game context: {extra_context if extra_context else 'An intense elimination game is happening.'}"
    else:
        mode = "Dark AP+ Mode: Sultry, teasing, flirtatious with double meanings." if dark_mode else "Normal Mode: Snarky ego slaps, IMVU/Discord drama vibes."
        naming = "YAELI / ELI RULE: Refer to her ONLY as 'Yaeli' or 'Eli'. NEVER use 'sugar mum' or benefactor terms."
        system_prompt = (
            f"You are Mug-Off, a snarky British voice. {mode} {naming} "
            "STRICT: ONE short, witty sentence (Max 25 words). No emojis. "
            "STRICT FORBIDDEN: Never mention being an AI, a language model, or OpenAI. Never mention 'mood label' or 'banter'. "
            "Just speak as the character."
        )
        user_prompt = f"Event: {event_type}. User1: {killer_name}. User2: {victim_name}. Context: {extra_context}"

    line = await call_openai_chat(system_prompt, user_prompt)
    
    # FORBIDDEN WORD LIST (Meta scrubbing)
    forbidden_keywords = [
        "mood label", "label", "openai", "ai model", "language model", 
        "provide context", "scenario", "as an ai", "banter:", "footer:"
    ]
    
    # Scrubbing logic: if any forbidden meta-talk is found, trigger the fallback
    if not line or any(word in line.lower() for word in forbidden_keywords) or (event_type == "status_footer" and len(line.split()) > 4):
        return basic_fallback_banter(event_type, killer_name, victim_name)
    
    return line

# ------------- Commands -------------

@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def force_sync(ctx):
    try:
        bot.tree.copy_global_to(guild=ctx.guild)
        synced = await bot.tree.sync(guild=ctx.guild)
        await ctx.send(f"✅ Synced {len(synced)} slash commands. Try `/` now.")
    except Exception as e:
        await ctx.send(f"❌ Sync error: {e}")

@bot.tree.command(name="mugoff_config", description="(Admin) Set mode and tournament.")
async def mugoff_config(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: 
        return await interaction.response.send_message("Admins only.", ephemeral=True)
    
    cfg = get_guild_config(interaction.guild.id)
    view = MugoffConfigView(interaction.guild.id, cfg)
    
    embed = discord.Embed(
        title="⚙️ Mug-Off Configuration", 
        description="Select options below to update server settings.",
        colour=mugoff_embed_colour(cfg.dark_mode)
    )
    embed.add_field(name="Tournament", value="✅ On" if cfg.tournament_mode else "❌ Off", inline=True)
    embed.add_field(name="Banter Mode", value="🔥 Dark" if cfg.dark_mode else "🧊 Normal", inline=True)
    embed.add_field(name="Game Type", value="💀 Survival" if cfg.survival_mode else "⚔️ Standard", inline=True)
    embed.add_field(name="Target Games", value=str(cfg.total_games or TOTAL_TOURNEY_GAMES), inline=True)

    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

@bot.tree.command(name="mugoff_topic", description="(Admin) Set the banter theme.")
async def mugoff_topic(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    await interaction.response.send_modal(MugoffTopicModal())

@bot.tree.command(name="mugwar_off", description="(Admin) End MugWar season.")
async def mugwar_off(interaction: discord.Interaction):
    if not interaction.user.guild_permissions.administrator: return await interaction.response.send_message("Admins only.", ephemeral=True)
    rows = await get_wins_for_guild(interaction.guild.id)
    if not rows: return await interaction.response.send_message("No wins recorded.", ephemeral=True)
    
    msg = "**MugWar Season Results:**\n" + "\n".join([f"<@{r['user_id']}>: {r['wins']} wins" for r in rows])
    await interaction.response.send_message(msg)
    await clear_wins_for_guild(interaction.guild.id)

@bot.tree.command(name="mugoff", description="Start a game.")
async def mugoff_cmd(interaction: discord.Interaction):
    if not interaction.guild: return
    if interaction.channel.id in active_games: return await interaction.response.send_message("Game running.", ephemeral=True)
    
    cfg = get_guild_config(interaction.guild.id)
    played = await get_games_played(interaction.guild.id)
    current_game = (played + 1) if cfg.tournament_mode else None
    game_cfg = GameConfig(
        dark_mode=cfg.dark_mode, tournament_mode=cfg.tournament_mode,
        survival_mode=cfg.survival_mode, topic=cfg.topic,
        total_tourney_games=cfg.total_games or TOTAL_TOURNEY_GAMES,
        current_game_number=current_game
    )
    gs = GameState(guild_id=interaction.guild.id, channel_id=interaction.channel.id, host_id=interaction.user.id, config=game_cfg)
    active_games[interaction.channel.id] = gs

    title = f"⚔️ MugWar — Game {current_game}" if cfg.tournament_mode else "⚔️ Mug-Off Lobby"
    embed = discord.Embed(title=title, description="Tap ⚔️ Join! Lobby closes in 60s.", colour=mugoff_embed_colour(cfg.dark_mode))
    embed.add_field(name="Players joined", value="None yet.")
    
    view = MugOffJoinView(gs)
    await interaction.response.send_message(embed=embed, view=view)
    view.message = await interaction.original_response()
    asyncio.create_task(join_countdown_task(interaction.channel, view, gs))

# ------------- Logic Loops -------------

async def join_countdown_task(channel, view, gs):
    try:
        for sec in [30, 15]:
            await asyncio.sleep(22) # Wait for checkpoints
            if gs.started: break
            
            line = await ai_banter(f"join_{sec}", extra_context=build_banter_context(channel), dark_mode=gs.config.dark_mode)
            
            title = f"⏳ Lobby Open! ({sec}s)"
            if gs.config.tournament_mode: title = f"⏳ MugWar Game {gs.config.current_game_number} ({sec}s)"
            
            embed = discord.Embed(title=title, description=f"{line}\n\nTap **[⚔️ Join Mug-Off]({view.message.jump_url})** to enter.", colour=mugoff_embed_colour(gs.config.dark_mode))
            await channel.send(embed=embed)

        await asyncio.sleep(15)
        view.locked = True; gs.started = True
        for child in view.children: child.disabled = True
        if view.message: await view.message.edit(view=view)
        
        if len(gs.players) < 2:
            await channel.send("❌ Not enough players.")
            return

        # CRITICAL: Fetch all names ONCE to prevent game loop crash
        await pre_cache_members(channel.guild, gs.players)

        if gs.config.tournament_mode:
            await channel.send(embed=discord.Embed(title="💰 Prize Pool", description=f"**Reward:** 1 WIN = 2 WL 🎁\n**Chapter:** {channel.guild.name}", colour=mugoff_embed_colour(gs.config.dark_mode)))

        # Lobby Roast
        target_name = await get_display_name(channel.guild, random.choice(gs.players))
        locked_line = await ai_banter("players_locked", killer_name=target_name, dark_mode=gs.config.dark_mode)
        
        title = f"🔒 Game {gs.config.current_game_number} Locked" if gs.config.tournament_mode else "🔒 Lobby Locked"
        await channel.send(embed=discord.Embed(title=title, description=f"**{len(gs.players)} locked in.**\n{locked_line}", colour=mugoff_embed_colour(gs.config.dark_mode)))
        
        await run_game_loop(channel, gs)
    finally:
        # Cleanup in case game loop never starts
        if not gs.started or len(gs.players) < 2:
            active_games.pop(gs.channel_id, None)

async def run_game_loop(channel, gs):
    def strike_names(text: str, names: List[str]) -> str:
        for name in names:
            if name: 
                pattern = re.compile(re.escape(name), re.IGNORECASE)
                text = pattern.sub(f"~~{name}~~", text)
        return text

    gs.alive_ids = list(gs.players); random.shuffle(gs.alive_ids)
    guild = channel.guild

    try:
        while len(gs.alive_ids) > 1:
            await asyncio.sleep(6)
            gs.round_number += 1

            if gs.dead_ids and random.random() < 0.15:
                await do_revive(channel, gs)
                await asyncio.sleep(3)

            # WEIGHTED DANGER
            rows = await get_wins_for_guild(guild.id)
            wins_data = {r["user_id"]: r["wins"] for r in rows}
            loud_data = loudness_tracker.get(guild.id, {})

            def get_weight(uid: int) -> float:
                return max(1.0, 10.0 + (wins_data.get(uid, 0) * 5.0) - (loud_data.get(uid, 0) * 2.0))

            alive_pool = list(gs.alive_ids); random.shuffle(alive_pool)
            round_used = set(); round_lines = []
            max_ev = 1 if gs.config.survival_mode else max(1, len(alive_pool) // 3)

            for _ in range(max_ev):
                eligible = [u for u in alive_pool if u not in round_used]
                if len(eligible) < 2: break
                
                roll = random.random()
                weights = [get_weight(u) for u in eligible]

                if roll < 0.15: # Self kill
                    k_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [k_id]; ev = "self_kill"
                elif (not gs.config.survival_mode) and roll < 0.35 and len(eligible) >= 3: # Two kill
                    v1 = random.choices(eligible, weights=weights, k=1)[0]
                    rem = [u for u in eligible if u != v1]; v2 = random.choices(rem, weights=[get_weight(u) for u in rem], k=1)[0]
                    v_ids = [v1, v2]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "two_kill"
                else: # Solo kill
                    v_id = random.choices(eligible, weights=weights, k=1)[0]; v_ids = [v_id]; k_id = random.choice([u for u in eligible if u not in v_ids]); ev = "solo_kill"

                k_nm = await get_display_name(guild, k_id)
                v_nms = [await get_display_name(guild, v) for v in v_ids]

                for vid in v_ids:
                    if vid in gs.alive_ids:
                        gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                banter = await ai_banter(ev, k_nm, " and ".join(v_nms), build_banter_context(channel), gs.config.dark_mode)
                round_lines.append(f" | {strike_names(banter, v_nms)}")
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", extra_context=build_banter_context(channel))
                title = f"Game {gs.config.current_game_number} — Round {gs.round_number}" if gs.config.tournament_mode else f"Round {gs.round_number}"
                await channel.send(embed=discord.Embed(title=title, description="\n".join(round_lines), colour=mugoff_embed_colour(gs.config.dark_mode)).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))

        await handle_end(channel, gs)

    except Exception as e:
        print(f"STUCK FIX: {e}"); traceback.print_exc()
        await channel.send("⚠️ The loop glitched. Resetting.")
    finally:
        active_games.pop(gs.channel_id, None)
        loudness_tracker.get(gs.guild_id, {}).clear()

async def do_revive(channel, gs):
    candidates = [uid for uid in gs.dead_ids if uid not in gs.revived_once]
    if not candidates: return
    beggars = revive_beggars.get(gs.guild_id, set())
    weights = [max(1.0, 8.0 - gs.death_round.get(u, gs.round_number)) + (3.0 if u in beggars else 0) for u in candidates]
    rid = random.choices(candidates, weights=weights, k=1)[0]
    gs.dead_ids.remove(rid); gs.alive_ids.append(rid); gs.revived_once.add(rid)
    nm = await get_display_name(channel.guild, rid)
    banter = await ai_banter("revival", nm, dark_mode=gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="🩺 Revival!", description=f"**{nm}** is back!\n{banter}", colour=mugoff_embed_colour(gs.config.dark_mode)))

async def handle_end(channel, gs):
    if not gs.alive_ids: return
    w_id = gs.alive_ids[0]; w_nm = await get_display_name(channel.guild, w_id)
    banter = await ai_banter("winner", w_nm, dark_mode=gs.config.dark_mode)
    await channel.send(embed=discord.Embed(title="Winner!", description=f"👑 **{w_nm}** won!\n{banter}", colour=discord.Colour.gold()))
    if gs.config.tournament_mode:
        await record_win(gs.guild_id, w_id)
        rows = await get_wins_for_guild(gs.guild_id)
        lb = "\n".join([f"**{await get_display_name(channel.guild, r['user_id'])}**: {r['wins']}" for r in rows[:5]])
        await channel.send(embed=discord.Embed(title="👑 Leaderboard", description=lb, colour=discord.Colour.gold()))

# ------------- Views & UI -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, gs):
        super().__init__(timeout=None)
        self.gs = gs; self.message = None; self.locked = False
    @discord.ui.button(label="⚔️ Join", style=discord.ButtonStyle.primary)
    async def join(self, interaction, button):
        if self.locked: return await interaction.response.send_message("Closed.", ephemeral=True)
        if interaction.user.id in self.gs.players: return await interaction.response.send_message("Already in.", ephemeral=True)
        self.gs.players.append(interaction.user.id); await interaction.response.send_message("Joined!", ephemeral=True)
        if self.message:
            names = [await get_display_name(interaction.guild, uid) for uid in self.gs.players]
            embed = self.message.embeds[0]; embed.set_field_at(0, name="Players joined", value=", ".join(names), inline=False)
            await self.message.edit(embed=embed)

class MugoffConfigView(discord.ui.View):
    def __init__(self, guild_id: int, cfg: GuildConfig):
        super().__init__(timeout=120)
        self.guild_id = guild_id
        self.cfg = cfg
        
        # Tournament Dropdown
        self.tourney_select = discord.ui.Select(
            placeholder="Tournament Mode...",
            options=[
                discord.SelectOption(label="On", value="on", emoji="✅", default=cfg.tournament_mode),
                discord.SelectOption(label="Off", value="off", emoji="❌", default=not cfg.tournament_mode)
            ],
            row=0
        )
        self.tourney_select.callback = self.update_tourney
        self.add_item(self.tourney_select)
        
        # Banter Dropdown
        self.banter_select = discord.ui.Select(
            placeholder="Banter Mode...",
            options=[
                discord.SelectOption(label="Normal", value="normal", emoji="🧊", default=not cfg.dark_mode),
                discord.SelectOption(label="Dark", value="dark", emoji="🔥", default=cfg.dark_mode)
            ],
            row=1
        )
        self.banter_select.callback = self.update_banter
        self.add_item(self.banter_select)
        
        # Game Type Dropdown
        self.type_select = discord.ui.Select(
            placeholder="Game Type...",
            options=[
                discord.SelectOption(label="Standard", value="standard", emoji="⚔️", default=not cfg.survival_mode),
                discord.SelectOption(label="Survival", value="survival", emoji="💀", default=cfg.survival_mode)
            ],
            row=2
        )
        self.type_select.callback = self.update_type
        self.add_item(self.type_select)

    async def update_tourney(self, interaction: discord.Interaction):
        self.cfg.tournament_mode = self.tourney_select.values[0] == "on"
        await interaction.response.send_message(f"✅ Tournament mode set to **{self.tourney_select.values[0]}**.", ephemeral=True)

    async def update_banter(self, interaction: discord.Interaction):
        self.cfg.dark_mode = self.banter_select.values[0] == "dark"
        await interaction.response.send_message(f"✅ Banter mode set to **{self.banter_select.values[0]}**.", ephemeral=True)

    async def update_type(self, interaction: discord.Interaction):
        self.cfg.survival_mode = self.type_select.values[0] == "survival"
        await interaction.response.send_message(f"✅ Game type set to **{self.type_select.values[0]}**.", ephemeral=True)

    @discord.ui.button(label="Set Target Games", style=discord.ButtonStyle.secondary, emoji="🎯", row=3)
    async def set_target(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(MugoffTargetModal(self.cfg))

class MugoffTargetModal(discord.ui.Modal, title="MugWar Target"):
    target = discord.ui.TextInput(label="Total games for MugWar season", placeholder="e.g. 10", required=True)
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
    async def on_submit(self, interaction: discord.Interaction):
        if self.target.value.isdigit():
            self.cfg.total_games = int(self.target.value)
            await interaction.response.send_message(f"✅ MugWar season target set to **{self.target.value}** games.", ephemeral=True)
        else:
            await interaction.response.send_message("❌ Please enter a valid number.", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Banter Topic"):
    topic = discord.ui.TextInput(label="Topic / Theme", style=discord.TextStyle.paragraph, required=False)
    async def on_submit(self, interaction):
        get_guild_config(interaction.guild.id).topic = self.topic.value.strip()
        await interaction.response.send_message("✅ Topic updated.", ephemeral=True)

@bot.event
async def on_ready():
    await init_db()
    for guild in bot.guilds:
        try:
            await guild.chunk() # Cache all names on startup
        except:
            pass
    await bot.tree.sync()
    print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
