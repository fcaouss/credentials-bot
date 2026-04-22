import discord
from discord.ext import commands, tasks
import aiosqlite
import asyncio
import datetime
import random
import os
import json
import time
import math
from typing import Optional

DB_PATH = "credentials.db"
DEFAULT_PREFIX = "/"

# ─────────────────────────────────────────────
# PREFIX RESOLVER
# ─────────────────────────────────────────────

async def get_prefix(bot, message):
    if not message.guild:
        return DEFAULT_PREFIX
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT prefix FROM guild_settings WHERE guild_id = ?",
            (message.guild.id,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else DEFAULT_PREFIX

# ─────────────────────────────────────────────
# BOT SETUP
# ─────────────────────────────────────────────

intents = discord.Intents.all()
bot = commands.Bot(command_prefix=get_prefix, intents=intents, help_command=None)

# ─────────────────────────────────────────────
# DATABASE INIT
# ─────────────────────────────────────────────

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS guild_settings (
                guild_id INTEGER PRIMARY KEY,
                prefix TEXT DEFAULT '/',
                welcome_channel INTEGER,
                welcome_message TEXT,
                leave_channel INTEGER,
                leave_message TEXT,
                log_channel INTEGER,
                autorole INTEGER
            );

            CREATE TABLE IF NOT EXISTS bypass_roles (
                guild_id INTEGER,
                role_id INTEGER,
                PRIMARY KEY (guild_id, role_id)
            );

            CREATE TABLE IF NOT EXISTS command_roles (
                guild_id INTEGER,
                command_name TEXT,
                role_id INTEGER,
                PRIMARY KEY (guild_id, command_name, role_id)
            );

            CREATE TABLE IF NOT EXISTS warnings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                user_id INTEGER,
                mod_id INTEGER,
                reason TEXT,
                timestamp TEXT
            );

            CREATE TABLE IF NOT EXISTS giveaways (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                channel_id INTEGER,
                message_id INTEGER,
                host_id INTEGER,
                prize TEXT,
                winners INTEGER,
                ends_at TEXT,
                ended INTEGER DEFAULT 0,
                rigged_user_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id INTEGER,
                channel_id INTEGER,
                user_id INTEGER,
                open INTEGER DEFAULT 1,
                created_at TEXT
            );

            CREATE TABLE IF NOT EXISTS ticket_settings (
                guild_id INTEGER PRIMARY KEY,
                category_id INTEGER,
                support_role_id INTEGER,
                panel_channel_id INTEGER
            );

            CREATE TABLE IF NOT EXISTS mutes (
                guild_id INTEGER,
                user_id INTEGER,
                expires_at TEXT,
                PRIMARY KEY (guild_id, user_id)
            );
        """)
        await db.commit()

# ─────────────────────────────────────────────
# HELPER FUNCTIONS
# ─────────────────────────────────────────────

async def get_setting(guild_id: int, column: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            f"SELECT {column} FROM guild_settings WHERE guild_id = ?",
            (guild_id,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else None

async def set_setting(guild_id: int, column: str, value):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO guild_settings (guild_id) VALUES (?)
            ON CONFLICT(guild_id) DO NOTHING
        """, (guild_id,))
        await db.execute(
            f"UPDATE guild_settings SET {column} = ? WHERE guild_id = ?",
            (value, guild_id)
        )
        await db.commit()

async def has_bypass(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT role_id FROM bypass_roles WHERE guild_id = ?",
            (member.guild.id,)
        ) as cur:
            rows = await cur.fetchall()
            bypass_ids = {r[0] for r in rows}
            return any(r.id in bypass_ids for r in member.roles)

async def can_use_command(member: discord.Member, command_name: str) -> bool:
    if await has_bypass(member):
        return True
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT role_id FROM command_roles WHERE guild_id = ? AND command_name = ?",
            (member.guild.id, command_name)
        ) as cur:
            rows = await cur.fetchall()
            if not rows:
                return True
            required_ids = {r[0] for r in rows}
            return any(r.id in required_ids for r in member.roles)

async def log_action(guild: discord.Guild, embed: discord.Embed):
    log_channel_id = await get_setting(guild.id, "log_channel")
    if log_channel_id:
        channel = guild.get_channel(log_channel_id)
        if channel:
            try:
                await channel.send(embed=embed)
            except Exception:
                pass

def mod_embed(title: str, color: discord.Color, **fields) -> discord.Embed:
    embed = discord.Embed(title=title, color=color, timestamp=datetime.datetime.utcnow())
    for name, value in fields.items():
        embed.add_field(name=name.replace("_", " ").title(), value=str(value), inline=True)
    return embed

def parse_time(s: str) -> Optional[int]:
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    try:
        return int(s[:-1]) * units[s[-1]]
    except Exception:
        return None

# ─────────────────────────────────────────────
# EVENTS
# ─────────────────────────────────────────────

@bot.event
async def on_ready():
    await init_db()
    check_giveaways.start()
    print(f"Logged in as {bot.user} ({bot.user.id})")
    await bot.change_presence(activity=discord.Activity(
        type=discord.ActivityType.watching,
        name="your server | /help"
    ))

@bot.event
async def on_member_join(member: discord.Member):
    # Welcome message
    wc_id = await get_setting(member.guild.id, "welcome_channel")
    wm = await get_setting(member.guild.id, "welcome_message")
    if wc_id and wm:
        ch = member.guild.get_channel(wc_id)
        if ch:
            msg = wm.replace("{user}", member.mention).replace("{server}", member.guild.name).replace("{count}", str(member.guild.member_count))
            await ch.send(msg)
    # Autorole
    ar_id = await get_setting(member.guild.id, "autorole")
    if ar_id:
        role = member.guild.get_role(ar_id)
        if role:
            try:
                await member.add_roles(role)
            except Exception:
                pass

