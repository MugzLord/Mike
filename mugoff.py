import os
import asyncio
import random
import sqlite3
import re
import traceback
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
# ------------- Config & env -------------

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
if not DISCORD_TOKEN:
    raise RuntimeError("DISCORD_TOKEN env var not set")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
MUGOFF_OWNER_ID = int(os.getenv("MUGOFF_OWNER_ID", "0"))
DB_PATH = os.getenv("MUGOFF_DB_PATH", "mugoff.db")

INTENTS = discord.Intents.default()
INTENTS.members = True
INTENTS.message_content = True

bot = commands.Bot(command_prefix="!", intents=INTENTS)

# ------------- Utility: The Hard Scrubber -------------

def scrub_output(text: str, victor_name: Optional[str] = None) -> str:
    """Aggressively removes repetitive fillers and hallucinations."""
    if not text: return ""
    text = re.sub(r"\s*[—–]\s*", ", ", text)
    
    # 1. Kill leading fillers & repetitive persona names
    text = re.sub(r"^(oh|well|ah|so|and|blimey|right|listen|eli|yaeli|recruits|recruit|none),?\s*", "", text, flags=re.IGNORECASE)
    
    # 2. Kill "None" or "Recruits" hallucinated as people
    sub_name = victor_name if (victor_name and victor_name.lower() not in ["none", "recruits"]) else "this lot"
    text = re.sub(r"\b(none|recruits|recruit)\b", sub_name, text, flags=re.IGNORECASE)
    
    # 3. Kill repetitive lobby tropes
    text = re.sub(r"(this )?lobby('s| is) (so )?(quiet|silent|dead|empty)[^,\.!]*[,\.!]\s*", "", text, flags=re.IGNORECASE)
    
    # 4. Persona safety
    v_involved = victor_name and any(x in victor_name.lower() for x in ["yaeli", "eli"])
    if not v_involved:
        text = re.sub(r"\b(yaeli|eli)\b", "everyone", text, flags=re.IGNORECASE)
        
    text = re.sub(r"^(it )?(looks|seems) like ", "", text, flags=re.IGNORECASE)
    return text[0].upper() + text[1:] if text else "The chaos continues."

# ------------- Member Lookup & Cache -------------

member_name_cache = {}

async def get_display_name(guild, user_id):
    cache_key = f"{guild.id}-{user_id}"
    if cache_key in member_name_cache:
        return member_name_cache[cache_key]

    m = guild.get_member(user_id)
    if not m:
        m = bot.get_user(user_id)
    
    if m:
        name = getattr(m, 'display_name', m.name)
        member_name_cache[cache_key] = name
        return name
    else:
        return f"Player_{str(user_id)[-4:]}"

# ------------- Database Helpers -------------

def _sync_init_db():
    with sqlite3.connect(DB_PATH) as con:
        con.execute("CREATE TABLE IF NOT EXISTS wins (guild_id INTEGER, user_id INTEGER, wins INTEGER DEFAULT 0, PRIMARY KEY (guild_id, user_id))")
        con.execute("CREATE TABLE IF NOT EXISTS player_profiles (user_id INTEGER PRIMARY KEY, pronouns TEXT NOT NULL)")
        con.commit()

async def init_db():
    await asyncio.to_thread(_sync_init_db)

async def get_player_pronouns(user_id: int):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            row = con.execute("SELECT pronouns FROM player_profiles WHERE user_id=?", (user_id,)).fetchone()
            return row[0] if row else None
    return await asyncio.to_thread(_sync)

async def save_player_profile(user_id: int, pronouns: str):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute(
                "INSERT INTO player_profiles (user_id, pronouns) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET pronouns=excluded.pronouns",
                (user_id, pronouns)
            )
            con.commit()
    await asyncio.to_thread(_sync)

async def player_pronoun_context(guild, user_ids):
    details = []
    for uid in dict.fromkeys(user_ids):
        name = await get_display_name(guild, uid)
        pronouns = await get_player_pronouns(uid) or "they/them"
        details.append(f"{name}: {pronouns}")
    return "PLAYER PRONOUNS: " + "; ".join(details) + ". Use these pronouns; do not infer from names."

async def record_win(guild_id: int, user_id: int, amount: int = 1):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.execute("INSERT INTO wins (guild_id, user_id, wins) VALUES (?, ?, ?) ON CONFLICT(guild_id, user_id) DO UPDATE SET wins = wins + excluded.wins", (guild_id, user_id, amount))
            con.commit()
    await asyncio.to_thread(_sync)

async def get_wins_for_guild(guild_id: int):
    def _sync():
        with sqlite3.connect(DB_PATH) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute("SELECT user_id, wins FROM wins WHERE guild_id=? ORDER BY wins DESC", (guild_id,)).fetchall()]
    return await asyncio.to_thread(_sync)

async def clear_wins_for_guild(guild_id: int):
    def _sync():
