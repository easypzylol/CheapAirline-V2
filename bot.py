"""CheapAirlinesBot v2.2 - funnel, analytics, open query routing, and admin inspection (python-telegram-bot v21+)."""
import asyncio
import csv
import html
import io
import logging
import os
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus as S, ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)


# ---------- config (env vars, optional .env file) ----------
def load_dotenv(path=".env"):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_dotenv()
TOKEN = os.environ["BOT_TOKEN"]
ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "easypzylol").lstrip("@")
CHANNEL = os.environ.get("CHANNEL", "@SenseiRedirect")
CHANNEL_LINK = os.environ.get("CHANNEL_LINK", "https://t.me/SenseiRedirect")
DB_PATH = os.environ.get("DB_PATH", "data/bot.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

# ---------- database ----------
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row
conn.executescript("""
CREATE TABLE IF NOT EXISTS users(
    user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT, source TEXT,
    first_seen TEXT, last_seen TEXT, blocked INTEGER DEFAULT 0,
    joined_channel INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, ts TEXT, chat_id INTEGER, chat_title TEXT,
    user_id INTEGER, username TEXT, event TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS chats(chat_id INTEGER PRIMARY KEY, title TEXT);
""")
conn.commit()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id in ADMINS)


# ---------- membership helpers ----------
IN = {S.MEMBER, S.ADMINISTRATOR, S.OWNER}


async def in_channel(bot, user_id: int) -> bool:
    try:
        m = await bot.get_chat_member(CHANNEL, user_id)
        return m.status in IN or (m.status == S.RESTRICTED and getattr(m, "is_member", False))
    except TelegramError as e:
        log.warning("membership check failed (is the bot admin in %s?): %s", CHANNEL, e)
        return False


# ---------- /start & keyboard ----------
def keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📢 Join Channel", url=CHANNEL_LINK),
            InlineKeyboardButton("💬 Connect to Admin", url=f"https://t.me/{ADMIN_USERNAME}"),
        ],
        [InlineKeyboardButton("✅ I joined", callback_data="check")],
    ])


def build_welcome_text() -> str:
    admin_at = f"@{html.escape(ADMIN_USERNAME)}"
    ch_link = html.escape(CHANNEL_LINK)
    return (
        f"✈️ <b>Welcome to Cheap Airlines.</b>\n\n"
        f"🔸 Registered but haven't started using our service yet? Discover a world of possibilities with Us !\n"
        f"{ch_link}\n\n"
        f"🌍 <b>We'll notify you about:</b>\n"
        f"• Flight deals and discounts\n"
        f"• Hotel offers\n"
        f"• Travel packages\n"
        f"• Last-minute deals\n\n"
        f"📩 <b>Query Form (Anything You Need):</b>\n"
        f"Send your request, route, dates, budget, or screenshot right here—it goes straight to {admin_at}."
    )


async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    payload = ctx.args[0] if ctx.args else "organic"
    source = re.sub(r"[^A-Za-z0-9_-]", "", payload)[:32] or "organic"
    joined = await in_channel(ctx.bot, u.id)
    with conn:
        row = conn.execute("SELECT 1 FROM users WHERE user_id=?", (u.id,)).fetchone()
        if row:
            conn.execute(
                "UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0, "
                "joined_channel=? WHERE user_id=?",
                (u.username, u.first_name, now(), int(joined), u.id),
            )
        else:
            conn.execute(
                "INSERT INTO users(user_id,username,first_name,source,first_seen,"
                "last_seen,joined_channel) VALUES(?,?,?,?,?,?,?)",
                (u.id, u.username, u.first_name, source, now(), now(), int(joined)),
            )
    await update.message.reply_text(
        build_welcome_text(), parse_mode=ParseMode.HTML, reply_markup=keyboard()
    )


async def check_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    joined = await in_channel(ctx.bot, q.from_user.id)
    with conn:
        conn.execute(
            "UPDATE users SET joined_channel=? WHERE user_id=?",
            (int(joined), q.from_user.id),
        )
    await q.answer(
        "✅ Thanks for joining!" if joined
        else "❌ I can't see you in the channel yet - tap Join Channel first.",
        show_alert=True,
    )