@bot.event
async def on_member_remove(member: discord.Member):
    lc_id = await get_setting(member.guild.id, "leave_channel")
    lm = await get_setting(member.guild.id, "leave_message")
    if lc_id and lm:
        ch = member.guild.get_channel(lc_id)
        if ch:
            msg = lm.replace("{user}", str(member)).replace("{server}", member.guild.name)
            await ch.send(msg)

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("You do not have permission to use this command.")
    elif isinstance(error, commands.BotMissingPermissions):
        await ctx.send(f"I am missing the following permissions: {', '.join(error.missing_permissions)}")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Missing argument: `{error.param.name}`. Use `help {ctx.command.name}` for usage.")
    elif isinstance(error, commands.BadArgument):
        await ctx.send(f"Invalid argument provided. Use `help {ctx.command.name}` for usage.")
    else:
        await ctx.send(f"An error occurred: {error}")

@bot.event
async def on_guild_join(guild: discord.Guild):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO guild_settings (guild_id) VALUES (?)",
            (guild.id,)
        )
        await db.commit()

# ─────────────────────────────────────────────
# HELP COMMAND
# ─────────────────────────────────────────────

@bot.command(name="help")
async def help_cmd(ctx, category: str = None):
    prefix = await get_prefix(bot, ctx.message)
    categories = {
        "moderation": [
            "ban <user> [reason]", "unban <user_id> [reason]", "kick <user> [reason]",
            "timeout <user> <time> [reason]", "untimeout <user>",
            "warn <user> [reason]", "warnings <user>", "clearwarnings <user>",
            "mute <user> [time] [reason]", "unmute <user>",
            "purge <amount>", "lock [channel]", "unlock [channel]",
            "slowmode <seconds>", "nick <user> [nickname]"
        ],
        "utility": [
            "ping", "prefix <new_prefix>", "serverinfo", "userinfo [user]",
            "avatar [user]", "roleinfo <role>", "channelinfo [channel]",
            "invite", "uptime", "botinfo"
        ],
        "roles": [
            "role add <user> <role>", "role remove <user> <role>",
            "autorole <role>", "autorole off",
            "bypass add <role>", "bypass remove <role>", "bypass list",
            "cmdrole set <command> <role>", "cmdrole clear <command>"
        ],
        "giveaway": [
            "giveaway start <time> <winners> [--rig @user] <prize>",
            "giveaway end <message_id>",
            "giveaway reroll <message_id>"
        ],
        "welcome": [
            "welcome channel <#channel>", "welcome message <message>",
            "leave channel <#channel>", "leave message <message>",
            "logging <#channel>", "logging off"
        ],
        "tickets": [
            "ticket setup <category> <support_role>",
            "ticket panel [#channel]",
            "ticket close", "ticket add <user>", "ticket remove <user>"
        ],
        "fun": [
            "8ball <question>", "coinflip", "roll [sides]",
            "rps <rock|paper|scissors>", "choose <option1> | <option2> | ...",
            "joke", "fact", "roast <user>", "compliment <user>",
            "ship <user1> <user2>", "rate <thing>", "mock <text>"
        ]
    }

    if category and category.lower() in categories:
        embed = discord.Embed(
            title=f"{category.title()} Commands",
            color=discord.Color.from_str("#010a17")
        )
        cmds = "\n".join(f"`{prefix}{c}`" for c in categories[category.lower()])
        embed.description = cmds
        embed.set_footer(text=f"Prefix: {prefix}")
        await ctx.send(embed=embed)
    else:
        embed = discord.Embed(
            title="Credentials Bot - Command Help",
            description=f"Use `{prefix}help <category>` for detailed commands.",
            color=discord.Color.from_str("#010a17")
        )
        for cat, cmds in categories.items():
            embed.add_field(name=cat.title(), value=f"`{prefix}help {cat}`", inline=True)
        embed.set_footer(text=f"Prefix: {prefix} | {len(sum(categories.values(), []))} commands total")
        await ctx.send(embed=embed)

# ─────────────────────────────────────────────
# UTILITY COMMANDS
# ─────────────────────────────────────────────

@bot.command(name="ping")
async def ping(ctx):
    latency = round(bot.latency * 1000)
    embed = discord.Embed(title="Pong!", color=discord.Color.from_str("#010a17"))
    embed.add_field(name="API Latency", value=f"{latency}ms")
    await ctx.send(embed=embed)

@bot.command(name="prefix")
@commands.has_permissions(manage_guild=True)
async def change_prefix(ctx, new_prefix: str):
    if len(new_prefix) > 5:
        return await ctx.send("Prefix must be 5 characters or fewer.")
    await set_setting(ctx.guild.id, "prefix", new_prefix)
    await ctx.send(f"Prefix changed to `{new_prefix}`")

@bot.command(name="serverinfo")
async def serverinfo(ctx):
    g = ctx.guild
    embed = discord.Embed(title=g.name, color=discord.Color.from_str("#010a17"))
    embed.set_thumbnail(url=g.icon.url if g.icon else None)
    embed.add_field(name="Owner", value=g.owner.mention)
    embed.add_field(name="Members", value=g.member_count)
    embed.add_field(name="Channels", value=len(g.channels))
    embed.add_field(name="Roles", value=len(g.roles))
    embed.add_field(name="Boosts", value=g.premium_subscription_count)
    embed.add_field(name="Created", value=discord.utils.format_dt(g.created_at, "R"))
    embed.add_field(name="Verification", value=str(g.verification_level).title())
    embed.add_field(name="ID", value=g.id)
    await ctx.send(embed=embed)

