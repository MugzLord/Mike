for vid in v_ids: 
                    if vid in gs.alive_ids: gs.alive_ids.remove(vid); gs.dead_ids.append(vid); gs.death_round[vid] = gs.round_number

                line = await ai_banter(ev, victor_name=k_nm, loser_name=" and ".join(v_nms), extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
                if line: gs.used_banter.append(line); round_lines.append(f" | {strike_names(line, v_nms)}")
                round_used.update({k_id, *v_ids})

            if round_lines:
                footer = await ai_banter("status_footer", extra_context=build_banter_context(gs.channel_id, gs.topic))
                await round_header.edit(embed=discord.Embed(title=round_title, description="\n".join(round_lines), colour=discord.Colour.red()).set_footer(text=f"{len(gs.alive_ids)} alive — {footer}"))
            await asyncio.sleep(6)
            
        w_id = gs.alive_ids[0]; w_nm = await get_display_name(guild, w_id)
        line = await ai_banter("winner", victor_name=w_nm, extra_context=build_banter_context(gs.channel_id, gs.topic), used_lines=gs.used_banter)
        await channel.send(embed=discord.Embed(title=f"Game {gs.game_num} Winner!", description=f"👑 **{w_nm}** won!\n{line}", colour=discord.Colour.gold()))
        await record_win(gs.guild_id, w_id)
        
        standings = await get_wins_for_guild(gs.guild_id)
        if standings:
            lb_rows = [f"**{await get_display_name(guild, r['user_id'])}**: {r['wins']} wins" for r in standings]
            await channel.send(embed=discord.Embed(title="🏆 MugWar Standings", description="\n".join(lb_rows), colour=discord.Colour.blue()))

    except Exception: traceback.print_exc()
    finally:
        active_games.pop(gs.channel_id, None)
        if gs.guild_id in loudness_tracker: loudness_tracker[gs.guild_id].clear()

# ------------- Views & UI -------------

class MugOffJoinView(discord.ui.View):
    def __init__(self, gs):
        super().__init__(timeout=70)
        self.gs = gs
        self.join_lock = asyncio.Lock()
        self.lobby_message = None

    async def register_join(self, interaction: discord.Interaction):
        async with self.join_lock:
            if self.gs.started or active_games.get(self.gs.channel_id) is not self.gs:
                return await interaction.response.send_message("Lobby closed.", ephemeral=True)
            if interaction.user.id in self.gs.players:
                return await interaction.response.send_message("Already in.", ephemeral=True)
            if self.lobby_message is None:
                return await interaction.response.send_message("Lobby is not ready. Try again.", ephemeral=True)

            self.gs.players.append(interaction.user.id)
            self.gs.last_activity = time.time()
            mentions = [f"<@{uid}>" for uid in self.gs.players]
            embed = self.lobby_message.embeds[0].copy()
            embed.set_field_at(0, name="Players joined",
                               value=", ".join(mentions)[:1024], inline=False)
            try:
                await self.lobby_message.edit(embed=embed)
            except discord.HTTPException:
                # Revert registration if Discord cannot display the updated list.
                self.gs.players.remove(interaction.user.id)
                return await interaction.response.send_message(
                    "Couldn't update the lobby. Please try again.", ephemeral=True
                )
            await interaction.response.send_message("You're in! Good luck, you muppet.", ephemeral=True)

    @discord.ui.button(label="⚔️ Join", style=discord.ButtonStyle.primary)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.gs.started or active_games.get(self.gs.channel_id) is not self.gs:
            return await interaction.response.send_message("Lobby closed.", ephemeral=True)
        if interaction.user.id in self.gs.players:
            return await interaction.response.send_message("Already in.", ephemeral=True)
        pronouns = await get_player_pronouns(interaction.user.id)
        if pronouns is None:
            return await interaction.response.send_message(
                "Welcome to Mug-Off! Choose your pronouns once to join. "
                "We'll remember them for future games.",
                view=MugOffProfileView(self, interaction.user.id),
                ephemeral=True
            )
        await self.register_join(interaction)


class MugOffProfileView(discord.ui.View):
    def __init__(self, lobby_view, user_id):
        super().__init__(timeout=65)
        self.lobby_view = lobby_view
        self.user_id = user_id

    @discord.ui.select(
        placeholder="Choose your pronouns to join",
        options=[
            discord.SelectOption(label="He / Him", value="he/him"),
            discord.SelectOption(label="She / Her", value="she/her"),
            discord.SelectOption(label="They / Them", value="they/them"),
        ]
    )
    async def choose(self, interaction: discord.Interaction, select: discord.ui.Select):
        if interaction.user.id != self.user_id:
            return await interaction.response.send_message("This profile selection is not yours.", ephemeral=True)
        gs = self.lobby_view.gs
        if gs.started or active_games.get(gs.channel_id) is not gs:
            return await interaction.response.send_message(
                "Lobby closed. Try joining the next game.", ephemeral=True
            )
        await save_player_profile(interaction.user.id, select.values[0])
        await self.lobby_view.register_join(interaction)
        self.stop()


@bot.tree.command(name="mugoff_profile", description="Change your Mug-Off pronouns.")
@app_commands.describe(pronouns="How Mug-Off should refer to you")
@app_commands.choices(pronouns=[
    app_commands.Choice(name="He / Him", value="he/him"),
    app_commands.Choice(name="She / Her", value="she/her"),
    app_commands.Choice(name="They / Them", value="they/them")
])
async def mugoff_profile(interaction: discord.Interaction, pronouns: app_commands.Choice[str]):
    await save_player_profile(interaction.user.id, pronouns.value)
    await interaction.response.send_message(
        f"Profile updated: {pronouns.value}", ephemeral=True
    )

class MugoffConfigView(discord.ui.View):
    def __init__(self, cfg):
        super().__init__(timeout=60); self.cfg = cfg
        self.select = discord.ui.Select(options=[discord.SelectOption(label=f"{i} Games", value=str(i)) for i in [5, 10, 20, 50]])
        self.select.callback = self.update_target; self.add_item(self.select)
    async def update_target(self, interaction: discord.Interaction):
        self.cfg.total_games = int(self.select.values[0]); await interaction.response.send_message(f"✅ Target: {self.cfg.total_games}.", ephemeral=True)

class MugoffTopicModal(discord.ui.Modal, title="Set Theme"):
    theme_input = discord.ui.TextInput(label="Theme", style=discord.TextStyle.paragraph, placeholder="Enter theme...", required=True)
    async def on_submit(self, interaction: discord.Interaction):
        gid = interaction.guild_id or (interaction.guild.id if interaction.guild else 0)
        get_guild_config(gid).topic = self.theme_input.value.strip(); await interaction.response.send_message(f"✅ Theme: **{self.theme_input.value.strip()}**", ephemeral=True)

@bot.event
async def on_ready():
    await init_db(); await bot.tree.sync(); print(f"Mug-Off Online: {bot.user}")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
