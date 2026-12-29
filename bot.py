
import os
import sqlite3
import logging
from datetime import datetime

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
)
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "shipping_bot.sqlite3")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
log = logging.getLogger(__name__)

PACKAGES = {
    "p1": ("الباقة الأولى", 5000),
    "p2": ("الباقة الثانية", 10000),
    "p3": ("الباقة الثالثة", 20000),
}

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

db.execute("""
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    name TEXT,
    balance INTEGER DEFAULT 0,
    banned INTEGER DEFAULT 0
)
""")

db.execute("""
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    package TEXT,
    uid TEXT,
    receipt TEXT,
    status TEXT DEFAULT 'pending',
    created_at TEXT
)
""")

db.commit()


def main_menu():
    return ReplyKeyboardMarkup(
        [
            ["🎮 طلب شحن Taka Live"],
            ["📋 طلباتي", "💰 رصيدي"],
            ["ℹ️ المساعدة"]
        ],
        resize_keyboard=True
    )


def is_admin(user_id):
    return user_id == ADMIN_ID


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    db.execute(
        "INSERT OR IGNORE INTO users(user_id,name) VALUES(?,?)",
        (user.id, user.first_name or "")
    )
    db.commit()

    row = db.execute(
        "SELECT banned FROM users WHERE user_id=?",
        (user.id,)
    ).fetchone()

    if row["banned"]:
        await update.message.reply_text("حسابك محظور. راجع الإدارة.")
        return

    await update.message.reply_text(
        "أهلاً بك في بوت الشحن 🌟\nاختر الخدمة من القائمة:",
        reply_markup=main_menu()
    )


async def balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    row = db.execute(
        "SELECT balance FROM users WHERE user_id=?",
        (user_id,)
    ).fetchone()

    await update.message.reply_text(
        f"رصيدك الحالي: {row['balance']} دينار"
    )


async def my_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    rows = db.execute(
        "SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10",
        (user_id,)
    ).fetchall()

    if not rows:
        await update.message.reply_text("لا توجد لديك طلبات حتى الآن.")
        return

    message = "📋 طلباتك:\n\n"

    for order in rows:
        message += (
            f"رقم الطلب: {order['id']}\n"
            f"الباقة: {order['package']}\n"
            f"UID: {order['uid']}\n"
            f"الحالة: {order['status']}\n\n"
        )

    await update.message.reply_text(message)


async def begin_order(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton(
            f"{name} - {price} دينار",
            callback_data=f"package_{key}"
        )]
        for key, (name, price) in PACKAGES.items()
    ]

    await update.message.reply_text(
        "اختر باقة الشحن:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def package_selected(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    key = query.data.replace("package_", "")

    if key not in PACKAGES:
        return

    context.user_data["package"] = key
    context.user_data["step"] = "uid"

    await query.message.reply_text(
        "أرسل UID الخاص بحسابك في Taka Live.\n"
        "ملاحظة: التحقق الحقيقي من الحساب غير متاح حتى ربط API موثّق."
    )


async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    message = update.message.text.strip()
    step = context.user_data.get("step")

    if step == "uid":
        if not message.isdigit() or not (5 <= len(message) <= 20):
            await update.message.reply_text("أرسل UID رقميًا صحيحًا.")
            return

        context.user_data["uid"] = message
        context.user_data["step"] = "receipt"

        await update.message.reply_text(
            "أرسل صورة إيصال الدفع حتى يراجعها المشرف."
        )
        return

    if message == "🎮 طلب شحن Taka Live":
        await begin_order(update, context)

    elif message == "💰 رصيدي":
        await balance(update, context)

    elif message == "📋 طلباتي":
        await my_orders(update, context)

    elif message == "ℹ️ المساعدة":
        await update.message.reply_text(
            "للمساعدة تواصل مع إدارة البوت."
        )


async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("step") != "receipt":
        return

    user_id = update.effective_user.id
    package_key = context.user_data.get("package")
    uid = context.user_data.get("uid")

    if not package_key or not uid:
        await update.message.reply_text("ابدأ طلبًا جديدًا أولاً.")
        return

    package_name, price = PACKAGES[package_key]
    photo_id = update.message.photo[-1].file_id

    cursor = db.execute(
        """INSERT INTO orders
        (user_id, package, uid, receipt, status, created_at)
        VALUES (?, ?, ?, ?, 'pending', ?)""",
        (
            user_id,
            package_name,
            uid,
            photo_id,
            datetime.now().isoformat()
        )
    )
    db.commit()

    order_id = cursor.lastrowid

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ قبول الطلب",
                callback_data=f"approve_{order_id}"
            ),
            InlineKeyboardButton(
                "❌ رفض الطلب",
                callback_data=f"reject_{order_id}"
            )
        ]
    ])

    await context.bot.send_photo(
        chat_id=ADMIN_ID,
        photo=photo_id,
        caption=(
            f"طلب شحن جديد #{order_id}\n"
            f"المستخدم: {user_id}\n"
            f"UID: {uid}\n"
            f"الباقة: {package_name}\n"
            f"السعر: {price} دينار"
        ),
        reply_markup=keyboard
    )

    await update.message.reply_text(
        f"تم إرسال طلبك رقم {order_id} إلى الإدارة للمراجعة.",
        reply_markup=main_menu()
    )

    context.user_data.clear()


