import os
import sqlite3
import logging
from datetime import datetime, timezone

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

# ---------------- إعدادات البوت ----------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "PUT_YOUR_BOT_TOKEN_HERE")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))  # رقم حساب المشرف في تيليجرام

# عدّل أسماء الباقات وأسعارها كما تريد
PACKAGES = {
    "p1": {"name": "الباقة الصغيرة", "price": "5,000 دينار"},
    "p2": {"name": "الباقة المتوسطة", "price": "10,000 دينار"},
    "p3": {"name": "الباقة الكبيرة", "price": "20,000 دينار"},
}

DB_PATH = os.getenv("DB_PATH", "orders.db")
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

WAIT_ACCOUNT_ID = "wait_account_id"
WAIT_RECEIPT = "wait_receipt"


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                account_id TEXT NOT NULL,
                package_key TEXT NOT NULL,
                package_name TEXT NOT NULL,
                price TEXT NOT NULL,
                receipt_file_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
        """)


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 شراء / شحن", callback_data="buy")],
        [InlineKeyboardButton("📦 الباقات والأسعار", callback_data="packages")],
        [InlineKeyboardButton("ℹ️ التعليمات", callback_data="help")]
    ])


def packages_text():
    lines = ["📦 الباقات المتاحة:"]
    for item in PACKAGES.values():
        lines.append(f"• {item['name']} — {item['price']}")
    return "\n".join(lines)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "أهلاً بك في بوت الشحن 🤖\nاختر من القائمة:",
        reply_markup=main_keyboard()
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "تم إلغاء العملية. يمكنك البدء من جديد بالضغط على /start",
        reply_markup=main_keyboard()
    )


async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "buy":
        rows = []
        for key, item in PACKAGES.items():
            rows.append([InlineKeyboardButton(
                f"{item['name']} — {item['price']}",
                callback_data=f"package:{key}"
            )])
        rows.append([InlineKeyboardButton("إلغاء", callback_data="cancel")])
        await query.message.reply_text(
            "اختر الباقة المطلوبة:", reply_markup=InlineKeyboardMarkup(rows)
        )

    elif data == "packages":
        await query.message.reply_text(packages_text(), reply_markup=main_keyboard())

    elif data == "help":
        await query.message.reply_text(
            "طريقة الطلب:\n"
            "1) اختر الباقة.\n"
            "2) أرسل معرف الحساب (ID).\n"
            "3) أرسل صورة إيصال الدفع.\n"
            "4) ينتظر الطلب مراجعة المشرف.\n\n"
            "استخدم /cancel لإلغاء الطلب.",
            reply_markup=main_keyboard()
        )

    elif data.startswith("package:"):
        key = data.split(":", 1)[1]
        if key not in PACKAGES:
            await query.message.reply_text("هذه الباقة غير متاحة حالياً.")
            return
        context.user_data["package_key"] = key
        context.user_data["state"] = WAIT_ACCOUNT_ID
        item = PACKAGES[key]
        await query.message.reply_text(
            f"اخترت {item['name']} بسعر {item['price']}.\n"
            "أرسل الآن معرف الحساب (ID) الذي تريد شحنه:"
        )

    elif data == "cancel":
        context.user_data.clear()
        await query.message.reply_text("تم إلغاء الطلب.", reply_markup=main_keyboard())

    elif data.startswith("approve:") or data.startswith("reject:"):
        if update.effective_user.id != ADMIN_ID:
            await query.message.reply_text("هذا الخيار مخصص للمشرف فقط.")
            return

        action, order_id_text = data.split(":", 1)
        try:
            order_id = int(order_id_text)
        except ValueError:
            await query.message.reply_text("رقم الطلب غير صحيح.")
            return

        new_status = "approved" if action == "approve" else "rejected"
        with db() as conn:
            row = conn.execute(
                "SELECT user_id, status FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
            if not row:
                await query.message.reply_text("لم يتم العثور على الطلب.")
                return
            if row["status"] != "pending":
                await query.message.reply_text("تمت معالجة هذا الطلب سابقاً.")
                return
            conn.execute(
                "UPDATE orders SET status = ? WHERE id = ?",
                (new_status, order_id)
            )

        if action == "approve":
            message = f"✅ تم قبول طلب الشحن رقم #{order_id}. يرجى انتظار تنفيذ الشحن."
        else:
            message = f"❌ تم رفض طلب الشحن رقم #{order_id}. إذا كان هناك خطأ، تواصل مع الإدارة."

        try:
            await context.bot.send_message(chat_id=row["user_id"], text=message)
        except Exception:
            logger.exception("Could not notify customer for order %s", order_id)

        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text(f"تم تحديث حالة الطلب #{order_id}.")


async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get("state")
    if state == WAIT_ACCOUNT_ID:
        account_id = update.message.text.strip()
        if len(account_id) < 2 or len(account_id) > 80:
            await update.message.reply_text("المعرف غير واضح. أرسله مرة أخرى (من 2 إلى 80 حرفاً).")
            return
        context.user_data["account_id"] = account_id
        context.user_data["state"] = WAIT_RECEIPT
        await update.message.reply_text(
            "تم حفظ معرف الحساب.\n"
            "أرسل الآن صورة واضحة لإيصال الدفع (صورة فقط)، أو استخدم /cancel للإلغاء."
        )
    else:
        await update.message.reply_text(
            "اختر أحد الأزرار أو اكتب /start للبدء.",
            reply_markup=main_keyboard()
        )


async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("state") != WAIT_RECEIPT:
        await update.message.reply_text("للبدء بطلب جديد، اكتب /start ثم اختر شراء / شحن.")
        return

    if ADMIN_ID == 0:
        await update.message.reply_text("البوت غير مكتمل الإعداد: يجب ضبط ADMIN_ID أولاً.")
        return

    key = context.user_data.get("package_key")
    if key not in PACKAGES or not context.user_data.get("account_id"):
        context.user_data.clear()
        await update.message.reply_text("انتهت بيانات الطلب. اكتب /start وابدأ من جديد.")
        return

    item = PACKAGES[key]
    photo = update.message.photo[-1]
    user = update.effective_user
    username = f"@{user.username}" if user.username else user.full_name

    with db() as conn:
        cur = conn.execute("""
            INSERT INTO orders
            (user_id, username, account_id, package_key, package_name,
             price, receipt_file_id, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
        """, (
            user.id, username, context.user_data["account_id"], key,
            item["name"], item["price"], photo.file_id,
            datetime.now(timezone.utc).isoformat()
        ))
        order_id = cur.lastrowid

    caption = (
        f"🆕 طلب شحن جديد #{order_id}\n"
        f"👤 العميل: {username}\n"
        f"🆔 معرف الحساب: {context.user_data['account_id']}\n"
        f"📦 الباقة: {item['name']}\n"
        f"💰 السعر: {item['price']}\n"
        f"🕒 الحالة: بانتظار المراجعة"
    )
    admin_keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ قبول الطلب", callback_data=f"approve:{order_id}"),
        InlineKeyboardButton("❌ رفض الطلب", callback_data=f"reject:{order_id}")
    ]])

    try:
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=photo.file_id,
            caption=caption,
            reply_markup=admin_keyboard
        )
    except Exception:
        logger.exception("Failed to send order to admin")
        await update.message.reply_text(
            f"تم تسجيل الطلب رقم #{order_id}، لكن تعذر إرسال إشعار للمشرف. "
            "يرجى التواصل مع الإدارة."
        )
        context.user_data.clear()
        return

    await update.message.reply_text(
        f"✅ تم استلام طلبك رقم #{order_id} وإرسال الإيصال للمشرف.\n"
        "سيتم إشعارك بعد مراجعة الطلب.",
        reply_markup=main_keyboard()
    )
    context.user_data.clear()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    logger.exception("Unhandled exception:", exc_info=context.error)


def main():
    if BOT_TOKEN == "PUT_YOUR_BOT_TOKEN_HERE" or not BOT_TOKEN:
        raise RuntimeError("ضع توكن البوت في متغير البيئة BOT_TOKEN ولا تضعه داخل الكود المنشور.")
    if ADMIN_ID == 0:
        raise RuntimeError("اضبط ADMIN_ID على رقم حساب المشرف في تيليجرام.")

    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.add_error_handler(error_handler)

    logger.info("Bot is running...")
    app.run_polling()


if __name__ == "__main__":
    main()
