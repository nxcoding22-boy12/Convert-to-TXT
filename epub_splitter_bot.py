import io
import logging
import os
import re
from bs4 import BeautifulSoup
import ebooklib
from ebooklib import epub
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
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
BACKUP_CHANNEL_ID = os.getenv("BACKUP_GROUP_ID", "-1006093383312").strip()

DEFAULT_SETTINGS = {
    "split_bytes": 950 * 1024,
    "label": "950 KB",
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
    return f"▅▅▆ 𝗣𝗔𝗥𝗧 ▅▅▅ {idx}.txt"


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


def build_dashboard_text(cfg: dict) -> str:
    has_file = "Loaded" if cfg["last_txt_bytes"] else "None"
    file_size = format_size(len(cfg["last_txt_bytes"])) if cfg["last_txt_bytes"] else "0 KB"

    return (
        "<b>EPUB to TXT &amp; Splitter</b> › <b>Dashboard</b>\n"
        f"📄 <b>Loaded TXT:</b> {has_file} ({file_size})\n\n"
        "<blockquote>"
        f"📏 <b>Target Chunk:</b> {cfg['label']}\n"
        "📦 <b>Supports:</b> .epub &amp; .txt files"
        "</blockquote>\n"
        "<i>Select a size button below or send an .epub / .txt file.</i>"
    )


def build_main_keyboard(cfg: dict) -> InlineKeyboardMarkup:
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
                InlineKeyboardButton("✏️ Custom KB/MB", callback_data="ask_custom"),
                InlineKeyboardButton("🔄 Reset", callback_data="reset_cfg"),
            ],
            [
                InlineKeyboardButton(f"📐 Current Size: {cfg['label']}", callback_data="dashboard"),
            ],
        ]
    )


async def send_or_edit_dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE, edit: bool = False):
    cfg = get_user_cfg(context)
    text = build_dashboard_text(cfg)
    markup = build_main_keyboard(cfg)

    if edit and update.callback_query and update.callback_query.message:
        msg = update.callback_query.message
        try:
            await msg.edit_text(text=text, reply_markup=markup, parse_mode="HTML")
            return
        except Exception:
            pass

    chat_id = update.effective_chat.id
    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=markup,
        parse_mode="HTML",
    )


async def post_init(application: Application):
    commands = [
        BotCommand("start", "Home / Dashboard"),
        BotCommand("convert", "Send loaded TXT file"),
        BotCommand("split", "Split loaded TXT now"),
        BotCommand("size", "Show size presets"),
        BotCommand("custom", "Set custom KB/MB size"),
        BotCommand("reset", "Reset settings & file"),
        BotCommand("help", "How to use this bot"),
    ]
    try:
        await application.bot.set_my_commands(commands)
    except Exception:
        logger.exception("Failed to set bot commands")


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    get_user_cfg(context)
    await send_or_edit_dashboard(update, context, edit=False)


async def convert_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cfg = get_user_cfg(context)
    if not cfg["last_txt_bytes"]:
        await update.message.reply_text("Please send an <b>.epub</b> file first.", parse_mode="HTML")
        return
    await update.message.reply_document(
        document=io.BytesIO(cfg["last_txt_bytes"]),
        filename=cfg["last_txt_name"] or "output.txt",
        caption=f"📄 TXT File ({format_size(len(cfg['last_txt_bytes']))})",
    )


async def split_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cfg = get_user_cfg(context)
    if not cfg["last_txt_bytes"]:
        await update.message.reply_text("Please send an <b>.epub</b> or <b>.txt</b> file first.", parse_mode="HTML")
        return
    parts = split_txt_bytes(cfg["last_txt_bytes"], cfg["split_bytes"])
    await send_split_parts(update, context, parts, cfg["label"])


async def size_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_or_edit_dashboard(update, context, edit=False)


async def custom_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cfg = get_user_cfg(context)
    cfg["waiting_custom_size"] = True
    await update.message.reply_text(
        "✏️ Send a custom size in KB or MB, such as <code>750KB</code> or <code>1.5MB</code>:",
        parse_mode="HTML",
    )


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["cfg"] = DEFAULT_SETTINGS.copy()
    await update.message.reply_text("🔄 Settings and loaded file reset.")
    await send_or_edit_dashboard(update, context, edit=False)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "<b>EPUB to TXT &amp; Splitter — Help</b>\n\n"
        "1. Send an <b>.epub</b> or <b>.txt</b> file.\n"
        "2. Bot converts EPUB to TXT, backs it up, and splits it.\n"
        "3. Use the <b>Menu</b> button or dashboard buttons to change chunk size.",
        parse_mode="HTML",
    )


async def send_split_parts(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    parts: list[bytes],
    label: str,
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

    status_msg = await update.message.reply_text("⏳ Processing your file...")
    tg_file = await doc.get_file()
    raw_bytes = bytes(await tg_file.download_as_bytearray())

    try:
        if lower_name.endswith(".epub"):
            txt_str = epub_bytes_to_txt(raw_bytes)
            txt_bytes = txt_str.encode("utf-8")
            base_name = os.path.splitext(filename)[0]
            txt_name = f"{base_name}.txt"
        else:
            txt_bytes = raw_bytes
            txt_name = filename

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

        parts = split_txt_bytes(txt_bytes, cfg["split_bytes"])
        await send_split_parts(update, context, parts, cfg["label"])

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
                "⚠️ Enter a valid size in KB or MB, such as <code>750KB</code>, <code>900kb</code>, <code>800kb</code>, or <code>2.5MB</code>.",
                parse_mode="HTML",
            )
            return

        bytes_val, label = parsed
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

    elif data.startswith("set_kb_"):
        kb = int(data.split("_")[-1])
        cfg["split_bytes"] = kb * 1024
        cfg["label"] = f"{kb} KB"
        cfg["waiting_custom_size"] = False
        await send_or_edit_dashboard(update, context, edit=True)

    elif data.startswith("set_mb_"):
        mb = int(data.split("_")[-1])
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
        parts = split_txt_bytes(cfg["last_txt_bytes"], cfg["split_bytes"])
        await send_split_parts(update, context, parts, cfg["label"])

    elif data == "reset_cfg":
        context.user_data["cfg"] = DEFAULT_SETTINGS.copy()
        await send_or_edit_dashboard(update, context, edit=True)


def main():
    if BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        raise ValueError("Please set BOT_TOKEN environment variable or in the script.")

    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("convert", convert_cmd))
    app.add_handler(CommandHandler("split", split_cmd))
    app.add_handler(CommandHandler("size", size_cmd))
    app.add_handler(CommandHandler("custom", custom_cmd))
    app.add_handler(CommandHandler("reset", reset_cmd))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.Document.ALL, handle_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    print("Bot is running...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