@bot.command(name="userinfo")
async def userinfo(ctx, member: discord.Member = None):
    member = member or ctx.author
    embed = discord.Embed(title=str(member), color=member.color)
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="ID", value=member.id)
    embed.add_field(name="Nickname", value=member.nick or "None")
    embed.add_field(name="Top Role", value=member.top_role.mention)
    embed.add_field(name="Joined Server", value=discord.utils.format_dt(member.joined_at, "R"))
    embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, "R"))
    embed.add_field(name="Roles", value=f"{len(member.roles) - 1} roles")
    embed.add_field(name="Bot", value=member.bot)
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ) as cur:
            wcount = (await cur.fetchone())[0]
    embed.add_field(name="Warnings", value=wcount)
    await ctx.send(embed=embed)

@bot.command(name="avatar")
async def avatar(ctx, member: discord.Member = None):
    member = member or ctx.author
    embed = discord.Embed(title=f"{member}'s Avatar", color=discord.Color.from_str("#010a17"))
    embed.set_image(url=member.display_avatar.url)
    await ctx.send(embed=embed)

@bot.command(name="roleinfo")
async def roleinfo(ctx, role: discord.Role):
    embed = discord.Embed(title=f"Role: {role.name}", color=role.color)
    embed.add_field(name="ID", value=role.id)
    embed.add_field(name="Members", value=len(role.members))
    embed.add_field(name="Mentionable", value=role.mentionable)
    embed.add_field(name="Hoisted", value=role.hoist)
    embed.add_field(name="Position", value=role.position)
    embed.add_field(name="Created", value=discord.utils.format_dt(role.created_at, "R"))
    await ctx.send(embed=embed)

@bot.command(name="invite")
async def invite(ctx):
    embed = discord.Embed(
        title="Invite Credentials Bot",
        description=f"[Click here to invite](https://discord.com/oauth2/authorize?client_id={bot.user.id}&permissions=8&scope=bot%20applications.commands)",
        color=discord.Color.from_str("#010a17")
    )
    await ctx.send(embed=embed)

bot_start_time = datetime.datetime.utcnow()

@bot.command(name="uptime")
async def uptime(ctx):
    delta = datetime.datetime.utcnow() - bot_start_time
    hours, rem = divmod(int(delta.total_seconds()), 3600)
    mins, secs = divmod(rem, 60)
    await ctx.send(f"Uptime: {hours}h {mins}m {secs}s")

@bot.command(name="botinfo")
async def botinfo(ctx):
    embed = discord.Embed(title="Credentials Bot", color=discord.Color.from_str("#010a17"))
    embed.add_field(name="Servers", value=len(bot.guilds))
    embed.add_field(name="Users", value=sum(g.member_count for g in bot.guilds))
    embed.add_field(name="Ping", value=f"{round(bot.latency * 1000)}ms")
    delta = datetime.datetime.utcnow() - bot_start_time
    hours, rem = divmod(int(delta.total_seconds()), 3600)
    mins, secs = divmod(rem, 60)
    embed.add_field(name="Uptime", value=f"{hours}h {mins}m {secs}s")
    embed.add_field(name="Commands", value=len(bot.commands))
    embed.set_thumbnail(url=bot.user.display_avatar.url)
    await ctx.send(embed=embed)

# ─────────────────────────────────────────────
# MODERATION COMMANDS
# ─────────────────────────────────────────────

@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not await can_use_command(ctx.author, "ban"):
        return await ctx.send("You do not have the required role to use this command.")
    if member.top_role >= ctx.author.top_role and not ctx.author.guild_permissions.administrator:
        return await ctx.send("You cannot ban someone with an equal or higher role.")
    await member.ban(reason=reason)
    await ctx.send(f"Banned **{member}**. Reason: {reason}")
    embed = mod_embed("Member Banned", discord.Color.red(),
                      user=str(member), moderator=str(ctx.author), reason=reason)
    await log_action(ctx.guild, embed)

@bot.command(name="unban")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user_id: int, *, reason: str = "No reason provided"):
    try:
        user = await bot.fetch_user(user_id)
        await ctx.guild.unban(user, reason=reason)
        await ctx.send(f"Unbanned **{user}**.")
        embed = mod_embed("Member Unbanned", discord.Color.green(),
                          user=str(user), moderator=str(ctx.author), reason=reason)
        await log_action(ctx.guild, embed)
    except discord.NotFound:
        await ctx.send("That user is not banned or does not exist.")

@bot.command(name="kick")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not await can_use_command(ctx.author, "kick"):
        return await ctx.send("You do not have the required role to use this command.")
    if member.top_role >= ctx.author.top_role and not ctx.author.guild_permissions.administrator:
        return await ctx.send("You cannot kick someone with an equal or higher role.")
    await member.kick(reason=reason)
    await ctx.send(f"Kicked **{member}**. Reason: {reason}")
    embed = mod_embed("Member Kicked", discord.Color.orange(),
                      user=str(member), moderator=str(ctx.author), reason=reason)
    await log_action(ctx.guild, embed)

