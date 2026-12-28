
import os
import re
import sqlite3
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup
)
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, filters
)

# ==================================================
# الإعدادات
# ==================================================

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "orders.db")
TZ = ZoneInfo("Asia/Baghdad")

PACKAGES = {
    "p1": {"name": "الباقة الصغيرة", "price": 5000},
    "p2": {"name": "الباقة المتوسطة", "price": 10000},
    "p3": {"name": "الباقة الكبيرة", "price": 20000},
}

REWARD_EVERY = 10
REWARD_AMOUNT = 5000

WAIT_COUPON = "wait_coupon"
WAIT_UID = "wait_uid"
WAIT_RECEIPT = "wait_receipt"
ADMIN_ADD = "admin_add"
ADMIN_REMOVE = "admin_remove"
ADMIN_BAN = "admin_ban"
ADMIN_UNBAN = "admin_unban"
ADMIN_COUPON = "admin_coupon"

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)


def now():
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    return con


def is_admin(uid):
    with db() as con:
        return con.execute(
            "SELECT 1 FROM admins WHERE user_id=?", (uid,)
        ).fetchone() is not None


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS admins(
                user_id INTEGER PRIMARY KEY,
                added_at TEXT
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS users(
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                full_name TEXT,
                status TEXT DEFAULT 'approved',
                joined_at TEXT,
                referrer_id INTEGER,
                balance INTEGER DEFAULT 0
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS orders(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                username TEXT,
                account_id TEXT NOT NULL,
                package_key TEXT NOT NULL,
                package_name TEXT NOT NULL,
                price TEXT NOT NULL,
                receipt_file_id TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS coupons(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT UNIQUE,
                discount_type TEXT,
                discount_value INTEGER,
                max_uses INTEGER,
                used_count INTEGER DEFAULT 0,
                expires_at TEXT,
                active INTEGER DEFAULT 1,
                created_at TEXT
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS coupon_uses(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                coupon_id INTEGER,
                user_id INTEGER,
                order_id INTEGER,
                used_at TEXT,
                UNIQUE(coupon_id, user_id, order_id)
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS referrals(
                invited_user_id INTEGER PRIMARY KEY,
                referrer_id INTEGER NOT NULL,
                joined_at TEXT,
                qualified_at TEXT,
                qualified_order_id INTEGER
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS rewards(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                milestone INTEGER,
                amount INTEGER,
                created_at TEXT,
                UNIQUE(user_id, milestone)
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS operation_log(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                order_id INTEGER,
                operation TEXT,
                details TEXT,
                created_at TEXT
            )
        """)

        # إضافة أعمدة جديدة دون حذف الطلبات القديمة
        columns = {
            r["name"] for r in
            con.execute("PRAGMA table_info(orders)").fetchall()
        }

        additions = {
            "updated_at": "TEXT",
            "completed_at": "TEXT",
            "admin_id": "INTEGER",
            "coupon_code": "TEXT",
            "original_price": "INTEGER DEFAULT 0",
            "final_price": "INTEGER DEFAULT 0",
        }

        for name, kind in additions.items():
            if name not in columns:
                con.execute(
                    f"ALTER TABLE orders ADD COLUMN {name} {kind}"
                )

        # المدير الأساسي
        if ADMIN_ID:
            con.execute(
                "INSERT OR IGNORE INTO admins(user_id,added_at) VALUES(?,?)",
                (ADMIN_ID, now())
            )

        # المستخدمون الموجودون في الطلبات القديمة
        con.execute("""
            INSERT OR IGNORE INTO users(
                user_id,username,full_name,status,joined_at
            )
            SELECT user_id,username,username,'approved',created_at
            FROM orders
        """)


def log_operation(user_id, operation, details="", order_id=None):
    with db() as con:
        con.execute("""
            INSERT INTO operation_log(
                user_id,order_id,operation,details,created_at
            ) VALUES(?,?,?,?,?)
        """, (user_id, order_id, operation, details, now()))


def register_user(user, referrer=None):
    with db() as con:
        old = con.execute(
            "SELECT user_id FROM users WHERE user_id=?",
            (user.id,)
        ).fetchone()

        if old:
            con.execute("""
                UPDATE users SET username=?,full_name=?
                WHERE user_id=?
            """, (
                user.username or "",
                user.full_name or "",
                user.id
            ))
            return False

        status = "approved" if is_admin(user.id) else "pending"

        con.execute("""
            INSERT INTO users(
                user_id,username,full_name,status,joined_at,referrer_id
            ) VALUES(?,?,?,?,?,?)
        """, (
            user.id,
            user.username or "",
            user.full_name or "",
            status,
            now(),
            referrer
        ))

        if referrer and referrer != user.id:
            con.execute("""
                INSERT OR IGNORE INTO referrals(
                    invited_user_id,referrer_id,joined_at
                ) VALUES(?,?,?)
            """, (user.id, referrer, now()))

        return True


def user_status(uid):
    with db() as con:
        row = con.execute(
            "SELECT status FROM users WHERE user_id=?", (uid,)
        ).fetchone()
    return row["status"] if row else None


# ==================================================
# القوائم
# ==================================================

def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛒 شراء / شحن", callback_data="buy")],
        [InlineKeyboardButton("📦 الباقات والأسعار", callback_data="packages")],
        [InlineKeyboardButton("🎁 دعوة الأصدقاء", callback_data="referrals")],
        [InlineKeyboardButton("🎟 أكواد الخصم", callback_data="coupons")],
        [InlineKeyboardButton("📋 طلباتي وسجل العمليات", callback_data="my_orders")],
        [InlineKeyboardButton("ℹ️ التعليمات", callback_data="help")]
    ])


def admin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👥 طلبات الانضمام", callback_data="adm_users")],
        [InlineKeyboardButton("🧾 طلبات الشحن", callback_data="adm_orders")],
        [InlineKeyboardButton("🎟 إنشاء كود خصم", callback_data="adm_coupon")],
        [InlineKeyboardButton("📊 التقارير", callback_data="adm_stats")],
        [InlineKeyboardButton("👤 إضافة مدير", callback_data="adm_add")],
        [InlineKeyboardButton("➖ حذف مدير", callback_data="adm_remove")],
        [InlineKeyboardButton("🚫 حظر مستخدم", callback_data="adm_ban")],
        [InlineKeyboardButton("🔓 فك الحظر", callback_data="adm_unban")],
        [InlineKeyboardButton("📜 سجل العمليات", callback_data="adm_logs")]
    ])


def packages_keyboard():
    rows = []
    for key, item in PACKAGES.items():
        rows.append([
            InlineKeyboardButton(
                f"{item['name']} - {item['price']:,} دينار",
                callback_data=f"package:{key}"
            )
        ])
    rows.append([InlineKeyboardButton("رجوع", callback_data="home")])
    return InlineKeyboardMarkup(rows)


# ==================================================
# الإشعارات
# ==================================================

async def notify_admins(context, text, keyboard=None):
    with db() as con:
        ids = [
            r["user_id"] for r in
            con.execute("SELECT user_id FROM admins").fetchall()
        ]

    for admin in ids:
        try:
            await context.bot.send_message(
                admin, text, reply_markup=keyboard
            )
        except Exception:
            logger.exception("Admin notification failed")


async def notify_user(context, uid, text):
    try:
        await context.bot.send_message(uid, text)
    except Exception:
        logger.exception("User notification failed")


# ==================================================
# الدعوات والمكافآت
# ==================================================

def referral_stats(uid):
    with db() as con:
        total = con.execute("""
            SELECT COUNT(*) n FROM referrals
            WHERE referrer_id=?
        """, (uid,)).fetchone()["n"]

        qualified = con.execute("""
            SELECT COUNT(*) n FROM referrals
            WHERE referrer_id=? AND qualified_at IS NOT NULL
        """, (uid,)).fetchone()["n"]

        balance = con.execute(
            "SELECT balance FROM users WHERE user_id=?", (uid,)
        ).fetchone()

        rewards_count = con.execute("""
            SELECT COALESCE(SUM(amount),0) n
            FROM rewards WHERE user_id=?
        """, (uid,)).fetchone()["n"]

    return total, qualified, balance["balance"] if balance else 0, rewards_count


async def referral_page(update, context, uid):
    total, qualified, balance, earned = referral_stats(uid)
    bot = await context.bot.get_me()
    link = f"https://t.me/{bot.username}?start=ref_{uid}"

    progress = qualified % REWARD_EVERY
    remaining = REWARD_EVERY - progress

    text = (
        "🎁 نظام دعوة الأصدقاء\n\n"
        f"💰 مكافأتك: {REWARD_AMOUNT:,} رصيد\n"
        f"👥 إجمالي المنضمين: {total}\n"
        f"✅ الأصدقاء الذين أكملوا الشحن: {qualified}\n"
        f"🏆 المكافآت المستلمة: {earned:,}\n"
        f"💳 رصيدك الحالي: {balance:,}\n\n"
        f"📈 تقدمك: {progress}/{REWARD_EVERY}\n"
        f"باقي {remaining} أصدقاء مؤهلين للمكافأة.\n\n"
        "الشروط:\n"
        "1- ينضم الصديق من رابطك.\n"
        "2- تتم الموافقة على حسابه.\n"
        "3- ينفذ طلب شحن فعلياً.\n"
        "4- يؤكد المدير اكتمال الشحن.\n\n"
        f"رابط دعوتك:\n{link}"
    )

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔗 مشاركة رابط الدعوة", url=
            f"https://t.me/share/url?url={link}")],
        [InlineKeyboardButton("🔙 القائمة الرئيسية", callback_data="home")]
    ])

    await update.callback_query.message.reply_text(
        text, reply_markup=keyboard
    )


def qualify_referral(invited_uid, order_id):
    with db() as con:
        ref = con.execute("""
            SELECT referrer_id,qualified_at
            FROM referrals WHERE invited_user_id=?
        """, (invited_uid,)).fetchone()

        if not ref or ref["qualified_at"]:
            return None

        con.execute("""
            UPDATE referrals
            SET qualified_at=?,qualified_order_id=?
            WHERE invited_user_id=?
        """, (now(), order_id, invited_uid))

        referrer = ref["referrer_id"]

        count = con.execute("""
            SELECT COUNT(*) n FROM referrals
            WHERE referrer_id=? AND qualified_at IS NOT NULL
        """, (referrer,)).fetchone()["n"]

        if count % REWARD_EVERY == 0:
            milestone = count // REWARD_EVERY
            con.execute("""
                INSERT OR IGNORE INTO rewards(
                    user_id,milestone,amount,created_at
                ) VALUES(?,?,?,?)
            """, (referrer, milestone, REWARD_AMOUNT, now()))

            inserted = con.execute(
                "SELECT changes() n"
            ).fetchone()["n"]

            if inserted:
                con.execute("""
                    UPDATE users SET balance=balance+?
                    WHERE user_id=?
                """, (REWARD_AMOUNT, referrer))

                con.execute("""
                    INSERT INTO operation_log(
                        user_id,order_id,operation,details,created_at
                    ) VALUES(?,?,?,?,?)
                """, (
                    referrer, order_id, "referral_reward",
                    f"مكافأة دعوة {count} أصدقاء: {REWARD_AMOUNT}",
                    now()
                ))
                return referrer

    return None


# ==================================================
# أكواد الخصم
# ==================================================

def get_coupon(code):
    with db() as con:
        row = con.execute("""
            SELECT * FROM coupons
            WHERE code=? AND active=1
        """, (code.upper(),)).fetchone()

    if not row:
        return None, "الكود غير موجود أو غير فعال."

    if row["expires_at"] and row["expires_at"] < now():
        return None, "انتهت صلاحية هذا الكود."

    if row["max_uses"] > 0 and row["used_count"] >= row["max_uses"]:
        return None, "اكتمل عدد استخدامات هذا الكود."

    return row, None


def discount_price(price, coupon):
    if not coupon:
        return price

    if coupon["discount_type"] == "percent":
        discount = price * coupon["discount_value"] // 100
    else:
        discount = coupon["discount_value"]

    return max(0, price - discount)


async def show_coupons(message):
    with db() as con:
        rows = con.execute("""
            SELECT code,discount_type,discount_value,expires_at
            FROM coupons WHERE active=1
            ORDER BY id DESC LIMIT 20
        """).fetchall()

    if not rows:
        await message.reply_text("لا توجد أكواد خصم فعالة حالياً.")
        return

    lines = ["🎟 أكواد الخصم المتاحة:"]
    for r in rows:
        kind = "%" if r["discount_type"] == "percent" else " دينار"
        lines.append(
            f"• {r['code']} - خصم {r['discount_value']}{kind}"
            f"\nينتهي: {r['expires_at']}"
        )

    await message.reply_text("\n".join(lines))


# ==================================================
# بدء البوت
# ==================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    user = update.effective_user

    referrer = None
    if context.args:
        match = re.fullmatch(r"ref_(\d+)", context.args[0])
        if match:
            referrer = int(match.group(1))

    is_new = register_user(user, referrer)

    if is_admin(user.id):
        await update.message.reply_text(
            "مرحباً بك في لوحة الإدارة.", reply_markup=admin_keyboard()
        )
        return

    status = user_status(user.id)

    if status == "banned":
        await update.message.reply_text("حسابك محظور.")
        return

    if status == "pending":
        await update.message.reply_text(
            "تم استلام طلب انضمامك. انتظر موافقة المدير."
        )
        if is_new:
            await notify_admins(
                context,
                f"🆕 مستخدم جديد\n"
                f"الاسم: {user.full_name}\n"
                f"ID: {user.id}\n"
                f"الوقت: {now()}",
                InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "✅ موافقة", callback_data=f"userapprove:{user.id}"
                    ),
                    InlineKeyboardButton(
                        "🚫 حظر", callback_data=f"userban:{user.id}"
                    )
                ]])
            )
        return

    await update.message.reply_text(
        "أهلاً بك في متجرنا 🤖\nاختر الخدمة المطلوبة:",
        reply_markup=main_keyboard()
    )


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text(
        "تم إلغاء العملية.", reply_markup=main_keyboard()
    )


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text("هذه الخاصية للمدير فقط.")
        return
    await update.message.reply_text(
        "لوحة الإدارة:", reply_markup=admin_keyboard()
    )


# ==================================================
# أزرار البوت
# ==================================================

async def buttons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    data = q.data
    uid = q.from_user.id

    if data == "home":
        await q.message.reply_text(
            "القائمة الرئيسية:", reply_markup=main_keyboard()
        )
        return

    if data == "help":
        await q.message.reply_text(
            "طريقة الطلب:\n"
            "1- اختر الباقة.\n"
            "2- أدخل UID الحساب.\n"
            "3- أدخل كود الخصم إن وجد.\n"
            "4- أرسل صورة إيصال الدفع.\n"
            "5- انتظر مراجعة المدير.\n\n"
            "استخدم /cancel للإلغاء."
        )
        return

    if data == "packages":
        await q.message.reply_text(
            "📦 الباقات والأسعار:",
            reply_markup=packages_keyboard()
        )
        return

    if data == "coupons":
        await show_coupons(q.message)
        return

    if data == "referrals":
        if user_status(uid) != "approved" and not is_admin(uid):
            await q.message.reply_text("حسابك بانتظار الموافقة.")
            return
        await referral_page(update, context, uid)
        return

    if data == "buy":
        if user_status(uid) != "approved" and not is_admin(uid):
            await q.message.reply_text("حسابك بانتظار موافقة المدير.")
            return
        await q.message.reply_text(
            "اختر الباقة:", reply_markup=packages_keyboard()
        )
        return

    if data.startswith("package:"):
        key = data.split(":", 1)[1]
        if key not in PACKAGES:
            await q.message.reply_text("الباقة غير موجودة.")
            return

        context.user_data.clear()
        context.user_data["package_key"] = key
        context.user_data["state"] = WAIT_COUPON

        await q.message.reply_text(
            "أرسل كود الخصم إن كان لديك، أو اكتب /skip للمتابعة بدون خصم."
        )
        return

    if data == "my_orders":
        with db() as con:
            rows = con.execute("""
                SELECT id,package_name,price,status,created_at,
                       updated_at,completed_at
                FROM orders WHERE user_id=?
                ORDER BY id DESC LIMIT 15
            """, (uid,)).fetchall()

        if not rows:
            await q.message.reply_text("لا توجد طلبات مسجلة.")
            return

        lines = ["📋 سجل طلباتك:"]
        for r in rows:
            lines.append(
                f"\nطلب #{r['id']}\n"
                f"الباقة: {r['package_name']}\n"
                f"السعر: {r['price']}\n"
                f"الحالة: {r['status']}\n"
                f"تاريخ الطلب: {r['created_at']}\n"
                f"آخر تحديث: {r['updated_at'] or '-'}\n"
                f"تاريخ الإكمال: {r['completed_at'] or '-'}"
            )
        await q.message.reply_text("\n".join(lines))
        return

    # بقية الأزرار للمدير فقط
    if not is_admin(uid):
        await q.message.reply_text("هذه الخاصية للمدير فقط.")
        return

    if data == "adm_users":
        with db() as con:
            rows = con.execute("""
                SELECT user_id,full_name,joined_at
                FROM users WHERE status='pending'
                ORDER BY joined_at LIMIT 20
            """).fetchall()

        if not rows:
            await q.message.reply_text("لا توجد طلبات انضمام معلقة.")
            return

        for r in rows:
            kb = InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    "✅ موافقة", callback_data=f"userapprove:{r['user_id']}"
                ),
                InlineKeyboardButton(
                    "🚫 حظر", callback_data=f"userban:{r['user_id']}"
                )
            ]])
            await q.message.reply_text(
                f"مستخدم: {r['full_name']}\n"
                f"ID: {r['user_id']}\n"
                f"الوقت: {r['joined_at']}",
                reply_markup=kb
            )

    elif data == "adm_orders":
        with db() as con:
            rows = con.execute("""
                SELECT id,user_id,package_name,price,status,created_at
                FROM orders ORDER BY id DESC LIMIT 20
            """).fetchall()

        if not rows:
            await q.message.reply_text("لا توجد طلبات.")
            return

        for r in rows:
            kb = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "🟡 قبول", callback_data=f"orderapprove:{r['id']}"
                    ),
                    InlineKeyboardButton(
                        "❌ رفض", callback_data=f"orderreject:{r['id']}"
                    )
                ],
                [
                    InlineKeyboardButton(
                        "✅ تم الشحن", callback_data=f"orderdone:{r['id']}"
                    )
                ]
            ])
            await q.message.reply_text(
                f"طلب #{r['id']}\n"
                f"المستخدم: {r['user_id']}\n"
                f"الباقة: {r['package_name']}\n"
                f"السعر: {r['price']}\n"
                f"الحالة: {r['status']}\n"
                f"الوقت: {r['created_at']}",
                reply_markup=kb
            )

    elif data == "adm_coupon":
        context.user_data["admin_mode"] = ADMIN_COUPON
        await q.message.reply_text(
            "أرسل بيانات الكوبون بهذا الشكل:\n\n"
            "CODE|percent|10|7|100\n\n"
            "المعنى:\n"
            "CODE = اسم الكود\n"
            "percent = نسبة مئوية، أو fixed لمبلغ ثابت\n"
            "10 = مقدار الخصم\n"
            "7 = مدة الصلاحية بالأيام\n"
            "100 = الحد الأقصى للاستخدام\n\n"
            "مثال: WEEK10|percent|10|7|100"
        )

    elif data == "adm_add":
        context.user_data["admin_mode"] = ADMIN_ADD
        await q.message.reply_text("أرسل Telegram ID للمدير الجديد.")

    elif data == "adm_remove":
        context.user_data["admin_mode"] = ADMIN_REMOVE
        await q.message.reply_text("أرسل Telegram ID للمدير المراد حذفه.")

    elif data == "adm_ban":
        context.user_data["admin_mode"] = ADMIN_BAN
        await q.message.reply_text("أرسل Telegram ID للمستخدم المراد حظره.")

    elif data == "adm_unban":
        context.user_data["admin_mode"] = ADMIN_UNBAN
        await q.message.reply_text("أرسل Telegram ID للمستخدم المراد فك حظره.")

    elif data == "adm_stats":
        with db() as con:
            users = con.execute(
                "SELECT COUNT(*) n FROM users"
            ).fetchone()["n"]
            orders = con.execute(
                "SELECT COUNT(*) n FROM orders"
            ).fetchone()["n"]
            pending = con.execute(
                "SELECT COUNT(*) n FROM orders WHERE status='pending'"
            ).fetchone()["n"]
            done = con.execute(
                "SELECT COUNT(*) n FROM orders WHERE status='completed'"
            ).fetchone()["n"]
            rewards = con.execute(
                "SELECT COALESCE(SUM(amount),0) n FROM rewards"
            ).fetchone()["n"]

        await q.message.reply_text(
            f"📊 تقارير البوت\n\n"
            f"المستخدمون: {users}\n"
            f"كل الطلبات: {orders}\n"
            f"طلبات معلقة: {pending}\n"
            f"طلبات مكتملة: {done}\n"
            f"مكافآت الدعوات: {rewards:,} رصيد"
        )

    elif data == "adm_logs":
        with db() as con:
            rows = con.execute("""
                SELECT user_id,operation,details,created_at
                FROM operation_log ORDER BY id DESC LIMIT 20
            """).fetchall()

        if not rows:
            await q.message.reply_text("لا توجد عمليات مسجلة.")
            return

        lines = ["📜 آخر العمليات:"]
        for r in rows:
            lines.append(
                f"\nالمستخدم: {r['user_id']}\n"
                f"العملية: {r['operation']}\n"
                f"التفاصيل: {r['details']}\n"
                f"التاريخ: {r['created_at']}"
            )
        await q.message.reply_text("\n".join(lines))

    # إدارة المستخدمين
    elif data.startswith("userapprove:"):
        target = int(data.split(":")[1])
        with db() as con:
            con.execute(
                "UPDATE users SET status='approved' WHERE user_id=?",
                (target,)
            )
        await q.message.reply_text("تمت الموافقة على المستخدم.")
        await notify_user(
            context, target,
            "✅ تمت الموافقة على حسابك. يمكنك استخدام البوت الآن."
        )

    elif data.startswith("userban:"):
        target = int(data.split(":")[1])
        with db() as con:
            con.execute(
                "UPDATE users SET status='banned' WHERE user_id=?",
                (target,)
            )
        await q.message.reply_text("تم حظر المستخدم.")
        await notify_user(context, target, "🚫 تم حظر حسابك.")

    # إدارة الطلبات
    elif data.startswith(("orderapprove:", "orderreject:", "orderdone:")):
        action, number = data.split(":")
        order_id = int(number)

        with db() as con:
            order = con.execute(
                "SELECT * FROM orders WHERE id=?", (order_id,)
            ).fetchone()

            if not order:
                await q.message.reply_text("الطلب غير موجود.")
                return

            if action == "orderapprove":
                if order["status"] != "pending":
                    await q.message.reply_text("تمت معالجة الطلب سابقاً.")
                    return
                new_status = "approved"

            elif action == "orderreject":
                if order["status"] in ("completed", "rejected"):
                    await q.message.reply_text("لا يمكن تغيير حالة هذا الطلب.")
                    return
                new_status = "rejected"

            else:
                if order["status"] not in ("pending", "approved"):
                    await q.message.reply_text("هذا الطلب غير قابل للإكمال.")
                    return
                new_status = "completed"

            con.execute("""
                UPDATE orders SET status=?,updated_at=?,admin_id=?,
                completed_at=?
                WHERE id=?
            """, (
                new_status, now(), uid,
                now() if new_status == "completed" else None,
                order_id
            ))

        log_operation(
            order["user_id"], new_status,
            f"تحديث حالة الطلب #{order_id}", order_id
        )

        if new_status == "completed":
            referrer = qualify_referral(order["user_id"], order_id)
            await notify_user(
                context, order["user_id"],
                f"🎉 تم إكمال الشحن بنجاح للطلب #{order_id}."
            )
            if referrer:
                await notify_user(
                    context, referrer,
                    f"🎁 مبروك! حصلت على {REWARD_AMOUNT:,} رصيد "
                    "لإكمال 10 أصدقاء عمليات الشحن."
                )
        elif new_status == "approved":
            await notify_user(
                context, order["user_id"],
                f"تم قبول طلب #{order_id}. انتظر تنفيذ الشحن."
            )
        else:
            await notify_user(
                context, order["user_id"],
                f"تم رفض طلب #{order_id}. تواصل مع الإدارة."
            )

        await q.edit_message_reply_markup(reply_markup=None)
        await q.message.reply_text(
            f"تم تحديث الطلب #{order_id} إلى {new_status}."
        )


# ==================================================
# استقبال الرسائل النصية
# ==================================================

async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = (update.message.text or "").strip()

    # أوامر المستخدم أثناء الطلب
    if text == "/skip" and context.user_data.get("state") == WAIT_COUPON:
        context.user_data["coupon"] = None
        context.user_data["state"] = WAIT_UID
        await update.message.reply_text("أرسل الآن UID الحساب.")
        return

    # المدير
    if is_admin(user.id):
        mode = context.user_data.get("admin_mode")

        if mode == ADMIN_COUPON:
            try:
                code, kind, value, days, limit = text.split("|")
                code = code.strip().upper()
                kind = kind.strip().lower()
                value = int(value)
                days = int(days)
                limit = int(limit)

                if not re.fullmatch(r"[A-Z0-9_-]{3,30}", code):
                    raise ValueError()
                if kind not in ("percent", "fixed"):
                    raise ValueError()
                if value <= 0 or days <= 0 or limit < 0:
                    raise ValueError()
                if kind == "percent" and value > 100:
                    raise ValueError()

                expires = (
                    datetime.now(TZ) + timedelta(days=days)
                ).strftime("%Y-%m-%d %H:%M:%S")

                with db() as con:
                    con.execute("""
                        INSERT INTO coupons(
                            code,discount_type,discount_value,
                            max_uses,expires_at,created_at
                        ) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(code) DO UPDATE SET
                        discount_type=excluded.discount_type,
                        discount_value=excluded.discount_value,
                        max_uses=excluded.max_uses,
                        used_count=0,
                        expires_at=excluded.expires_at,
                        active=1
                    """, (code, kind, value, limit, expires, now()))

                context.user_data.pop("admin_mode", None)
                await update.message.reply_text(
                    f"✅ تم إنشاء كود الخصم {code}\n"
                    f"ينتهي: {expires}"
                )
                await notify_admins(
                    context,
                    f"🎟 كود خصم جديد: {code}\n"
                    f"الوقت: {now()}"
                )
                return
            except Exception:
                await update.message.reply_text(
                    "صيغة غير صحيحة. مثال:\nWEEK10|percent|10|7|100"
                )
                return

        if mode in (ADMIN_ADD, ADMIN_REMOVE, ADMIN_BAN, ADMIN_UNBAN):
            if not text.isdigit():
                await update.message.reply_text("أرسل ID رقمياً فقط.")
                return

            target = int(text)
            if mode == ADMIN_ADD:
                with db() as con:
                    con.execute(
                        "INSERT OR IGNORE INTO admins(user_id,added_at) VALUES(?,?)",
                        (target, now())
                    )
                await update.message.reply_text("تمت إضافة المدير.")

            elif mode == ADMIN_REMOVE:
                if target == ADMIN_ID:
                    await update.message.reply_text(
                        "لا يمكن حذف المدير الأساسي."
                    )
                    return
                with db() as con:
                    con.execute(
                        "DELETE FROM admins WHERE user_id=?", (target,)
                    )
                await update.message.reply_text("تم حذف المدير.")

            elif mode == ADMIN_BAN:
                with db() as con:
                    con.execute(
                        "UPDATE users SET status='banned' WHERE user_id=?",
                        (target,)
                    )
                await notify_user(context, target, "تم حظر حسابك.")
                await update.message.reply_text("تم حظر المستخدم.")

            elif mode == ADMIN_UNBAN:
                with db() as con:
                    con.execute(
                        "UPDATE users SET status='approved' WHERE user_id=?",
                        (target,)
                    )
                await notify_user(context, target, "تم فك الحظر عن حسابك.")
                await update.message.reply_text("تم فك الحظر.")

            context.user_data.pop("admin_mode", None)
            return

        await update.message.reply_text(
            "استخدم /admin لفتح لوحة الإدارة."
        )
        return

    # التحقق من المستخدم
    status = user_status(user.id)
    if status == "banned":
        await update.message.reply_text("حسابك محظور.")
        return
    if status != "approved":
        await update.message.reply_text("حسابك بانتظار موافقة المدير.")
        return

    state = context.user_data.get("state")

    if state == WAIT_COUPON:
        coupon, error = get_coupon(text)
        if error:
            await update.message.reply_text(
                error + "\nأرسل كوداً صحيحاً أو /skip."
            )
            return

        context.user_data["coupon"] = coupon["code"]
        context.user_data["state"] = WAIT_UID
        await update.message.reply_text(
            f"✅ تم قبول الكود {coupon['code']}.\nأرسل UID الحساب."
        )
        return

    if state == WAIT_UID:
        if len(text) < 2 or len(text) > 80:
            await update.message.reply_text("UID غير صحيح.")
            return

        context.user_data["account_id"] = text
        context.user_data["state"] = WAIT_RECEIPT
        await update.message.reply_text(
            "أرسل صورة إيصال الدفع الآن."
        )
        return

    await update.message.reply_text(
        "اختر من القائمة أو اكتب /start.",
        reply_markup=main_keyboard()
    )


# ==================================================
# استلام الإيصال وإنشاء الطلب
# ==================================================

async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if user_status(user.id) != "approved" and not is_admin(user.id):
        await update.message.reply_text("حسابك غير مفعل.")
        return

    if context.user_data.get("state") != WAIT_RECEIPT:
        await update.message.reply_text(
            "ابدأ الطلب من القائمة واختر الباقة أولاً."
        )
        return

    key = context.user_data.get("package_key")
    if key not in PACKAGES or not context.user_data.get("account_id"):
        context.user_data.clear()
        await update.message.reply_text("انتهت بيانات الطلب. ابدأ من جديد.")
        return

    item = PACKAGES[key]
    coupon_code = context.user_data.get("coupon")
    coupon = None
    final_price = item["price"]

    if coupon_code:
        coupon, error = get_coupon(coupon_code)
        if error:
            await update.message.reply_text(
                "انتهت صلاحية كود الخصم. ابدأ الطلب من جديد."
            )
            context.user_data.clear()
            return
        final_price = discount_price(item["price"], coupon)

    photo = update.message.photo[-1]
    username = user.username or user.full_name

    with db() as con:
        cur = con.execute("""
            INSERT INTO orders(
                user_id,username,account_id,package_key,
                package_name,price,receipt_file_id,status,
                created_at,updated_at,coupon_code,
                original_price,final_price
            ) VALUES(?,?,?,?,?,?,?,'pending',?,?,?,?,?)
        """, (
            user.id, username,
            context.user_data["account_id"],
            key, item["name"],
            f"{final_price:,} دينار",
            photo.file_id, now(), now(),
            coupon_code, item["price"], final_price
        ))
        order_id = cur.lastrowid

        if coupon:
            con.execute("""
                INSERT INTO coupon_uses(
                    coupon_id,user_id,order_id,used_at
                ) VALUES(?,?,?,?)
            """, (coupon["id"], user.id, order_id, now()))
            con.execute("""
                UPDATE coupons SET used_count=used_count+1
                WHERE id=?
            """, (coupon["id"],))

    log_operation(
        user.id, "new_order",
        f"إنشاء طلب بقيمة {final_price}", order_id
    )

    caption = (
        f"🆕 طلب جديد #{order_id}\n"
        f"العميل: {username}\n"
        f"UID: {context.user_data['account_id']}\n"
        f"الباقة: {item['name']}\n"
        f"السعر الأصلي: {item['price']:,} دينار\n"
        f"كود الخصم: {coupon_code or 'لا يوجد'}\n"
        f"السعر النهائي: {final_price:,} دينار\n"
        f"تاريخ ووقت الطلب: {now()}\n"
        "الحالة: بانتظار المراجعة"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "🟡 قبول", callback_data=f"orderapprove:{order_id}"
            ),
            InlineKeyboardButton(
                "❌ رفض", callback_data=f"orderreject:{order_id}"
            )
        ],
        [
            InlineKeyboardButton(
                "✅ تم الشحن", callback_data=f"orderdone:{order_id}"
            )
        ]
    ])

    await notify_admins(context, caption)

    for admin in [
        r["user_id"] for r in
        db().execute("SELECT user_id FROM admins").fetchall()
    ]:
        try:
            await context.bot.send_photo(
                admin, photo.file_id,
                caption=caption, reply_markup=keyboard
            )
        except Exception:
            logger.exception("Could not send receipt")

    await update.message.reply_text(
        f"✅ تم تسجيل طلبك رقم #{order_id}\n"
        f"السعر النهائي: {final_price:,} دينار\n"
        f"التاريخ والوقت: {now()}\n"
        "سيتم إشعارك بعد مراجعة الإدارة.",
        reply_markup=main_keyboard()
    )

    context.user_data.clear()


# ==================================================
# الأخطاء والتشغيل
# ==================================================

async def error_handler(update, context):
    logger.exception("Bot error", exc_info=context.error)


def main():
    if not BOT_TOKEN:
        raise RuntimeError("أضف BOT_TOKEN في متغيرات الاستضافة.")

    if ADMIN_ID == 0:
        raise RuntimeError("أضف ADMIN_ID في متغيرات الاستضافة.")

    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("cancel", cancel))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("help", admin_cmd))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND, receive_text
    ))
    app.add_error_handler(error_handler)

    logger.info("Bot started successfully")
    app.run_polling()


if __name__ == "__main__":
    main()
