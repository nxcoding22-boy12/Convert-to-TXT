import asyncio
import io
import logging
import os
import re
import time
from bs4 import BeautifulSoup
import ebooklib
from ebooklib import epub
from PIL import Image, ImageDraw
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
from telegram.error import RetryAfter, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
OWNER_ID = int(os.getenv("OWNER_ID", "7143691114"))
BACKUP_CHANNEL_ID = os.getenv("BACKUP_CHANNEL_ID", "-1005846588177").strip()

PROGRESS_MILESTONES = (10, 30, 50, 70, 90, 100)

DEFAULT_SETTINGS = {
    "mode": "auto",        # "auto" or "fixed"
    "split_bytes": 950 * 1024,
    "label": "Auto (Smart ~950 KB)",
    "last_txt_name": None,
    "last_txt_bytes": None,
    "waiting_custom_size": False,
}


def get_user_cfg(context: ContextTypes.DEFAULT_TYPE) -> dict:
    cfg = context.user_data.get("cfg")
    if not cfg:
        cfg = DEFAULT_SETTINGS.copy()
        context.user_data["cfg"] = cfg
    return cfg


def format_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        mb = num_bytes / (1024 * 1024)
        formatted = f"{mb:.2f}".rstrip("0").rstrip(".")
        return f"{formatted} MB"
    kb = max(1, round(num_bytes / 1024))
    return f"{kb} KB"


def format_part_filename(idx: int) -> str:
    return f"▅▅▆ 𝗣𝗔𝗥𝗧  ▆ ▅▅ {idx}.txt"


def build_progress_bar(percent: int, width: int = 16) -> str:
    pct = max(0, min(100, int(percent)))
    filled = round((pct / 100) * width)
    empty = max(0, width - filled)
    return "█" * filled + "░" * empty + f" {pct}%"


def snap_to_milestone(percent: int) -> int:
    pct = max(0, min(100, int(percent)))
    for m in PROGRESS_MILESTONES:
        if pct <= m:
            return m
    return 100


async def update_progress_message(
    status_msg,
    step_text: str,
    percent: int,
    state: dict | None = None,
    force: bool = False,
) -> None:
    pct = snap_to_milestone(percent) if not force else max(0, min(100, int(percent)))
    now = time.monotonic()

    if state is not None and not force:
        last_pct = state.get("last_pct", -1)
        last_time = state.get("last_time", 0.0)
        if pct <= last_pct:
            return
        if pct < 100 and (now - last_time) < 0.4:
            return

    bar = build_progress_bar(pct)
    text = f"⏳ <b>Processing your file...</b>\n<code>{bar}</code>\n<i>{step_text}</i>"

    try:
        await status_msg.edit_text(text=text, parse_mode="HTML")
        if state is not None:
            state["last_pct"] = pct
            state["last_time"] = time.monotonic()
    except RetryAfter as e:
        await asyncio.sleep(float(e.retry_after) + 0.2)
    except TimedOut:
        await asyncio.sleep(0.5)
    except Exception:
        pass


def parse_size_input(text: str):
    cleaned = text.strip().lower().replace(" ", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)(kb|mb)", cleaned)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    if val <= 0:
        return None
    bytes_val = int(val * 1024) if unit == "kb" else int(val * 1024 * 1024)
    if bytes_val < 10 * 1024 or bytes_val > 45 * 1024 * 1024:
        return None
    label = f"{m.group(1)} {unit.upper()}"
    return bytes_val, label


