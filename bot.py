"""Cheap Airlines bot: onboarding, open query routing, channel stats & Render health ping."""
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

from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup, Update
from telegram.constants import ChatMemberStatus as S, ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (
    Application, CallbackQueryHandler, ChatMemberHandler, CommandHandler,
    ContextTypes, MessageHandler, filters,
)

for _p in (".env",):
    if os.path.exists(_p):
        with open(_p, encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if _line and not _line.startswith("#") and "=" in _line:
                    _k, _v = _line.split("=", 1)
                    os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

TOKEN = os.environ["BOT_TOKEN"]
ADMINS = {int(x) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()}
ADMIN_USER = os.environ.get("ADMIN_USERNAME", "easypzylol").lstrip("@")
CHANNEL = os.environ.get("CHANNEL", "@SenseiRedirect")
CHANNEL_URL = os.environ.get("CHANNEL_LINK", "https://t.me/SenseiRedirect")
DB_PATH = os.environ.get("DB_PATH", "data/bot.db")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("cheap_airlines")

os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT, source TEXT,
    first_seen TEXT, last_seen TEXT, blocked INTEGER DEFAULT 0, joined_channel INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events(
    id INTEGER PRIMARY KEY, ts TEXT, chat_id INTEGER, chat_title TEXT,
    user_id INTEGER, username TEXT, event TEXT, source TEXT
);
CREATE TABLE IF NOT EXISTS chats(chat_id INTEGER PRIMARY KEY, title TEXT);
""")
db.commit()

IN_STATUS = {S.MEMBER, S.ADMINISTRATOR, S.OWNER}
utc_now = lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
is_admin = lambda u: bool(u.effective_user and u.effective_user.id in ADMINS)
esc = html.escape


def has_member(member) -> bool:
    return member.status in IN_STATUS or (
        member.status == S.RESTRICTED and getattr(member, "is_member", False)
    )


async def is_in_channel(bot, uid: int) -> bool:
    try:
        return has_member(await bot.get_chat_member(CHANNEL, uid))
    except TelegramError as e:
        log.warning("Channel check error (%s): %s", CHANNEL, e)
        return False


def touch_user(u, source: str | None = None, joined: int | None = None) -> str:
    ts = utc_now()
    with db:
        row = db.execute("SELECT source FROM users WHERE user_id=?", (u.id,)).fetchone()
        if row:
            if joined is not None:
                db.execute(
                    "UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0, joined_channel=? WHERE user_id=?",
                    (u.username, u.first_name, ts, joined, u.id),
                )
            else:
                db.execute(
                    "UPDATE users SET username=?, first_name=?, last_seen=?, blocked=0 WHERE user_id=?",
                    (u.username, u.first_name, ts, u.id),
                )
            return row["source"] or "organic"
        src = source or "organic"
        db.execute(
            "INSERT INTO users(user_id,username,first_name,source,first_seen,last_seen,joined_channel) VALUES(?,?,?,?,?,?,?)",
            (u.id, u.username, u.first_name, src, ts, ts, int(joined or 0)),
        )
        return src


def start_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            Btn("📢 Join Channel", url=CHANNEL_URL),
            Btn("💬 Connect to Admin", url=f"https://t.me/{ADMIN_USER}"),
        ],
        [Btn("✅ I joined", callback_data="check_join")],
    ])


def welcome_copy() -> str:
    return (
        f"✈️ <b>Welcome to Cheap Airlines.</b>\n\n"
        f"🔸 Registered but haven't started using our service yet? Discover a world of possibilities with Us !\n"
        f"{esc(CHANNEL_URL)}\n\n"
        f"🌍 <b>We'll notify you about:</b>\n"
        f"• Flight deals and discounts\n"
        f"• Hotel offers\n"
        f"• Travel packages\n"
        f"• Last-minute deals\n\n"
        f"📩 <b>Query Form (Anything You Need):</b>\n"
        f"Drop your request, route, dates, budget, or screenshot right here—it goes straight to @{esc(ADMIN_USER)}."
    )


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    raw_src = ctx.args[0] if ctx.args else "organic"
    src = re.sub(r"[^A-Za-z0-9_-]", "", raw_src)[:32] or "organic"
    joined = int(await is_in_channel(ctx.bot, update.effective_user.id))
    touch_user(update.effective_user, source=src, joined=joined)
    await update.message.reply_text(welcome_copy(), parse_mode=ParseMode.HTML, reply_markup=start_markup())


async def cb_check_join(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    ok = await is_in_channel(ctx.bot, q.from_user.id)
    with db:
        db.execute("UPDATE users SET joined_channel=? WHERE user_id=?", (int(ok), q.from_user.id))
    await q.answer(
        "✅ Thanks for joining!" if ok else "❌ Not in the channel yet—tap Join Channel first.",
        show_alert=True,
    )


async def on_user_query(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or is_admin(update):
        return
    u = update.effective_user
    src = touch_user(u)
    body = esc((msg.caption if msg.photo else msg.text) or "(no text provided)")
    uname = f"@{esc(u.username)}" if u.username else "none"
    note = (
        f"📩 <b>New Query</b>\n"
        f"• <b>Name:</b> {esc(u.full_name)}\n"
        f"• <b>Username:</b> {uname}\n"
        f"• <b>User ID:</b> <code>{u.id}</code>\n"
        f"• <b>Source:</b> <code>{esc(src)}</code>\n\n"
        f"{body}"
    )
    sent_any = False
    for aid in ADMINS:
        try:
            if msg.photo:
                await ctx.bot.send_photo(aid, msg.photo[-1].file_id, caption=note[:1024], parse_mode=ParseMode.HTML)
            else:
                await ctx.bot.send_message(aid, note, parse_mode=ParseMode.HTML)
            sent_any = True
        except TelegramError as e:
            log.warning("Forward failed to %s: %s", aid, e)
    await msg.reply_text(
        f"✅ Sent to @{ADMIN_USER}—we'll reply shortly."
        if sent_any
        else f"⚠️ Couldn't route your message right now. Reach out to @{ADMIN_USER} directly."
    )


async def on_member_update(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ev = update.chat_member
    was, now_in = has_member(ev.old_chat_member), has_member(ev.new_chat_member)
    if was == now_in:
        return
    kind = "join" if now_in else ("kick" if ev.new_chat_member.status == S.BANNED else "leave")
    src = None
    if kind == "join":
        if ev.invite_link:
            src = ev.invite_link.name or ev.invite_link.invite_link
        elif ev.via_chat_folder_invite_link:
            src = "folder-link"
        else:
            src = "direct/public-search"
    u = ev.new_chat_member.user
    with db:
        db.execute("INSERT OR REPLACE INTO chats VALUES(?,?)", (ev.chat.id, ev.chat.title))
        db.execute(
            "INSERT INTO events(ts,chat_id,chat_title,user_id,username,event,source) VALUES(?,?,?,?,?,?,?)",
            (utc_now(), ev.chat.id, ev.chat.title, u.id, u.username, kind, src),
        )
        db.execute("UPDATE users SET joined_channel=? WHERE user_id=?", (int(now_in), u.id))


async def cmd_users(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    limit = max(1, min(int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else 25, 100))
    rows = db.execute(
        "SELECT user_id, username, first_name, joined_channel, source FROM users ORDER BY last_seen DESC LIMIT ?",
        (limit,),
    ).fetchall()
    if not rows:
        return await update.message.reply_text("No users yet.")
    lines = [f"👥 <b>Recent Users ({len(rows)}):</b>"]
    for r in rows:
        un = f"@{esc(r['username'])}" if r["username"] else "no username"
        badge = "✅" if r["joined_channel"] else "—"
        lines.append(f"• {badge} <code>{r['user_id']}</code> | {un} | {esc(r['first_name'] or '')} (<code>{esc(r['source'] or 'organic')}</code>)")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_chats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    rows = db.execute("SELECT chat_id, title FROM chats").fetchall()
    await update.message.reply_text("\n".join(f"{r['title']} -> {r['chat_id']}" for r in rows) or "No chats tracked yet.")


async def cmd_newlink(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    if len(ctx.args) < 2:
        return await update.message.reply_text("Usage: /newlink <chat_id> <source_name>")
    try:
        link = await ctx.bot.create_chat_invite_link(int(ctx.args[0]), name=" ".join(ctx.args[1:])[:32])
        await update.message.reply_text(link.invite_link)
    except (ValueError, TelegramError) as e:
        await update.message.reply_text(f"Failed: {e}")


async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    days = int(ctx.args[0]) if ctx.args and ctx.args[0].isdigit() else 7
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    scalar = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    out = [
        f"📊 Users: {scalar('SELECT COUNT(*) FROM users')} total | "
        f"{scalar('SELECT COUNT(*) FROM users WHERE first_seen>=?', since)} new ({days}d) | "
        f"{scalar('SELECT COUNT(*) FROM users WHERE joined_channel=1')} in channel | "
        f"{scalar('SELECT COUNT(*) FROM users WHERE blocked=1')} blocked",
        "\nBy source (users / joined):",
    ]
    for r in db.execute(
        "SELECT source, COUNT(*) n, SUM(joined_channel) j FROM users GROUP BY source ORDER BY n DESC LIMIT 15"
    ):
        out.append(f"  • {r['source']}: {r['n']} / {r['j'] or 0}")
    out.append(f"\n📈 Chats ({days}d):")
    for c in db.execute("SELECT chat_id, title FROM chats").fetchall():
        ev_cnt = lambda k: scalar(
            "SELECT COUNT(*) FROM events WHERE chat_id=? AND event=? AND ts>=?", c["chat_id"], k, since
        )
        j, l, k = ev_cnt("join"), ev_cnt("leave"), ev_cnt("kick")
        try:
            total = await ctx.bot.get_chat_member_count(c["chat_id"])
        except TelegramError:
            total = "?"
        out.append(f"{c['title']}: +{j} -{l} (kicked {k}) net {j - l - k:+d} | total {total}")
    await update.message.reply_text("\n".join(out))


async def cmd_export(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "username", "first_name", "source", "first_seen", "last_seen", "blocked", "joined_channel"])
    for r in db.execute("SELECT * FROM users ORDER BY first_seen"):
        writer.writerow(list(r))
    payload = io.BytesIO(buf.getvalue().encode("utf-8"))
    payload.name = "users.csv"
    await update.message.reply_document(payload)


async def cmd_broadcast(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update):
        return
    text = " ".join(ctx.args)
    src_msg = update.message.reply_to_message
    if not text and not src_msg:
        return await update.message.reply_text("Usage: /broadcast <text> (or reply to a message)")
    uids = [r[0] for r in db.execute("SELECT user_id FROM users WHERE blocked=0")]
    await update.message.reply_text(f"Broadcasting to {len(uids)} users...")

    async def worker():
        ok = bad = 0
        for uid in uids:
            try:
                if src_msg:
                    await ctx.bot.copy_message(uid, src_msg.chat_id, src_msg.message_id)
                else:
                    await ctx.bot.send_message(uid, text)
                ok += 1
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Forbidden:
                bad += 1
                with db:
                    db.execute("UPDATE users SET blocked=1 WHERE user_id=?", (uid,))
            except TelegramError:
                bad += 1
            await asyncio.sleep(0.05)
        await ctx.bot.send_message(update.effective_user.id, f"Done: {ok} sent, {bad} failed/blocked.")

    ctx.application.create_task(worker())


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("Unhandled error", exc_info=ctx.error)


def start_health_server():
    port = os.environ.get("PORT")
    if not port:
        return

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args):
            pass

    threading.Thread(target=HTTPServer(("0.0.0.0", int(port)), HealthHandler).serve_forever, daemon=True).start()


def main():
    start_health_server()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CallbackQueryHandler(cb_check_join, pattern="^check_join$"))
    app.add_handler(ChatMemberHandler(on_member_update, ChatMemberHandler.CHAT_MEMBER))
    for name, fn in [
        ("users", cmd_users),
        ("chats", cmd_chats),
        ("newlink", cmd_newlink),
        ("stats", cmd_stats),
        ("export", cmd_export),
        ("broadcast", cmd_broadcast),
    ]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(MessageHandler((filters.TEXT & ~filters.COMMAND) | filters.PHOTO, on_user_query))
    app.add_error_handler(on_error)
    log.info("Bot starting (polling)...")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()
