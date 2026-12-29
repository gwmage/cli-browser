import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .agent import run_task
from .profiles import RequestSettings
from .task_cli import _agent_flags, _config
from .workspace import Workspace, WorkspaceError


@dataclass(frozen=True)
class Message:
    provider: str
    event: str
    user: str
    channel: str
    prompt: str


class Inbox:
    def __init__(self, workspace: Workspace, config: dict, settings: RequestSettings, users: list[str], channels: list[str]):
        self.workspace = workspace
        self.config = config
        self.settings = settings
        self.users, self.channels = frozenset(users), frozenset(channels)
        self.capacity = asyncio.Semaphore(4)

    def accepts(self, message: Message) -> bool:
        return (bool(message.event and message.prompt.strip()) and message.user in self.users
                and message.channel in self.channels)

    async def handle(self, message: Message, reply: Callable[[str], Awaitable[None]]) -> None:
        if not self.accepts(message):
            return
        async with self.capacity:
            event = f"{message.provider}:{message.channel}:{message.event}"
            task = await asyncio.to_thread(self.workspace.create_for_event, event, message.prompt, self.config)
            if task is None:
                return
            try:
                result = await run_task(self.workspace, task["id"], self.settings)
                summary = result.get("answer") or f"Task {result['status']}. Check its details in the CLI."
            except WorkspaceError:
                summary = "Task was saved but could not start. Check its settings in the CLI."
            await reply(f"{summary[:1500]}\n\nTask {task['id']}")


def _token(variable: str) -> str:
    token = os.getenv(variable, "")
    if not token or any(char.isspace() for char in token):
        raise WorkspaceError(f"Set {variable} to the bot credential for this connector.")
    return token


async def _telegram(inbox: Inbox) -> None:
    from telegram import LinkPreviewOptions, Update
    from telegram.ext import Application, CommandHandler

    app = Application.builder().token(_token("CLI_BROWSER_TELEGRAM_TOKEN")).concurrent_updates(4).build()

    async def handle(update, context):
        sender, chat, received = update.effective_user, update.effective_chat, update.effective_message
        if sender is None or chat is None or received is None or sender.is_bot:
            return
        message = Message("telegram", f"{context.bot.id}:{update.update_id}", str(sender.id), str(chat.id), " ".join(context.args))

        async def reply(text: str):
            await received.reply_text(text, link_preview_options=LinkPreviewOptions(is_disabled=True))

        await inbox.handle(message, reply)

    app.add_handler(CommandHandler("browser", handle))
    async with app:
        await app.start()
        try:
            await app.updater.start_polling(allowed_updates=[Update.MESSAGE])
            await asyncio.Event().wait()
        finally:
            if app.updater.running:
                await app.updater.stop()
            await app.stop()


async def _slack(inbox: Inbox) -> None:
    from slack_bolt.async_app import AsyncApp
    from slack_bolt.adapter.socket_mode.async_handler import AsyncSocketModeHandler

    app = AsyncApp(token=_token("CLI_BROWSER_SLACK_BOT_TOKEN"))

    @app.command("/browser")
    async def handle(ack, body, client):
        await ack()
        trigger = body.get("trigger_id")
        event = f"{body.get('api_app_id', '')}:{trigger}" if trigger else ""
        message = Message("slack", event, body.get("user_id", ""), body.get("channel_id", ""), body.get("text", ""))

        async def reply(text: str):
            await client.chat_postEphemeral(channel=message.channel, user=message.user, text=text,
                                            blocks=[{"type": "section", "text": {"type": "plain_text", "text": text}}])

        await inbox.handle(message, reply)

    handler = AsyncSocketModeHandler(app, _token("CLI_BROWSER_SLACK_APP_TOKEN"))
    try:
        await handler.start_async()
    finally:
        await handler.close_async()


async def _discord(inbox: Inbox, guild_id: int | None) -> None:
    import discord
    from discord import app_commands

    class BrowserBot(discord.Client):
        async def setup_hook(self):
            if guild_id is not None:
                guild = discord.Object(id=guild_id)
                tree.copy_global_to(guild=guild)
                await tree.sync(guild=guild)
            else:
                await tree.sync()

    bot = BrowserBot(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none())
    tree = app_commands.CommandTree(bot)

    @tree.command(name="browser", description="Run a browser task on your linked CLI Browser host.")
    async def handle(interaction: discord.Interaction, prompt: str):
        message = Message("discord", str(interaction.id), str(interaction.user.id), str(interaction.channel_id), prompt)
        if not inbox.accepts(message):
            await interaction.response.send_message("This command is not enabled for your user or channel.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)

        async def reply(text: str):
            await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

        await inbox.handle(message, reply)

    async with bot:
        await bot.start(_token("CLI_BROWSER_DISCORD_TOKEN"))


def add_messenger_commands(commands) -> None:
    parser = commands.add_parser("messenger", help="Receive /browser tasks through an approved bot account.")
    parser.add_argument("provider", choices=("telegram", "slack", "discord"))
    parser.add_argument("--allow-user", action="append", required=True, metavar="USER_ID")
    parser.add_argument("--allow-channel", action="append", required=True, metavar="CHANNEL_ID")
    parser.add_argument("--discord-guild", type=int, metavar="GUILD_ID", help="Register the command in one Discord server.")
    _agent_flags(parser)


def messenger_command(args, settings: RequestSettings) -> int:
    if not os.getenv("OPENAI_API_KEY"):
        raise WorkspaceError("Set OPENAI_API_KEY before starting a messenger connector.")
    config = _config(args)
    inbox = Inbox(Workspace(args.workspace), config, settings, args.allow_user, args.allow_channel)
    try:
        if args.provider == "slack":
            asyncio.run(_slack(inbox))
        elif args.provider == "discord":
            asyncio.run(_discord(inbox, args.discord_guild))
        else:
            asyncio.run(_telegram(inbox))
    except ImportError as exc:
        raise WorkspaceError('Install the bot SDKs with pip install -e ".[messengers,agent]".') from exc
    except WorkspaceError:
        raise
    except Exception as exc:
        raise WorkspaceError(f"The {args.provider} connector stopped ({type(exc).__name__}).") from None
    return 0