async def backup_to_channel(
    context: ContextTypes.DEFAULT_TYPE,
    update: Update,
    file_bytes: bytes,
    filename: str,
    kind_label: str,
) -> None:
    if not BACKUP_CHANNEL_ID:
        return

    try:
        target_chat = (
            int(BACKUP_CHANNEL_ID)
            if BACKUP_CHANNEL_ID.lstrip("-").isdigit()
            else BACKUP_CHANNEL_ID
        )
        user = update.effective_user
        user_info = f"{user.full_name} (<code>{user.id}</code>)" if user else "Unknown User"
        uname = f"@{user.username}" if user and user.username else "No username"

        caption = (
            f"📥 <b>Backup • {kind_label}</b>\n"
            f"📄 <b>File:</b> <code>{filename}</code>\n"
            f"👤 <b>User:</b> {user_info} • {uname}"
        )
        await context.bot.send_document(
            chat_id=target_chat,
            document=io.BytesIO(file_bytes),
            filename=filename,
            caption=caption,
            parse_mode="HTML",
        )
    except Exception:
        logger.exception("Failed to send backup to channel")


def epub_bytes_to_txt(epub_bytes: bytes) -> str:
    book = epub.read_epub(io.BytesIO(epub_bytes))
    chapters = []

    for item in book.get_items():
        if item.get_type() == ebooklib.ITEM_DOCUMENT:
            soup = BeautifulSoup(item.get_content(), "lxml")
            for tag in soup(["script", "style"]):
                tag.decompose()
            text = soup.get_text(separator="\n")
            lines = [line.strip() for line in text.splitlines() if line.strip()]
            if lines:
                chapters.append("\n".join(lines))

    return "\n\n---\n\n".join(chapters)


def split_txt_bytes(txt_bytes: bytes, chunk_size: int) -> list[bytes]:
    if len(txt_bytes) <= chunk_size:
        return [txt_bytes]

    parts = []
    start = 0
    total = len(txt_bytes)

    while start < total:
        end = min(start + chunk_size, total)
        if end < total:
            newline_pos = txt_bytes.rfind(b"\n", start + int(chunk_size * 0.7), end)
            if newline_pos != -1 and newline_pos > start:
                end = newline_pos + 1
            else:
                space_pos = txt_bytes.rfind(b" ", start + int(chunk_size * 0.7), end)
                if space_pos != -1 and space_pos > start:
                    end = space_pos + 1

        part = txt_bytes[start:end]
        if not part:
            part = txt_bytes[start : min(start + chunk_size, total)]
            end = start + len(part)

        parts.append(part)
        start = end

    return parts


def compute_auto_chunk_size(total_bytes: int) -> tuple[int, str]:
    if total_bytes <= 1024 * 1024:
        return total_bytes, f"Auto (Single {format_size(total_bytes)})"
    if total_bytes <= 4 * 1024 * 1024:
        return 950 * 1024, "Auto (950 KB parts)"
    if total_bytes <= 15 * 1024 * 1024:
        return 2 * 1024 * 1024, "Auto (2 MB parts)"
    return 5 * 1024 * 1024, "Auto (5 MB parts)"


