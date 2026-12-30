"""Owner-approved memes, delivered as the clip the model named."""

import asyncio
from hashlib import sha256
from io import BytesIO
import json
import logging
from importlib.resources import files
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from urllib.parse import urlsplit

import aiohttp
import discord
from PIL import Image

from elbow_helper.core.paths import ApplicationPaths
from elbow_helper.agent.engine.models import AgentAttachment
from elbow_helper.infrastructure.gifs.images import library_preview
from ..files.gif_media import MAX_MEDIA_BYTES, MediaTags, download, provider_url

GROUPS = (
    "greeting", "goodbye", "agree", "refuse", "confused", "disbelief", "roast", "cringe",
    "laughing", "hype", "win", "loss", "sympathy", "angry", "shocked", "smug", "suspicious",
    "tired", "chaos",
)
LIBRARY = json.loads(files(__package__).joinpath("gif_library.json").read_text(encoding="utf-8"))
ITEM_BY_ID = {item["id"]: item for item in LIBRARY}
LOGGER = logging.getLogger(__name__)
MEDIA_EXTENSIONS = {".gif", ".png", ".jpg", ".webp"}


def catalogue_text():
    """List items under their group; the same bytes on every request keep the prompt cached."""
    lines = []
    for group in GROUPS:
        items = [item for item in ITEM_BY_ID.values() if item["group"] == group]
        if items:
            lines.append(group + ":")
            for item in items:
                line = f"{item['id']} = {item['use']} [{item['shows']}]"
                if caption := item.get("caption"):
                    line += f" caption: {caption}"
                lines.append(line)
    return "\n".join(lines)


def upload_limit(context):
    limit = getattr(getattr(context, "guild", None), "filesize_limit", None)
    return limit if isinstance(limit, int) and limit > 0 else discord.utils.DEFAULT_FILE_SIZE_LIMIT_BYTES


def library_directory(context):
    paths = getattr(context.bot, "paths", None) or ApplicationPaths.discover()
    return paths.data_root / "agent" / "gifs"


def preview_path(directory, item, data=None):
    """A changed link or replaced attachment gets a new preview."""
    source = item["media"].encode() if data is None else data
    return directory / "previews" / f"{item['id']}-{sha256(source).hexdigest()[:20]}.jpg"