@bot.command(name="timeout")
@commands.has_permissions(moderate_members=True)
async def timeout(ctx, member: discord.Member, duration: str, *, reason: str = "No reason provided"):
    if not await can_use_command(ctx.author, "timeout"):
        return await ctx.send("You do not have the required role to use this command.")
    seconds = parse_time(duration)
    if not seconds:
        return await ctx.send("Invalid duration format. Use 10s, 5m, 2h, or 1d.")
    until = datetime.datetime.utcnow() + datetime.timedelta(seconds=seconds)
    await member.timeout(until, reason=reason)
    await ctx.send(f"Timed out **{member}** for `{duration}`. Reason: {reason}")
    embed = mod_embed("Member Timed Out", discord.Color.orange(),
                      user=str(member), duration=duration, moderator=str(ctx.author), reason=reason)
    await log_action(ctx.guild, embed)

@bot.command(name="untimeout")
@commands.has_permissions(moderate_members=True)
async def untimeout(ctx, member: discord.Member):
    await member.timeout(None)
    await ctx.send(f"Removed timeout from **{member}**.")

@bot.command(name="warn")
@commands.has_permissions(manage_messages=True)
async def warn(ctx, member: discord.Member, *, reason: str = "No reason provided"):
    if not await can_use_command(ctx.author, "warn"):
        return await ctx.send("You do not have the required role to use this command.")
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO warnings (guild_id, user_id, mod_id, reason, timestamp) VALUES (?,?,?,?,?)",
            (ctx.guild.id, member.id, ctx.author.id, reason, datetime.datetime.utcnow().isoformat())
        )
        await db.commit()
        async with db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        ) as cur:
            count = (await cur.fetchone())[0]
    await ctx.send(f"Warned **{member}** (Warning #{count}). Reason: {reason}")
    try:
        await member.send(f"You were warned in **{ctx.guild.name}**: {reason} (Warning #{count})")
    except Exception:
        pass
    embed = mod_embed("Member Warned", discord.Color.yellow(),
                      user=str(member), warning=count, moderator=str(ctx.author), reason=reason)
    await log_action(ctx.guild, embed)

@bot.command(name="warnings")
async def warnings(ctx, member: discord.Member):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT reason, timestamp, mod_id FROM warnings WHERE guild_id=? AND user_id=? ORDER BY id",
            (ctx.guild.id, member.id)
        ) as cur:
            rows = await cur.fetchall()
    if not rows:
        return await ctx.send(f"**{member}** has no warnings.")
    embed = discord.Embed(title=f"Warnings for {member}", color=discord.Color.yellow())
    for i, (reason, ts, mod_id) in enumerate(rows, 1):
        embed.add_field(name=f"#{i}", value=f"Reason: {reason}\nBy: <@{mod_id}>", inline=False)
    await ctx.send(embed=embed)

@bot.command(name="clearwarnings")
@commands.has_permissions(manage_messages=True)
async def clearwarnings(ctx, member: discord.Member):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM warnings WHERE guild_id=? AND user_id=?",
            (ctx.guild.id, member.id)
        )
        await db.commit()
    await ctx.send(f"Cleared all warnings for **{member}**.")

@bot.command(name="mute")
@commands.has_permissions(manage_roles=True)
async def mute(ctx, member: discord.Member, duration: str = None, *, reason: str = "No reason provided"):
    mute_role = discord.utils.get(ctx.guild.roles, name="Muted")
    if not mute_role:
        mute_role = await ctx.guild.create_role(name="Muted")
        for channel in ctx.guild.channels:
            try:
                await channel.set_permissions(mute_role, send_messages=False, speak=False)
            except Exception:
                pass
    await member.add_roles(mute_role, reason=reason)
    if duration:
        seconds = parse_time(duration)
        if seconds:
            expires = (datetime.datetime.utcnow() + datetime.timedelta(seconds=seconds)).isoformat()
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT OR REPLACE INTO mutes (guild_id, user_id, expires_at) VALUES (?,?,?)",
                    (ctx.guild.id, member.id, expires)
                )
                await db.commit()
    await ctx.send(f"Muted **{member}**{f' for {duration}' if duration else ''}. Reason: {reason}")
    embed = mod_embed("Member Muted", discord.Color.dark_grey(),
                      user=str(member), duration=duration or "Indefinite",
                      moderator=str(ctx.author), reason=reason)
    await log_action(ctx.guild, embed)

@bot.command(name="unmute")
@commands.has_permissions(manage_roles=True)
async def unmute(ctx, member: discord.Member):
    mute_role = discord.utils.get(ctx.guild.roles, name="Muted")
    if mute_role in member.roles:
        await member.remove_roles(mute_role)
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "DELETE FROM mutes WHERE guild_id=? AND user_id=?",
                (ctx.guild.id, member.id)
            )
            await db.commit()
        await ctx.send(f"Unmuted **{member}**.")
    else:
        await ctx.send(f"**{member}** is not muted.")

@bot.command(name="purge")
@commands.has_permissions(manage_messages=True)
async def purge(ctx, amount: int, member: discord.Member = None):
    if amount < 1 or amount > 500:
        return await ctx.send("Amount must be between 1 and 500.")
    check = (lambda m: m.author == member) if member else None
    deleted = await ctx.channel.purge(limit=amount, check=check)
    msg = await ctx.send(f"Deleted {len(deleted)} messages.")
    await asyncio.sleep(3)
    await msg.delete()
    embed = mod_embed("Messages Purged", discord.Color.blue(),
                      channel=ctx.channel.mention, amount=len(deleted), moderator=str(ctx.author))
    await log_action(ctx.guild, embed)

@bot.command(name="lock")
@commands.has_permissions(manage_channels=True)
async def lock(ctx, channel: discord.TextChannel = None):
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=False)
    await ctx.send(f"Locked {channel.mention}.")

@bot.command(name="unlock")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx, channel: discord.TextChannel = None):
    channel = channel or ctx.channel
    await channel.set_permissions(ctx.guild.default_role, send_messages=None)
    await ctx.send(f"Unlocked {channel.mention}.")

