import io
import json
import logging
import os
import re
from bs4 import BeautifulSoup
import ebooklib
from ebooklib import epub
from PIL import Image, ImageDraw
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update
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
OWNER_ID = int(os.getenv("OWNER_ID", "123456789"))
OWNER_USERNAME = os.getenv("OWNER_USERNAME", "@YourOwnerUsername")
APPROVED_FILE = os.getenv("APPROVED_FILE", "approved_users.json")

DEFAULT_SETTINGS = {
    "mode": "auto",        # "auto" or "fixed"
    "split_bytes": 950 * 1024,
    "label": "Auto (Smart ~950 KB)",
    "last_txt_name": None,
    "last_txt_bytes": None,
    "waiting_custom_size": False,
}


def load_approved_users() -> set[int]:
    if not os.path.exists(APPROVED_FILE):
        return {OWNER_ID}
    try:
        with open(APPROVED_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        users = {int(uid) for uid in data.get("approved", [])}
        users.add(OWNER_ID)
        return users
    except Exception:
        return {OWNER_ID}


def save_approved_users(users: set[int]) -> None:
    users.add(OWNER_ID)
    with open(APPROVED_FILE, "w", encoding="utf-8") as f:
        json.dump({"approved": sorted(users)}, f, indent=2)


APPROVED_USERS: set[int] = load_approved_users()


def is_authorized(user_id: int | None) -> bool:
    if user_id is None:
        return False
    return user_id == OWNER_ID or user_id in APPROVED_USERS


def owner_contact_text() -> str:
    if OWNER_USERNAME:
        uname = OWNER_USERNAME if OWNER_USERNAME.startswith("@") else f"@{OWNER_USERNAME}"
        return f"<code>{uname}</code>"
    return f"<code>{OWNER_ID}</code>"


async def notify_owner_access_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.id == OWNER_ID:
        return

    req_key = f"req_sent_{user.id}"
    if context.bot_data.get(req_key):
        return
    context.bot_data[req_key] = True

    username_str = f"@{user.username}" if user.username else "No username"
    text = (
        "🔔 <b>New Bot Access Request</b>\n\n"
        f"👤 <b>Name:</b> {user.full_name}\n"
        f"🔗 <b>Username:</b> {username_str}\n"
        f"🆔 <b>User ID:</b> <code>{user.id}</code>"
    )
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"acc_approve_{user.id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"acc_reject_{user.id}"),
            ]
        ]
    )

    try:
        await context.bot.send_message(
            chat_id=OWNER_ID,
            text=text,
            reply_markup=keyboard,
            parse_mode="HTML",
        )
    except Exception:
        pass


async def send_approval_required(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await notify_owner_access_request(update, context)

    msg = (
        "🔒 <b>Approval Required</b>\n\n"
        "You do not have permission to use this bot yet.\n"
        "An access request has been sent to the Bot Owner for approval.\n\n"
        f"💬 <b>Contact Owner:</b> {owner_contact_text()}\n"
        "<i>Please wait until the Owner approves your request.</i>"
    )
    if update.callback_query:
        await update.callback_query.answer("Approval required!", show_alert=True)
        await update.callback_query.message.reply_text(msg, parse_mode="HTML")
    elif update.message:
        await update.message.reply_text(msg, parse_mode="HTML")


async def handle_access_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    query = update.callback_query
    if not query or not query.data:
        return False

    data = query.data
    if not (data.startswith("acc_approve_") or data.startswith("acc_reject_")):
        return False

    if query.from_user.id != OWNER_ID:
        await query.answer("Only the Bot Owner can do this.", show_alert=True)
        return True

    target_id = int(data.split("_")[-1])
    context.bot_data.pop(f"req_sent_{target_id}", None)

    if data.startswith("acc_approve_"):
        APPROVED_USERS.add(target_id)
        save_approved_users(APPROVED_USERS)
        await query.answer("User approved!")
        await query.edit_message_text(
            f"✅ <b>Access Approved</b> for user <code>{target_id}</code>.",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="✅ <b>Access Granted!</b> Your request has been approved. Send /start to begin.",
                parse_mode="HTML",
            )
        except Exception:
            pass
    else:
        APPROVED_USERS.discard(target_id)
        save_approved_users(APPROVED_USERS)
        await query.answer("User rejected.")
        await query.edit_message_text(
            f"❌ <b>Access Rejected</b> for user <code>{target_id}</code>.",
            parse_mode="HTML",
        )
        try:
            await context.bot.send_message(
                chat_id=target_id,
                text="❌ <b>Access Denied.</b> Your request was not approved.",
                parse_mode="HTML",
            )
        except Exception:
            pass

    return True


async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: <code>/approve 123456789</code>", parse_mode="HTML")
        return
    try:
        uid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid user ID.")
        return

    APPROVED_USERS.add(uid)
    save_approved_users(APPROVED_USERS)
    context.bot_data.pop(f"req_sent_{uid}", None)
    await update.message.reply_text(f"✅ Approved <code>{uid}</code>", parse_mode="HTML")


async def revoke_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or update.effective_user.id != OWNER_ID:
        return
    if not context.args:
        await update.message.reply_text("Usage: <code>/revoke 123456789</code>", parse_mode="HTML")
        return
    try:
        uid = int(context.args[0])
    except ValueError:
        await update.message.reply_text("Invalid user ID.")
        return

    if uid == OWNER_ID:
        await update.message.reply_text("Owner access cannot be revoked.")
        return

    APPROVED_USERS.discard(uid)
    save_approved_users(APPROVED_USERS)
    await update.message.reply_text(f"🚫 Revoked access for <code>{uid}</code>", parse_mode="HTML")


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
    user_id = update.effective_user.id if update.effective_user else None
    if not is_authorized(user_id):
        await send_approval_required(update, context)
        return
    get_user_cfg(context)
    await send_or_edit_dashboard(update, context, edit=False)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id if update.effective_user else None
    if not is_authorized(user_id):
        await send_approval_required(update, context)
        return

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
            base_name = os.path.splitext(filename)[0]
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

        if cfg["mode"] == "auto":
            chunk_size, auto_label = compute_auto_chunk_size(len(txt_bytes))
            cfg["split_bytes"] = chunk_size
            cfg["label"] = auto_label
            parts = split_txt_bytes(txt_bytes, chunk_size)
            await send_split_parts(update, base_name, parts, auto_label)
        else:
            parts = split_txt_bytes(txt_bytes, cfg["split_bytes"])
            await send_split_parts(update, base_name, parts, cfg["label"])

        await status_msg.delete()
        await send_or_edit_dashboard(update, context, edit=False)

    except Exception as e:
        logger.exception("File processing failed")
        await status_msg.edit_text(f"❌ Error: {e}")


async def send_split_parts(update: Update, base_name: str, parts: list[bytes], label: str):
    total = len(parts)
    for idx, part_bytes in enumerate(parts, start=1):
        part_name = f"{base_name}_part_{idx:02d}_of_{total:02d}.txt"
        await update.message.reply_document(
            document=io.BytesIO(part_bytes),
            filename=part_name,
            caption=f"✂️ Part {idx}/{total} • {format_size(len(part_bytes))} ({label})",
        )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id if update.effective_user else None
    if not is_authorized(user_id):
        await send_approval_required(update, context)
        return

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
    if not query:
        return

    if await handle_access_callback(update, context):
        return

    user_id = query.from_user.id if query.from_user else None
    if not is_authorized(user_id):
        await send_approval_required(update, context)
        return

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
                