def _cache_preview(path, data):
    sheet = library_preview(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
        temp.write(sheet)
        temp.close()
        Path(temp.name).replace(path)
    return sheet


def _read_preview(context, item):
    data = None
    if not provider_url(item["media"]):
        attachment = _read_media(context, item["media"])
        if attachment is None:
            return None, None
        data = attachment.data
    path = preview_path(library_directory(context), item, data)
    if path.is_file() and path.stat().st_size <= MAX_MEDIA_BYTES:
        sheet = path.read_bytes()
        try:
            with Image.open(BytesIO(sheet), formats=("JPEG",)) as image:
                if image.width * image.height <= 1_000_000:
                    image.load()
                    return path, sheet
        except (OSError, ValueError, Image.DecompressionBombError):
            LOGGER.warning("Discarding unreadable GIF preview for %s", item["id"])
    return path, _cache_preview(path, data) if data is not None else None


async def preview(context, item_id):
    """Only use the linked animation itself, never a related result from its page."""
    item = ITEM_BY_ID[item_id]
    try:
        path, sheet = await asyncio.to_thread(_read_preview, context, item)
        if sheet or path is None:
            return sheet
        async with asyncio.timeout(4):
            data = await download(context, item["media"])
            if data and not data.startswith((b"GIF87a", b"GIF89a")):
                tags = MediaTags()
                tags.feed(data.decode("utf-8", errors="replace"))
                link = next((url for url in tags.urls
                             if provider_url(url) and urlsplit(url).path.lower().endswith(".gif")), None)
                data = await download(context, link) if link else None
            if data and data.startswith((b"GIF87a", b"GIF89a")):
                return await asyncio.to_thread(_cache_preview, path, data)
    except (aiohttp.ClientError, OSError, EOFError, ValueError, Image.DecompressionBombError) as error:
        LOGGER.warning("GIF preview failed for %s: %s", item_id, error)
    return None


def _entry_key(entry):
    if not isinstance(entry, str):
        return None
    if Path(entry).name == entry and Path(entry).suffix.lower() in MEDIA_EXTENSIONS:
        return "attachment://" + entry
    try:
        if provider_url(entry):
            return entry
    except ValueError:
        pass
    return None


ITEM_BY_KEY = {key: item for item in LIBRARY if (key := _entry_key(item["media"]))}


def gif_description(item):
    """Keep the words visible in conversation history alongside the scene."""
    caption = item.get("caption")
    return f"{item['shows']}; caption: {caption}" if caption else item["shows"]


def sent_gif_text(item):
    return f"[GIF you sent: {gif_description(item)}]"


def describe_sent_gifs(text):
    """Name each library GIF in a line of an earlier reply by what it shows, not by its link or file name."""
    return "\n".join(sent_gif_text(ITEM_BY_KEY[line.strip()]) if line.strip() in ITEM_BY_KEY else line
                     for line in text.split("\n"))


def sent_gif_name_lines(names):
    """One line for each library GIF among these file names, saying what it shows."""
    return [sent_gif_text(ITEM_BY_KEY["attachment://" + name]) for name in names
            if "attachment://" + name in ITEM_BY_KEY]


def sent_gif_lines(message):
    """One line for each library GIF a message of the bot's own carries, saying what it shows."""
    return sent_gif_name_lines(item.filename for item in getattr(message, "attachments", ()))


def with_sent_gifs(content, names):
    """A row of the bot's own message: its content, then a line for each library GIF it carries."""
    return "\n".join(filter(None, (content, *sent_gif_name_lines(names))))


def own_message_text(message, identity=None):
    """The bot's own message as the model reads it: each library GIF it carries named by what it shows."""
    from elbow_helper.agent.conversation.text import message_text
    others = SimpleNamespace(
        content=describe_sent_gifs(message.content or ""), stickers=getattr(message, "stickers", ()),
        embeds=getattr(message, "embeds", ()),
        message_snapshots=getattr(message, "message_snapshots", ()),
        attachments=[item for item in getattr(message, "attachments", ())
                     if "attachment://" + item.filename not in ITEM_BY_KEY],
        mentions=getattr(message, "mentions", ()), guild=getattr(message, "guild", None))
    return "\n".join(filter(None, (message_text(others, identity=identity), *sent_gif_lines(message))))


def _read_media(context, entry):
    try:
        directory = library_directory(context).resolve()
        path = (directory / entry).resolve()
        if path.parent != directory:
            raise ValueError("Media must stay inside the GIF library")
        limit = upload_limit(context)
        if path.stat().st_size > limit:
            raise ValueError("Media exceeds the Discord upload limit")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if not data or len(data) > limit:
            raise ValueError("Media is empty or exceeds the Discord upload limit")
        return AgentAttachment(entry, data)
    except (OSError, ValueError, RuntimeError) as error:
        LOGGER.warning("Skipping agent GIF library file %s: %s", entry, error)
        return None


def clip_family(item_id):
    """Clips of one joke share an id apart from a trailing _2, _3 and so on."""
    return re.sub(r"_(?:[2-9]|[1-9]\d+)$", "", item_id)


def library_gif(context, item_id):
    """Deliver only the exact clip that was reviewed."""
    media = ITEM_BY_ID[item_id]["media"]
    key = _entry_key(media)
    seen = context.state.channel_gif_urls | context.state.used_gif_urls
    if key is None or (key in seen and not context.state.gif_requested):
        return None
    result = _read_media(context, media) if key.startswith("attachment://") else media
    if result is not None:
        context.state.gif_item_id = item_id
    return result


def channel_used_items(context):
    seen = context.state.channel_gif_urls | context.state.used_gif_urls
    return {item_id for item_id, item in ITEM_BY_ID.items() if _entry_key(item["media"]) in seen}


def channel_gif_urls(messages):
    """Reuse GIF URLs and attachment names from the authorized channel read."""
    from ..files.gif_media import gif_links
    urls = []
    for message in messages:
        try:
            urls.extend(gif_links(message))
        except ValueError:
            continue
    urls.extend(getattr(embed, "url", None) for message in messages
                for embed in getattr(message, "embeds", ()))
    seen = set(filter(None, urls))
    seen.update("attachment://" + item.filename for message in messages
                for item in getattr(message, "attachments", ())
                if Path(item.filename).suffix.lower() in MEDIA_EXTENSIONS)
    return seen