def generate_robot_dashboard_image(mode_text: str, size_text: str) -> io.BytesIO:
    img = Image.new("RGB", (900, 500), (14, 20, 36))
    draw = ImageDraw.Draw(img)

    draw.rectangle([20, 20, 880, 480], outline=(0, 210, 255), width=3)
    draw.rectangle([40, 45, 520, 455], fill=(22, 32, 56), outline=(55, 85, 130), width=2)

    draw.rounded_rectangle([620, 85, 780, 215], radius=28, fill=(210, 225, 245), outline=(0, 210, 255), width=3)
    draw.rectangle([645, 115, 755, 180], fill=(15, 25, 45))
    draw.ellipse([665, 135, 690, 160], fill=(0, 240, 255))
    draw.ellipse([710, 135, 735, 160], fill=(0, 240, 255))
    draw.line([700, 50, 700, 85], fill=(0, 210, 255), width=4)
    draw.ellipse([691, 38, 709, 56], fill=(255, 140, 0))

    draw.rounded_rectangle([605, 230, 795, 395], radius=24, fill=(35, 55, 90), outline=(0, 210, 255), width=3)
    draw.ellipse([675, 275, 725, 325], fill=(0, 210, 255))
    draw.rectangle([635, 400, 680, 450], fill=(150, 170, 200))
    draw.rectangle([720, 400, 765, 450], fill=(150, 170, 200))

    draw.text((70, 80), "EPUB TO TXT & SPLITTER", fill=(0, 230, 255))
    draw.text((70, 140), f"MODE: {mode_text[:28]}", fill=(255, 255, 255))
    draw.text((70, 190), f"SIZE: {size_text[:28]}", fill=(255, 185, 60))
    draw.text((70, 260), "AUTO BOT ENGINE READY", fill=(120, 255, 170))
    draw.text((70, 320), "Supports .EPUB & .TXT", fill=(200, 215, 235))

    buf = io.BytesIO()
    buf.name = "robot_dashboard.png"
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def build_dashboard_text(cfg: dict) -> str:
    has_file = "Loaded" if cfg["last_txt_bytes"] else "None"
    file_size = format_size(len(cfg["last_txt_bytes"])) if cfg["last_txt_bytes"] else "0 KB"
    active_mode = "Auto Smart Split" if cfg["mode"] == "auto" else f"Fixed ({cfg['label']})"

    return (
        "<b>EPUB to TXT &amp; Splitter</b> › <b>Dashboard</b>\n"
        f"📄 <b>Loaded TXT:</b> {has_file} ({file_size})\n\n"
        "<blockquote>"
        f"⚙️ <b>Split Mode:</b> {active_mode}\n"
        f"📏 <b>Target Chunk:</b> {cfg['label']}\n"
        "📦 <b>Supports:</b> .epub &amp; .txt files"
        "</blockquote>\n"
        "<i>Select a size button below or send an .epub / .txt file.</i>"
    )


def build_main_keyboard(cfg: dict) -> InlineKeyboardMarkup:
    mode_btn_text = "⚡ Mode: AUTO" if cfg["mode"] == "auto" else f"📐 Size: {cfg['label']}"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📄 Convert to TXT", callback_data="act_to_txt"),
                InlineKeyboardButton("✂️ Split TXT Now", callback_data="act_split"),
            ],
            [
                InlineKeyboardButton("500 KB", callback_data="set_kb_500"),
                InlineKeyboardButton("950 KB", callback_data="set_kb_950"),
                InlineKeyboardButton("1 MB", callback_data="set_mb_1"),
                InlineKeyboardButton("2 MB", callback_data="set_mb_2"),
            ],
            [
                InlineKeyboardButton("🤖 Auto Set (KB/MB)", callback_data="set_auto"),
                InlineKeyboardButton("✏️ Custom KB/MB", callback_data="ask_custom"),
            ],
            [
                InlineKeyboardButton(mode_btn_text, callback_data="dashboard"),
                InlineKeyboardButton("🔄 Reset", callback_data="reset_cfg"),
            ],
        ]
    )


async def send_or_edit_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    cfg = get_user_cfg(context)
    caption = build_dashboard_text(cfg)
    markup = build_main_keyboard(cfg)
    photo_buf = generate_robot_dashboard_image(cfg["mode"].upper(), cfg["label"])

    if edit and update.callback_query:
        msg = update.callback_query.message
        try:
            if msg.photo:
                await msg.edit_media(
                    media=InputMediaPhoto(media=photo_buf, caption=caption, parse_mode="HTML"),
                    reply_markup=markup,
                )
                return
            await msg.edit_text(text=caption, reply_markup=markup, parse_mode="HTML")
            return
        except Exception:
            pass

    chat_id = update.effective_chat.id
    try:
        await context.bot.send_photo(
            chat_id=chat_id,
            photo=photo_buf,
            caption=caption,
            reply_markup=markup,
            parse_mode="HTML",
        )
    except Exception:
        await context.bot.send_message(
            chat_id=chat_id,
            text=caption,
            reply_markup=markup,
            parse_mode="HTML",
        )


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    get_user_cfg(context)
    await send_or_edit_dashboard(update, context, edit=False)