@bot.command(name="slowmode")
@commands.has_permissions(manage_channels=True)
async def slowmode(ctx, seconds: int):
    if seconds < 0 or seconds > 21600:
        return await ctx.send("Slowmode must be between 0 and 21600 seconds.")
    await ctx.channel.edit(slowmode_delay=seconds)
    await ctx.send(f"Set slowmode to {seconds}s in {ctx.channel.mention}.")

@bot.command(name="nick")
@commands.has_permissions(manage_nicknames=True)
async def nick(ctx, member: discord.Member, *, nickname: str = None):
    await member.edit(nick=nickname)
    await ctx.send(f"{'Reset' if not nickname else 'Changed'} nickname for **{member}**.")

# ─────────────────────────────────────────────
# ROLE MANAGEMENT
# ─────────────────────────────────────────────

@bot.group(name="role", invoke_without_command=True)
async def role(ctx):
    await ctx.send("Use `role add` or `role remove`.")

@role.command(name="add")
@commands.has_permissions(manage_roles=True)
async def role_add(ctx, member: discord.Member, role: discord.Role):
    if role >= ctx.author.top_role and not ctx.author.guild_permissions.administrator:
        return await ctx.send("You cannot assign a role equal or higher than your own.")
    await member.add_roles(role)
    await ctx.send(f"Added **{role.name}** to **{member}**.")

@role.command(name="remove")
@commands.has_permissions(manage_roles=True)
async def role_remove(ctx, member: discord.Member, role: discord.Role):
    await member.remove_roles(role)
    await ctx.send(f"Removed **{role.name}** from **{member}**.")

@bot.command(name="autorole")
@commands.has_permissions(manage_guild=True)
async def autorole(ctx, role: str):
    if role.lower() == "off":
        await set_setting(ctx.guild.id, "autorole", None)
        return await ctx.send("Autorole disabled.")
    r = discord.utils.get(ctx.guild.roles, mention=role)
    if not r:
        r = ctx.guild.get_role(int(role.strip("<@&>")))
    if not r:
        return await ctx.send("Role not found.")
    await set_setting(ctx.guild.id, "autorole", r.id)
    await ctx.send(f"Autorole set to **{r.name}**.")

# ─────────────────────────────────────────────
# BYPASS ROLE SYSTEM
# ─────────────────────────────────────────────

@bot.group(name="bypass", invoke_without_command=True)
@commands.has_permissions(administrator=True)
async def bypass(ctx):
    await ctx.send("Use `bypass add`, `bypass remove`, or `bypass list`.")

@bypass.command(name="add")
@commands.has_permissions(administrator=True)
async def bypass_add(ctx, role: discord.Role):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO bypass_roles (guild_id, role_id) VALUES (?,?)",
            (ctx.guild.id, role.id)
        )
        await db.commit()
    await ctx.send(f"**{role.name}** can now bypass all command restrictions.")

@bypass.command(name="remove")
@commands.has_permissions(administrator=True)
async def bypass_remove(ctx, role: discord.Role):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM bypass_roles WHERE guild_id=? AND role_id=?",
            (ctx.guild.id, role.id)
        )
        await db.commit()
    await ctx.send(f"Removed bypass from **{role.name}**.")

@bypass.command(name="list")
@commands.has_permissions(administrator=True)
async def bypass_list(ctx):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT role_id FROM bypass_roles WHERE guild_id=?",
            (ctx.guild.id,)
        ) as cur:
            rows = await cur.fetchall()
    if not rows:
        return await ctx.send("No bypass roles configured.")
    roles = [ctx.guild.get_role(r[0]) for r in rows]
    role_list = "\n".join(r.mention for r in roles if r)
    embed = discord.Embed(title="Bypass Roles", description=role_list, color=discord.Color.from_str("#010a17"))
    await ctx.send(embed=embed)

# ─────────────────────────────────────────────
# COMMAND ROLE RESTRICTIONS
# ─────────────────────────────────────────────

@bot.group(name="cmdrole", invoke_without_command=True)
@commands.has_permissions(administrator=True)
async def cmdrole(ctx):
    await ctx.send("Use `cmdrole set <command> <role>` or `cmdrole clear <command>`.")

@cmdrole.command(name="set")
@commands.has_permissions(administrator=True)
async def cmdrole_set(ctx, command_name: str, role: discord.Role):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR IGNORE INTO command_roles (guild_id, command_name, role_id) VALUES (?,?,?)",
            (ctx.guild.id, command_name, role.id)
        )
        await db.commit()
    await ctx.send(f"**{role.name}** is now required to use `{command_name}`.")

@cmdrole.command(name="clear")
@commands.has_permissions(administrator=True)
async def cmdrole_clear(ctx, command_name: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "DELETE FROM command_roles WHERE guild_id=? AND command_name=?",
            (ctx.guild.id, command_name)
        )
        await db.commit()
    await ctx.send(f"Cleared role restrictions for `{command_name}`.")

# ─────────────────────────────────────────────
# WELCOME / LEAVE / LOGGING
# ─────────────────────────────────────────────