# ---------- forward user queries to admins ----------
async def handle_query(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or is_admin(update):
        return

    u = update.effective_user
    with conn:
        row = conn.execute("SELECT source FROM users WHERE user_id=?", (u.id,)).fetchone()
        if row:
            conn.execute(
                "UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0 WHERE user_id=?",
                (u.username, u.first_name, now(), u.id),
            )
        else:
            conn.execute(
                "INSERT INTO users(user_id,username,first_name,source,first_seen,last_seen) "
                "VALUES(?,?,?,?,?,?)",
                (u.id, u.username, u.first_name, "organic", now(), now()),
            )

    src = row["source"] if row and row["source"] else "organic"
    uname = f"@{html.escape(u.username)}" if u.username else "none"
    raw_body = msg.caption if msg.photo else msg.text
    safe_body = html.escape(raw_body or "(no text provided)")

    header = (
        f"📩 <b>New Query</b>\n"
        f"• <b>Name:</b> {html.escape(u.full_name)}\n"
        f"• <b>Username:</b> {uname}\n"
        f"• <b>User ID:</b> <code>{u.id}</code>\n"
        f"• <b>Source:</b> <code>{html.escape(str(src))}</code>\n\n"
        f"{safe_body}"
    )

    delivered = False
    for admin_id in ADMINS:
        try:
            if msg.photo:
                photo_id = msg.photo[-1].file_id
                await ctx.bot.send_photo(
                    chat_id=admin_id,
                    photo=photo_id,
                    caption=header[:1024],
                    parse_mode=ParseMode.HTML,
                )
            else:
                await ctx.bot.send_message(
                    chat_id=admin_id,
                    text=header,
                    parse_mode=ParseMode.HTML,
                )
            delivered = True
        except TelegramError as e:
            log.warning("Failed to forward query to admin %s: %s", admin_id, e)

    if delivered:
        await msg.reply_text(
            f"✅ Got it! Your query has been sent to @{ADMIN_USERNAME}—we'll get back to you soon."
        )
    else:
        await msg.reply_text(
            f"⚠️ Couldn't route your message right now. Please message @{ADMIN_USERNAME} directly."
        )


# ---------- join / leave tracking in channels & groups ----------
async def on_chat_member(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ev = update.chat_member
    old, new = ev.old_chat_member, ev.new_chat_member
    was_in = old.status in IN or (old.status == S.RESTRICTED and getattr(old, "is_member", False))
    now_in = new.status in IN or (new.status == S.RESTRICTED and getattr(new, "is_member", False))
    if was_in == now_in:
        return
    kind = "join" if now_in else ("kick" if new.status == S.BANNED else "leave")
    source = None
    if kind == "join":
        source = "direct/public-search"
        if ev.invite_link:
            source = ev.invite_link.name or ev.invite_link.invite_link
        elif ev.via_chat_folder_invite_link:
            source = "folder-link"
    u = new.user
    with conn:
        conn.execute("INSERT OR REPLACE INTO chats VALUES(?,?)", (ev.chat.id, ev.chat.title))
        conn.execute(
            "INSERT INTO events(ts,chat_id,chat_title,user_id,username,event,source) "
            "VALUES(?,?,?,?,?,?,?)",
            (now(), ev.chat.id, ev.chat.title, u.id, u.username, kind, source),
        )
        conn.execute("UPDATE users SET joined_channel=? WHERE user_id=?", (int(now_in), u.id))


# ---------- admin commands ----------
async def users_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/users [limit] - lists recent users with username, user_id, and channel status"""
    if not is_admin(update):
        return
    limit = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else 25
    limit = max(1, min(limit, 100))
    rows = conn.execute(
        "SELECT user_id, username, first_name, joined_channel, source "
        "FROM users ORDER BY last_seen DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        return await update.message.reply_text("No users recorded yet.")
    lines = [f"👥 <b>Recent Users (top {len(rows)}):</b>"]
    for r in rows:
        uname = f"@{html.escape(r['username'])}" if r["username"] else "no username"
        ch = "✅" if r["joined_channel"] else "—"
        lines.append(
            f"• {ch} <code>{r['user_id']}</code> | {uname} | {html.escape(r['first_name'] or '')} "
            f"(<code>{html.escape(r['source'] or 'organic')}</code>)"
        )
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def chats_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    rows = conn.execute("SELECT chat_id,title FROM chats").fetchall()
    await update.message.reply_text(
        "\n".join(f"{r['title']} -> {r['chat_id']}" for r in rows)
        or "No chats seen yet (add the bot as admin)."
    )


async def newlink(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/newlink <chat_id> <name>"""
    if not is_admin(update):
        return
    if len(ctx.args) < 2:
        return await update.message.reply_text("Usage: /newlink <chat_id> <source_name>")
    try:
        link = await ctx.bot.create_chat_invite_link(
            int(ctx.args[0]), name=" ".join(ctx.args[1:])[:32]
        )
        await update.message.reply_text(link.invite_link)
    except (ValueError, TelegramError) as e:
        await update.message.reply_text(f"Failed: {e}")


async def stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/stats [days]"""
    if not is_admin(update):
        return
    days = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else 7
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    q1 = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    out = [
        f"📊 Bot users: {q1('SELECT COUNT(*) FROM users')} total, "
        f"{q1('SELECT COUNT(*) FROM users WHERE first_seen>=?', since)} new in {days}d, "
        f"{q1('SELECT COUNT(*) FROM users WHERE joined_channel=1')} in channel, "
        f"{q1('SELECT COUNT(*) FROM users WHERE blocked=1')} blocked bot",
        "",
        "By source (users / joined channel):",
    ]
    for r in conn.execute(
        "SELECT source, COUNT(*) n, SUM(joined_channel) j FROM users "
        "GROUP BY source ORDER BY n DESC LIMIT 15"
    ):
        out.append(f"  • {r['source']}: {r['n']} / {r['j'] or 0}")
    out.append(f"\n📈 Chats, last {days}d")
    for c in conn.execute("SELECT chat_id,title FROM chats").fetchall():
        e = lambda k: q1(
            "SELECT COUNT(*) FROM events WHERE chat_id=? AND event=? AND ts>=?",
            c["chat_id"], k, since,
        )
        j, l, k = e("join"), e("leave"), e("kick")
        try:
            total = await ctx.bot.get_chat_member_count(c["chat_id"])
        except TelegramError:
            total = "?"
        out.append(f"{c['title']}: +{j} -{l} (removed {k}) net {j-l-k:+d} | total {total}")
        for s in conn.execute(
            "SELECT source, COUNT(*) n FROM events WHERE chat_id=? AND "
            "event='join' AND ts>=? GROUP BY source ORDER BY n DESC LIMIT 5",
            (c["chat_id"], since),
        ):
            out.append(f"    - {s['source']}: {s['n']}")
    await update.message.reply_text("\n".join(out))


async def export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([
        "user_id", "username", "first_name", "source", "first_seen",
        "last_seen", "blocked", "joined_channel",
    ])
    for r in conn.execute("SELECT * FROM users ORDER BY first_seen"):
        w.writerow(list(r))
    data = io.BytesIO(buf.getvalue().encode("utf-8"))
    data.name = "users.csv"
    await update.message.reply_document(data)


async def broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/broadcast <text>   (or reply to a message with /broadcast)"""
    if not is_admin(update):
        return
    text = " ".join(ctx.args)
    src = update.message.reply_to_message
    if not text and not src:
        return await update.message.reply_text("Usage: /broadcast <text>  (or reply to a message)")
    ids = [r[0] for r in conn.execute("SELECT user_id FROM users WHERE blocked=0")]
    await update.message.reply_text(f"Sending to {len(ids)} users...")

    async def run():
        sent = failed = 0
        for uid in ids:
            try:
                if src:
                    await ctx.bot.copy_message(uid, src.chat_id, src.message_id)
                else:
                    await ctx.bot.send_message(uid, text)
                sent += 1
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Forbidden:
                failed += 1
                with conn:
                    conn.execute("UPDATE users SET blocked=1 WHERE user_id=?", (uid,))
            except TelegramError:
                failed += 1
            await asyncio.sleep(0.05)
        await ctx.bot.send_message(
            update.effective_user.id,
            f"Broadcast done: {sent} sent, {failed} failed/blocked.",
        )

    ctx.application.create_task(run())


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=ctx.error)


# ---------- tiny health server (for Render/Koyeb-style hosts that need an open port) ----------
def start_health_server():
    port = os.environ.get("PORT")
    if not port:
        return

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    threading.Thread(
        target=HTTPServer(("0.0.0.0", int(port)), H).serve_forever,
        daemon=True,
    ).start()


def main():
    start_health_server()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(check_cb, pattern="^check$"))
    app.add_handler(ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER))
    for name, fn in [
        ("users", users_cmd),
        ("chats", chats_cmd),
        ("newlink", newlink),
        ("stats", stats),
        ("export", export),
        ("broadcast", broadcast),
    ]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.PHOTO, handle_query))
    app.add_error_handler(on_error)
    log.info("Bot starting (polling)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