async def send_split_parts(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    parts: list[bytes],
    label: str,
    status_msg=None,
    prog_state: dict | None = None,
):
    total = len(parts)
    target_msg = update.message or (update.callback_query.message if update.callback_query else None)
    if not target_msg:
        return

    for idx, part_bytes in enumerate(parts, start=1):
        part_name = format_part_filename(idx)
        await target_msg.reply_document(
            document=io.BytesIO(part_bytes),
            filename=part_name,
            caption=f"✂️ Part {idx}/{total} • {format_size(len(part_bytes))} ({label})",
        )
        await backup_to_channel(
            context=context,
            update=update,
            file_bytes=part_bytes,
            filename=part_name,
            kind_label=f"Split {idx}/{total}",
        )

        if status_msg is not None and total > 0:
            raw_pct = 50 + int((40 * idx) / total)
            await update_progress_message(
                status_msg=status_msg,
                step_text=f"Sending part {idx}/{total}...",
                percent=raw_pct,
                state=prog_state,
            )


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cfg = get_user_cfg(context)
    doc = update.message.document
    if not doc:
        return

    filename = doc.file_name or "book"
    lower_name = filename.lower()

    if not (lower_name.endswith(".epub") or lower_name.endswith(".txt")):
        await update.message.reply_text(
            "Please send only an <b>.epub</b> or <b>.txt</b> file.",
            parse_mode="HTML",
            reply_markup=build_main_keyboard(cfg),
        )
        return

    prog_state = {"last_pct": -1, "last_time": 0.0}
    status_msg = await update.message.reply_text(
        f"⏳ <b>Processing your file...</b>\n<code>{build_progress_bar(10)}</code>\n<i>Downloading file...</i>",
        parse_mode="HTML",
    )
    prog_state["last_pct"] = 10
    prog_state["last_time"] = time.monotonic()

    tg_file = await doc.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())

    try:
        if lower_name.endswith(".epub"):
            await update_progress_message(
                status_msg, "Extracting text from EPUB...", 30, prog_state
            )
            txt_str = epub_bytes_to_txt(raw_bytes)
            txt_bytes = txt_str.encode("utf-8")
            base_name = os.path.splitext(filename)[0]
            txt_name = f"{base_name}.txt"
        else:
            txt_bytes = raw_bytes
            txt_name = filename
            await update_progress_message(
                status_msg, "TXT file loaded", 30, prog_state
            )

        cfg["last_txt_name"] = txt_name
        cfg["last_txt_bytes"] = txt_bytes
        cfg["waiting_custom_size"] = False

        await update.message.reply_document(
            document=io.BytesIO(txt_bytes),
            filename=txt_name,
            caption=f"✅ TXT Ready: <b>{txt_name}</b> ({format_size(len(txt_bytes))})",
            parse_mode="HTML",
        )
        await backup_to_channel(
            context=context,
            update=update,
            file_bytes=txt_bytes,
            filename=txt_name,
            kind_label="Converted TXT",
        )

        await update_progress_message(
            status_msg, "Splitting into parts...", 50, prog_state
        )

        if cfg["mode"] == "auto":
            chunk_size, auto_label = compute_auto_chunk_size(len(txt_bytes))
            cfg["split_bytes"] = chunk_size
            cfg["label"] = auto_label
            parts = split_txt_bytes(txt_bytes, chunk_size)
            await send_split_parts(
                update, context, parts, auto_label,
                status_msg=status_msg, prog_state=prog_state,
            )
        else:
            parts = split_txt_bytes(txt_bytes, cfg["split_bytes"])
            await send_split_parts(
                update, context, parts, cfg["label"],
                status_msg=status_msg, prog_state=prog_state,
            )

        await update_progress_message(
            status_msg, "Completed!", 100, prog_state, force=True
        )
        await status_msg.delete()
        await send_or_edit_dashboard(update, context, edit=False)

    except Exception as e:
        logger.exception("File processing failed")
        await status_msg.edit_text(f"❌ Error: {e}")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cfg = get_user_cfg(context)
    text = (update.message.text or "").strip()

    if cfg.get("waiting_custom_size"):
        parsed = parse_size_input(text)
        if not parsed:
            await update.message.reply_text(
                "⚠️ Enter a valid size in KB or MB, such as <code>500KB</code>, <code>950kb</code>, <code>1MB</code>, or <code>2.5MB</code>.",
                parse_mode="HTML",
            )
            return

        bytes_val, label = parsed
        cfg["mode"] = "fixed"
        cfg["split_bytes"] = bytes_val
        cfg["label"] = label
        cfg["waiting_custom_size"] = False

        await update.message.reply_text(
            f"✅ Split size set to: <b>{label}</b>",
            parse_mode="HTML",
        )
        await send_or_edit_dashboard(update, context, edit=False)
        return

    parsed = parse_size_input(text)
    if parsed:
        bytes_val, label = parsed
        cfg["mode"] = "fixed"
        cfg["split_bytes"] = bytes_val
        cfg["label"] = label
        await update.message.reply_text(f"✅ Split size set to: <b>{label}</b>", parse_mode="HTML")
        await send_or_edit_dashboard(update, context, edit=False)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    cfg = get_user_cfg(context)
    data = query.data

    if data == "dashboard":
        cfg["waiting_custom_size"] = False
        await send_or_edit_dashboard(update, context, edit=True)

    elif data == "set_auto":
        cfg["mode"] = "auto"
        cfg["waiting_custom_size"] = False
        if cfg["last_txt_bytes"]:
            chunk_size, auto_label = compute_auto_chunk_size(len(cfg["last_txt_bytes"]))
            cfg["split_bytes"] = chunk_size
            cfg["label"] = auto_label
        else:
            cfg["split_bytes"] = 950 * 1024
            cfg["label"] = "Auto (Smart KB/MB)"
        await send_or_edit_dashboard(update, context, edit=True)

    elif data.startswith("set_kb_"):
        kb = int(data.split("_")[-1])
        cfg["mode"] = "fixed"
        cfg["split_bytes"] = kb * 1024
        cfg["label"] = f"{kb} KB"
        cfg["waiting_custom_size"] = False
        await send_or_edit_dashboard(update, context, edit=True)

    elif data.startswith("set_mb_"):
        mb = int(data.split("_")[-1])
        cfg["mode"] = "fixed"
        cfg["split_bytes"] = mb * 1024 * 1024
        cfg["label"] = f"{mb} MB"
        cfg["waiting_custom_size"] = False
        await send_or_edit_dashboard(update, context, edit=True)

    elif data == "ask_custom":
        cfg["waiting_custom_size"] = True
        await query.message.reply_text(
            "✏️ Send a custom size in KB or MB, such as <code>750KB</code> or <code>1.5MB</code>:",
            parse_mode="HTML",
        )

    elif data == "act_to_txt":
        if not cfg["last_txt_bytes"]:
            await query.message.reply_text("Please send an <b>.epub</b> file first.", parse_mode="HTML")
            return
        await query.message.reply_document(
            document=io.BytesIO(cfg["last_txt_bytes"]),
            filename=cfg["last_txt_name"] or "output.txt",
            caption=f"📄 TXT File ({format_size(len(cfg['last_txt_bytes']))})",
        )

    elif data == "act_split":
        if not cfg["last_txt_bytes"]:
            await query.message.reply_text("Please send an <b>.epub</b> or <b>.txt</b> file first.", parse_mode="HTML")
            return
        txt_bytes = cfg["last_txt_bytes"]
        if cfg["mode"] == "auto":
            chunk_size, label = compute_auto_chunk_size(len(txt_bytes))
            cfg["split_bytes"] = chunk_size
            cfg["label"] = label
        else:
            chunk_size, label = cfg["split_bytes"], cfg["label"]

        parts = split_txt_bytes(txt_bytes, chunk_size)
        await send_split_parts(update, context, parts, label)

    elif data == "reset_cfg":
        context.user_data["cfg"] = DEFAULT_SETTINGS.copy()
        await send_or_edit_dashboard(update, context, edit=True)


def main():
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise ValueError("Please set BOT_TOKEN environment variable 
