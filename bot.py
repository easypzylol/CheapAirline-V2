"""CheapAirlinesBot v2 - funnel + analytics bot (python-telegram-bot v21+, long polling)."""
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
    ContextTypes,
)

# ---------- config (env vars, optional .env file) ----------
def load_dotenv(path=".env"):
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

load_dotenv()
TOKEN = os.environ["BOT_TOKEN"]
ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
CHANNEL = os.environ.get("CHANNEL", "@senseiRedirect")          # used for membership check
CHANNEL_LINK = os.environ.get("CHANNEL_LINK", "https://t.me/senseiRedirect")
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

# ---------- /start ----------
def keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 Join Channel", url=CHANNEL_LINK)],
        [InlineKeyboardButton("✅ I joined", callback_data="check")],
    ])

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    payload = ctx.args[0] if ctx.args else "organic"
    source = re.sub(r"[^A-Za-z0-9_-]", "", payload)[:32] or "organic"
    joined = await in_channel(ctx.bot, u.id)
    with conn:
        row = conn.execute("SELECT 1 FROM users WHERE user_id=?", (u.id,)).fetchone()
        if row:   # keep the ORIGINAL source; only refresh profile data
            conn.execute("UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0, "
                         "joined_channel=? WHERE user_id=?",
                         (u.username, u.first_name, now(), int(joined), u.id))
        else:
            conn.execute("INSERT INTO users(user_id,username,first_name,source,first_seen,"
                         "last_seen,joined_channel) VALUES(?,?,?,?,?,?,?)",
                         (u.id, u.username, u.first_name, source, now(), now(), int(joined)))
    name = html.escape(u.first_name or "there")
    if joined:
        text = f"👋 Welcome back, <b>{name}</b>! You're already in our channel 🎉"
    else:
        text = (f"🎉 Welcome, <b>{name}</b>!\n\n"
                "✈️ Flight deals and discounts\n🏨 Hotel offers\n"
                "🧳 Travel packages\n⚡ Last-minute deals\n\n"
                "Join our channel so you don't miss anything:")
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard())

async def check_cb(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    joined = await in_channel(ctx.bot, q.from_user.id)
    with conn:
        conn.execute("UPDATE users SET joined_channel=? WHERE user_id=?",
                     (int(joined), q.from_user.id))
    await q.answer("✅ Thanks for joining!" if joined else
                   "❌ I can't see you in the channel yet - tap Join Channel first.",
                   show_alert=True)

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
        conn.execute("INSERT INTO events(ts,chat_id,chat_title,user_id,username,event,source) "
                     "VALUES(?,?,?,?,?,?,?)",
                     (now(), ev.chat.id, ev.chat.title, u.id, u.username, kind, source))
        conn.execute("UPDATE users SET joined_channel=? WHERE user_id=?", (int(now_in), u.id))

# ---------- admin commands ----------
async def chats_cmd(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return
    rows = conn.execute("SELECT chat_id,title FROM chats").fetchall()
    await update.message.reply_text("\n".join(f"{r['title']} -> {r['chat_id']}" for r in rows)
                                    or "No chats seen yet (add the bot as admin).")

async def newlink(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/newlink <chat_id> <name>"""
    if not is_admin(update): return
    if len(ctx.args) < 2:
        return await update.message.reply_text("Usage: /newlink <chat_id> <source_name>")
    try:
        link = await ctx.bot.create_chat_invite_link(int(ctx.args[0]), name=" ".join(ctx.args[1:])[:32])
        await update.message.reply_text(link.invite_link)
    except (ValueError, TelegramError) as e:
        await update.message.reply_text(f"Failed: {e}")

async def stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/stats [days]"""
    if not is_admin(update): return
    days = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else 7
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    q1 = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    out = [f"📊 Bot users: {q1('SELECT COUNT(*) FROM users')} total, "
           f"{q1('SELECT COUNT(*) FROM users WHERE first_seen>=?', since)} new in {days}d, "
           f"{q1('SELECT COUNT(*) FROM users WHERE joined_channel=1')} in channel, "
           f"{q1('SELECT COUNT(*) FROM users WHERE blocked=1')} blocked bot", "",
           "By source (users / joined channel):"]
    for r in conn.execute("SELECT source, COUNT(*) n, SUM(joined_channel) j FROM users "
                          "GROUP BY source ORDER BY n DESC LIMIT 15"):
        out.append(f"  • {r['source']}: {r['n']} / {r['j'] or 0}")
    out.append(f"\n📈 Chats, last {days}d")
    for c in conn.execute("SELECT chat_id,title FROM chats").fetchall():
        e = lambda k: q1("SELECT COUNT(*) FROM events WHERE chat_id=? AND event=? AND ts>=?",
                         c["chat_id"], k, since)
        j, l, k = e("join"), e("leave"), e("kick")
        try:
            total = await ctx.bot.get_chat_member_count(c["chat_id"])
        except TelegramError:
            total = "?"
        out.append(f"{c['title']}: +{j} -{l} (removed {k}) net {j-l-k:+d} | total {total}")
        for s in conn.execute("SELECT source, COUNT(*) n FROM events WHERE chat_id=? AND "
                              "event='join' AND ts>=? GROUP BY source ORDER BY n DESC LIMIT 5",
                              (c["chat_id"], since)):
            out.append(f"    - {s['source']}: {s['n']}")
    await update.message.reply_text("\n".join(out))

async def export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update): return
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["user_id", "username", "first_name", "source", "first_seen",
                "last_seen", "blocked", "joined_channel"])
    for r in conn.execute("SELECT * FROM users ORDER BY first_seen"):
        w.writerow(list(r))
    data = io.BytesIO(buf.getvalue().encode("utf-8"))
    data.name = "users.csv"
    await update.message.reply_document(data)

async def broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/broadcast <text>   (or reply to a message with /broadcast)"""
    if not is_admin(update): return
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
            await asyncio.sleep(0.05)      # stay under Telegram's ~30 msg/sec limit
        await ctx.bot.send_message(update.effective_user.id,
                                   f"Broadcast done: {sent} sent, {failed} failed/blocked.")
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
            self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
        def log_message(self, *a): pass
    threading.Thread(target=HTTPServer(("0.0.0.0", int(port)), H).serve_forever,
                     daemon=True).start()

def main():
    start_health_server()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(check_cb, pattern="^check$"))
    app.add_handler(ChatMemberHandler(on_chat_member, ChatMemberHandler.CHAT_MEMBER))
    for name, fn in [("chats", chats_cmd), ("newlink", newlink), ("stats", stats),
                     ("export", export), ("broadcast", broadcast)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_error_handler(on_error)
    log.info("Bot starting (polling)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()