async def admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not is_admin(query.from_user.id):
        await query.message.reply_text("غير مسموح لك.")
        return

    action, order_id = query.data.split("_")
    order_id = int(order_id)

    order = db.execute(
        "SELECT * FROM orders WHERE id=?",
        (order_id,)
    ).fetchone()

    if not order:
        await query.message.reply_text("الطلب غير موجود.")
        return

    if order["status"] != "pending":
        await query.message.reply_text("تمت معالجة هذا الطلب مسبقًا.")
        return

    if action == "approve":
        status = "approved"
        message = "تم قبول طلبك. يرجى انتظار تأكيد الشحن."
    else:
        status = "rejected"
        message = "تم رفض طلبك. تواصل مع الإدارة."

    db.execute(
        "UPDATE orders SET status=? WHERE id=?",
        (status, order_id)
    )
    db.commit()

    await context.bot.send_message(
        chat_id=order["user_id"],
        text=f"طلبك رقم {order_id}: {message}"
    )

    await query.message.reply_text(
        f"تم تحديث حالة الطلب إلى: {status}"
    )


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("غير مسموح لك.")
        return

    rows = db.execute(
        "SELECT * FROM orders ORDER BY id DESC LIMIT 20"
    ).fetchall()

    if not rows:
        await update.message.reply_text("لا توجد طلبات.")
        return

    message = "لوحة الطلبات:\n\n"

    for order in rows:
        message += (
            f"#{order['id']} | {order['package']} | "
            f"{order['uid']} | {order['status']}\n"
        )

    await update.message.reply_text(message)


async def add_balance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    if len(context.args) != 2:
        await update.message.reply_text(
            "الاستخدام:\n/addbalance USER_ID AMOUNT"
        )
        return

    try:
        user_id = int(context.args[0])
        amount = int(context.args[1])
    except ValueError:
        await update.message.reply_text("تأكد من الأرقام.")
        return

    if amount <= 0:
        await update.message.reply_text("المبلغ يجب أن يكون موجبًا.")
        return

    db.execute(
        "INSERT OR IGNORE INTO users(user_id,name) VALUES(?,?)",
        (user_id, "")
    )
    db.execute(
        "UPDATE users SET balance=balance+? WHERE user_id=?",
        (amount, user_id)
    )
    db.commit()

    await update.message.reply_text("تمت إضافة الرصيد.")


async def ban_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    if len(context.args) != 1:
        await update.message.reply_text("/ban USER_ID")
        return

    try:
        user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("رقم المستخدم غير صحيح.")
        return

    db.execute(
        "INSERT OR IGNORE INTO users(user_id,name) VALUES(?,?)",
        (user_id, "")
    )
    db.execute(
        "UPDATE users SET banned=1 WHERE user_id=?",
        (user_id,)
    )
    db.commit()

    await update.message.reply_text("تم حظر المستخدم.")


async def unban_user(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return

    if len(context.args) != 1:
        await update.message.reply_text("/unban USER_ID")
        return

    try:
        user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("رقم المستخدم غير صحيح.")
        return

    db.execute(
        "UPDATE users SET banned=0 WHERE user_id=?",
        (user_id,)
    )
    db.commit()

    await update.message.reply_text("تم رفع الحظر.")


def main():
    if not BOT_TOKEN:
        raise RuntimeError("أضف BOT_TOKEN في Environment Variables")

    if not ADMIN_ID:
        raise RuntimeError("أضف ADMIN_ID في Environment Variables")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("admin", admin_panel))
    app.add_handler(CommandHandler("addbalance", add_balance))
    app.add_handler(CommandHandler("ban", ban_user))
    app.add_handler(CommandHandler("unban", unban_user))

    app.add_handler(
        CallbackQueryHandler(
            package_selected,
            pattern=r"^package_"
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            admin_action,
            pattern=r"^(approve|reject)_"
        )
    )

    app.add_handler(
        MessageHandler(filters.PHOTO, receive_photo)
    )
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text)
    )

    log.info("Bot started")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