@bot.group(name="welcome", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def welcome(ctx):
    await ctx.send("Use `welcome channel` or `welcome message`.")

@welcome.command(name="channel")
@commands.has_permissions(manage_guild=True)
async def welcome_channel(ctx, channel: discord.TextChannel):
    await set_setting(ctx.guild.id, "welcome_channel", channel.id)
    await ctx.send(f"Welcome channel set to {channel.mention}.")

@welcome.command(name="message")
@commands.has_permissions(manage_guild=True)
async def welcome_message(ctx, *, message: str):
    await set_setting(ctx.guild.id, "welcome_message", message)
    await ctx.send(f"Welcome message set. Variables: `{{user}}`, `{{server}}`, `{{count}}`")

@bot.group(name="leave", invoke_without_command=True)
@commands.has_permissions(manage_guild=True)
async def leave(ctx):
    await ctx.send("Use `leave channel` or `leave message`.")

@leave.command(name="channel")
@commands.has_permissions(manage_guild=True)
async def leave_channel(ctx, channel: discord.TextChannel):
    await set_setting(ctx.guild.id, "leave_channel", channel.id)
    await ctx.send(f"Leave channel set to {channel.mention}.")

@leave.command(name="message")
@commands.has_permissions(manage_guild=True)
async def leave_message(ctx, *, message: str):
    await set_setting(ctx.guild.id, "leave_message", message)
    await ctx.send("Leave message set. Variables: `{user}`, `{server}`")

@bot.command(name="logging")
@commands.has_permissions(manage_guild=True)
async def logging_cmd(ctx, channel_or_off: str):
    if channel_or_off.lower() == "off":
        await set_setting(ctx.guild.id, "log_channel", None)
        return await ctx.send("Logging disabled.")
    channel = ctx.guild.get_channel(int(channel_or_off.strip("<#>")))
    if not channel:
        return await ctx.send("Channel not found.")
    await set_setting(ctx.guild.id, "log_channel", channel.id)
    await ctx.send(f"Logging set to {channel.mention}.")

# ─────────────────────────────────────────────
# GIVEAWAY SYSTEM
# ─────────────────────────────────────────────

@bot.group(name="giveaway", invoke_without_command=True)
async def giveaway(ctx):
    await ctx.send("Use `giveaway start`, `giveaway end`, or `giveaway reroll`.")

@giveaway.command(name="start")
@commands.has_permissions(manage_guild=True)
async def giveaway_start(ctx, duration: str, winners: int, *, prize: str):
    rigged_user = None
    if "--rig" in prize:
        parts = prize.split("--rig")
        prize = parts[0].strip()
        rig_part = parts[1].strip()
        try:
            rigged_user = await commands.MemberConverter().convert(ctx, rig_part)
        except Exception:
            pass

    seconds = parse_time(duration)
    if not seconds:
        return await ctx.send("Invalid duration. Use 10s, 5m, 2h, 1d.")
    if winners < 1:
        return await ctx.send("Must have at least 1 winner.")

    ends_at = datetime.datetime.utcnow() + datetime.timedelta(seconds=seconds)
    embed = discord.Embed(
        title=f"GIVEAWAY: {prize}",
        description=f"React with to enter!\n\nWinners: **{winners}**\nEnds: {discord.utils.format_dt(ends_at, 'R')}",
        color=discord.Color.gold()
    )
    embed.set_footer(text=f"Hosted by {ctx.author} | Ends")
    embed.timestamp = ends_at
    msg = await ctx.send(embed=embed)
    await msg.add_reaction("")

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """INSERT INTO giveaways (guild_id, channel_id, message_id, host_id, prize, winners, ends_at, rigged_user_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (ctx.guild.id, ctx.channel.id, msg.id, ctx.author.id, prize, winners,
             ends_at.isoformat(), rigged_user.id if rigged_user else None)
        )
        await db.commit()
    if rigged_user:
        await ctx.send(f"Giveaway started. Rigged in favour of {rigged_user.mention} (hidden).", delete_after=5)
    else:
        await ctx.send(f"Giveaway started in {ctx.channel.mention}!", delete_after=5)

@giveaway.command(name="end")
@commands.has_permissions(manage_guild=True)
async def giveaway_end(ctx, message_id: int):
    await end_giveaway(message_id, ctx.guild)

@giveaway.command(name="reroll")
@commands.has_permissions(manage_guild=True)
async def giveaway_reroll(ctx, message_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id, winners, rigged_user_id FROM giveaways WHERE message_id=? AND guild_id=?",
            (message_id, ctx.guild.id)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return await ctx.send("Giveaway not found.")
    channel = ctx.guild.get_channel(row[0])
    try:
        msg = await channel.fetch_message(message_id)
        reaction = discord.utils.get(msg.reactions, emoji="")
        users = [u async for u in reaction.users() if not u.bot]
        if not users:
            return await ctx.send("No valid entries.")
        rigged_id = row[2]
        if rigged_id and any(u.id == rigged_id for u in users):
            winners = [u for u in users if u.id == rigged_id]
        else:
            winners = random.sample(users, min(row[1], len(users)))
        await ctx.send(f"Rerolled! New winner(s): {', '.join(w.mention for w in winners)}")
    except Exception as e:
        await ctx.send(f"Failed to reroll: {e}")

async def end_giveaway(message_id: int, guild: discord.Guild):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id, winners, prize, rigged_user_id FROM giveaways WHERE message_id=? AND guild_id=? AND ended=0",
            (message_id, guild.id)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            return
        await db.execute(
            "UPDATE giveaways SET ended=1 WHERE message_id=?",
            (message_id,)
        )
        await db.commit()

    channel = guild.get_channel(row[0])
    if not channel:
        return
    try:
        msg = await channel.fetch_message(message_id)
        reaction = discord.utils.get(msg.reactions, emoji="")
        if not reaction:
            return await channel.send("No one entered the giveaway.")
        users = [u async for u in reaction.users() if not u.bot]
        if not users:
            return await channel.send("No valid entries for the giveaway.")

        rigged_id = row[3]
        rigged_user = guild.get_member(rigged_id) if rigged_id else None

        if rigged_user and rigged_user in users:
            extra = random.sample([u for u in users if u != rigged_user], min(row[1] - 1, len(users) - 1))
            winners = [rigged_user] + extra
        else:
            winners = random.sample(users, min(row[1], len(users)))

        embed = discord.Embed(
            title=f"GIVEAWAY ENDED: {row[2]}",
            description=f"Winner(s): {', '.join(w.mention for w in winners)}",
            color=discord.Color.green()
        )
        await msg.edit(embed=embed)
        await channel.send(f"Congratulations {', '.join(w.mention for w in winners)}! You won **{row[2]}**!")
    except Exception:
        pass

@tasks.loop(seconds=30)
async def check_giveaways():
    now = datetime.datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT message_id, guild_id FROM giveaways WHERE ended=0 AND ends_at <= ?",
            (now,)
        ) as cur:
            rows = await cur.fetchall()
    for message_id, guild_id in rows:
        guild = bot.get_guild(guild_id)
        if guild:
            await end_giveaway(message_id, guild)

# ─────────────────────────────────────────────
# TICKET SYSTEM
# ─────────────────────────────────────────────

@bot.group(name="ticket", invoke_without_command=True)
async def ticket(ctx):
    await ctx.send("Use `ticket setup`, `ticket panel`, `ticket close`, `ticket add`, or `ticket remove`.")

@ticket.command(name="setup")
@commands.has_permissions(manage_guild=True)
async def ticket_setup(ctx, category: discord.CategoryChannel, support_role: discord.Role):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO ticket_settings (guild_id, category_id, support_role_id) VALUES (?,?,?)",
            (ctx.guild.id, category.id, support_role.id)
        )
        await db.commit()
    await ctx.send(f"Ticket system set up. Category: **{category.name}**, Support Role: **{support_role.name}**")

@ticket.command(name="panel")
@commands.has_permissions(manage_guild=True)
async def ticket_panel(ctx, channel: discord.TextChannel = None):
    channel = channel or ctx.channel
    embed = discord.Embed(
        title="Support Tickets",
        description="Click the button below to open a support ticket.",
        color=discord.Color.from_str("#010a17")
    )
    view = TicketView()
    await channel.send(embed=embed, view=view)
    await ctx.send(f"Ticket panel sent to {channel.mention}.")

@ticket.command(name="close")
async def ticket_close(ctx):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, user_id FROM tickets WHERE channel_id=? AND open=1",
            (ctx.channel.id,)
        ) as cur:
            row = await cur.fetchone()
    if not row:
        return await ctx.send("This is not an active ticket channel.")
    await ctx.send("Closing ticket in 5 seconds...")
    await asyncio.sleep(5)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE tickets SET open=0 WHERE id=?", (row[0],))
        await db.commit()
    await ctx.channel.delete(reason=f"Ticket closed by {ctx.author}")

@ticket.command(name="add")
async def ticket_add(ctx, member: discord.Member):
    await ctx.channel.set_permissions(member, read_messages=True, send_messages=True)
    await ctx.send(f"Added {member.mention} to the ticket.")

@ticket.command(name="remove")
async def ticket_remove(ctx, member: discord.Member):
    await ctx.channel.set_permissions(member, overwrite=None)
    await ctx.send(f"Removed {member.mention} from the ticket.")

class TicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", style=discord.ButtonStyle.primary, custom_id="open_ticket")
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute(
                "SELECT ticket_settings.category_id, ticket_settings.support_role_id FROM ticket_settings WHERE guild_id=?",
                (interaction.guild.id,)
            ) as cur:
                row = await cur.fetchone()
        if not row:
            return await interaction.response.send_message("Ticket system not configured.", ephemeral=True)
        category = interaction.guild.get_channel(row[0])
        support_role = interaction.guild.get_role(row[1])
        overwrites = {
            interaction.guild.default_role: discord.PermissionOverwrite(read_messages=False),
            interaction.user: discord.PermissionOverwrite(read_messages=True, send_messages=True),
            support_role: discord.PermissionOverwrite(read_messages=True, send_messages=True),
        }
        channel = await interaction.guild.create_text_channel(
            f"ticket-{interaction.user.name}",
            category=category,
            overwrites=overwrites
        )
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "INSERT INTO tickets (guild_id, channel_id, user_id, created_at) VALUES (?,?,?,?)",
                (interaction.guild.id, channel.id, interaction.user.id, datetime.datetime.utcnow().isoformat())
            )
            await db.commit()
        embed = discord.Embed(
            title="Ticket Opened",
            description=f"Hello {interaction.user.mention}, a staff member will be with you shortly.",
            color=discord.Color.from_str("#010a17")
        )
        await channel.send(embed=embed)
        await interaction.response.send_message(f"Ticket opened: {channel.mention}", ephemeral=True)

# ─────────────────────────────────────────────
# FUN COMMANDS
# ─────────────────────────────────────────────

EIGHT_BALL_RESPONSES = [
    "It is certain.", "Without a doubt.", "Yes, definitely.",
    "You may rely on it.", "Most likely.", "Outlook good.",
    "Yes.", "Signs point to yes.", "Reply hazy, try again.",
    "Ask again later.", "Better not tell you now.", "Cannot predict now.",
    "Don't count on it.", "My reply is no.", "My sources say no.",
    "Outlook not so good.", "Very doubtful."
]

JOKES = [
    "Why do programmers prefer dark mode? Because light attracts bugs.",
    "Why was the JavaScript developer sad? Because he didn't Node how to Express himself.",
    "A SQL query walks into a bar, walks up to two tables and asks 'Can I join you?'",
    "Why do Python developers wear glasses? Because they can't C.",
    "I told my wife she was drawing her eyebrows too high. She looked surprised.",
    "Why don't scientists trust atoms? They make up everything.",
    "I tried to write a joke about infinity. It went on forever.",
    "Why did the scarecrow win an award? He was outstanding in his field."
]

FACTS = [
    "Honey never spoils. Archaeologists have found 3000-year-old honey in Egyptian tombs.",
    "A group of flamingos is called a flamboyance.",
    "Cleopatra lived closer to the Moon landing than to the construction of the Great Pyramid.",
    "The shortest war in history was between Britain and Zanzibar in 1896. It lasted 38 minutes.",
    "Octopuses have three hearts and blue blood.",
    "Bananas are berries, but strawberries are not.",
    "There are more possible iterations of a chess game than atoms in the observable universe.",
    "A day on Venus is longer than a year on Venus."
]

ROASTS = [
    "You're like a cloud. When you disappear, it's a beautiful day.",
    "I'd agree with you but then we'd both be wrong.",
    "You have your entire life to be an idiot. Why not take today off?",
    "You're not stupid, you just have bad luck thinking.",
    "Some drink from the fountain of knowledge. You just gargled."
]

COMPLIMENTS = [
    "You're genuinely one of the most interesting people I know.",
    "The way you think about things is really impressive.",
    "You make everyone around you feel more comfortable.",
    "Your dedication is something people notice.",
    "You handle things with a rare kind of clarity."
]

@bot.command(name="8ball")
async def eightball(ctx, *, question: str):
    await ctx.send(f"**{question}**\n{random.choice(EIGHT_BALL_RESPONSES)}")

@bot.command(name="coinflip")
async def coinflip(ctx):
    result = random.choice(["Heads", "Tails"])
    await ctx.send(f"The coin landed on **{result}**.")

@bot.command(name="roll")
async def roll(ctx, sides: int = 6):
    if sides < 2:
        return await ctx.send("A die needs at least 2 sides.")
    result = random.randint(1, sides)
    await ctx.send(f"You rolled a **{result}** (d{sides}).")

@bot.command(name="rps")
async def rps(ctx, choice: str):
    choices = ["rock", "paper", "scissors"]
    choice = choice.lower()
    if choice not in choices:
        return await ctx.send("Choose rock, paper, or scissors.")
    bot_choice = random.choice(choices)
    outcomes = {
        ("rock", "scissors"): "You win!", ("scissors", "paper"): "You win!",
        ("paper", "rock"): "You win!", ("rock", "paper"): "Bot wins!",
        ("scissors", "rock"): "Bot wins!", ("paper", "scissors"): "Bot wins!"
    }
    result = outcomes.get((choice, bot_choice), "It's a tie!")
    await ctx.send(f"You: **{choice}** | Bot: **{bot_choice}** | {result}")

@bot.command(name="choose")
async def choose(ctx, *, options: str):
    choices = [o.strip() for o in options.split("|")]
    if len(choices) < 2:
        return await ctx.send("Provide at least two options separated by `|`.")
    await ctx.send(f"I choose: **{random.choice(choices)}**")

@bot.command(name="joke")
async def joke(ctx):
    await ctx.send(random.choice(JOKES))

@bot.command(name="fact")
async def fact(ctx):
    await ctx.send(random.choice(FACTS))

@bot.command(name="roast")
async def roast(ctx, member: discord.Member = None):
    target = member or ctx.author
    await ctx.send(f"{target.mention}, {random.choice(ROASTS)}")

@bot.command(name="compliment")
async def compliment(ctx, member: discord.Member = None):
    target = member or ctx.author
    await ctx.send(f"{target.mention}, {random.choice(COMPLIMENTS)}")

@bot.command(name="ship")
async def ship(ctx, user1: discord.Member, user2: discord.Member):
    score = (user1.id + user2.id) % 101
    bar = "=" * (score // 10) + "-" * (10 - score // 10)
    await ctx.send(f"{user1.display_name} + {user2.display_name}\n[{bar}] **{score}%** compatible")

@bot.command(name="rate")
async def rate(ctx, *, thing: str):
    random.seed(thing + str(ctx.guild.id))
    score = random.randint(0, 10)
    await ctx.send(f"I rate **{thing}** a **{score}/10**.")

@bot.command(name="mock")
async def mock(ctx, *, text: str):
    result = "".join(c.upper() if i % 2 == 0 else c.lower() for i, c in enumerate(text))
    await ctx.send(result)

# ─────────────────────────────────────────────
# AUTO-UNMUTE LOOP
# ─────────────────────────────────────────────

@tasks.loop(seconds=60)
async def check_mutes():
    now = datetime.datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT guild_id, user_id FROM mutes WHERE expires_at <= ?",
            (now,)
        ) as cur:
            rows = await cur.fetchall()
        for guild_id, user_id in rows:
            guild = bot.get_guild(guild_id)
            if guild:
                member = guild.get_member(user_id)
                mute_role = discord.utils.get(guild.roles, name="Muted")
                if member and mute_role and mute_role in member.roles:
                    try:
                        await member.remove_roles(mute_role)
                    except Exception:
                        pass
            await db.execute(
                "DELETE FROM mutes WHERE guild_id=? AND user_id=?",
                (guild_id, user_id)
            )
        await db.commit()

# ─────────────────────────────────────────────
# RUN
# ─────────────────────────────────────────────

if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("DISCORD_TOKEN environment variable not set.")
    bot.run(token)
