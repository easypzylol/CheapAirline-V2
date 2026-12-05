# CheapAirlinesBot v2

Funnel + analytics bot: /start -> join-channel button, source tracking, join check,
channel join/leave stats, CSV export, broadcast.

## 1. Setup (any machine, incl. your Kali box)
```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then edit: NEW token from @BotFather, your user ID from @userinfobot
python bot.py
```
Never commit `.env` (it's in .gitignore).

## 2. Telegram side
- Add the bot as **admin** in your channel/group(s) (needed for the "I joined" check and join/leave stats).
- Promote with deep links: `https://t.me/YourBotUsername?start=channelA`
- Per-channel invite links: `/newlink <chat_id> <name>` (get IDs with `/chats`).

## 3. Admin commands (only IDs in ADMIN_IDS)
`/stats [days]` `/chats` `/newlink <chat_id> <name>` `/export` `/broadcast <text>` (or reply to a message)

## 4. Hosting
**Oracle Cloud Always Free VM (recommended - always on, real disk):**
```bash
sudo cp cheapairlinesbot.service /etc/systemd/system/   # edit paths/user first
sudo systemctl enable --now cheapairlinesbot
journalctl -u cheapairlinesbot -f                        # logs
```
**Render/other PaaS:** start command `python bot.py`; set the env vars in the dashboard.
The built-in health server answers on `$PORT`. The free disk is ephemeral, so back up
with `/export` regularly (or point the code at an external Postgres later).

## Troubleshooting
- `KeyError: BOT_TOKEN` -> .env missing / env var not set.
- `Unauthorized` -> token wrong or revoked; paste the latest one from @BotFather.
- "membership check failed" in logs -> bot isn't admin in the channel, or CHANNEL is wrong.
- Run only ONE copy of the bot per token (`Conflict: terminated by other getUpdates` means two are running -
  stop the old Render service/webhook).
