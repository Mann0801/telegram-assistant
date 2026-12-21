# Telegram Personal Assistant

A private Telegram bot that runs on my Fedora laptop and works as a pocket assistant: calendar, tasks, reminders, UPI spending, files from the laptop, voice notes and a local AI, with replies drawn as picture cards.

Everything runs locally. The only outside services are Telegram (the chat), Google (calendar, tasks, mail, through the laptop's existing sign-in) and Open-Meteo (weather). The AI and speech-to-text models run on the laptop itself.

<p align="center">
  <img src="docs/today.png" width="270">
  <img src="docs/expenses.png" width="270">
  <img src="docs/laptop.png" width="270">
</p>
<p align="center">
  <img src="docs/payments.png" width="270">
  <img src="docs/weather.png" width="270">
</p>

## Features

| | What it does |
|---|---|
| 📅 **Calendar** | `today`, `tomorrow`, `week`, `next`, `friday`, `day 25 dec`. Add with `add gym friday 6-8pm`, edit with `move gym to 7pm`, `rename gym to leg day`, `cancel gym`. Works on your real Google Calendar. |
| ✅ **Tasks** | Google Tasks: `task submit report friday`, `done report`, `tasks`. |
| ⏰ **Reminders** | `remind me in 20 min to call mom`, `remind tomorrow 9am pay fees`. Also a heads-up 10 minutes before every event. |
| 💸 **Expenses** | Reads Axis Bank UPI/card alert emails automatically (and imports the last 3 months once), guesses the category from the shop name and lets you fix it with one tap; it learns and applies the fix to that shop's other payments. The `expenses` card shows a per-day chart, comparison with last month at the same date, daily average, month-end projection, biggest payment, money received, category split and top places, with buttons to drill in. Also `expenses week`, `expenses last month`, `expenses november`, `expenses food`, `expenses recent`, and `spent 100 chai` for cash. |
| 💰 **Payments** | `received today`, `received sam`, `paid yesterday`, `paid swiggy this month`, `payments this week`. |
| 💻 **Laptop** | Battery, temperature, CPU, RAM, disk, Wi-Fi, the apps using the most, and connected devices. |
| 📎 **Files** | `send me dbms report pdf` finds a file on the laptop and sends it. Send the bot a photo or file to save it on the laptop. |
| 📝 **Notes & lists** | `note …`, `list groceries milk, eggs`, `got milk`. |
| 📰 **Daily digest** | Forwards a digest email you send yourself every morning (e.g. a Hacker News digest) to Telegram as tidy, tap-to-expand stories. `digest` shows the latest one again. |
| 🌤 **Weather** | Current weather plus today and tomorrow, and an umbrella warning in the morning summary. |
| 🎙 **Voice notes** | Hold the mic and say anything. Transcribed on the laptop with Whisper, then handled like text. |
| 🧠 **Ask anything** | Questions that need looking things up go to a small local agent (qwen3 4B) with read-only tools for the calendar, payments, notes/tasks/reminders, laptop files (it can read PDFs, docx, pptx, text) and Gmail. It picks the tools, combines the results and answers: "when did I last go to the turf?", "how much did I spend at swiggy since october?", "did I get any email about exams?", "summarise my SE commands.txt". `ask …` forces it. |
| 🤖 **Plain English** | Anything that isn't an exact command goes to a small local model (qwen2.5 3B via Ollama), which turns it into a command. "did someone pay me today", "move the movie to 8", "what is 15% of 2400". |
| ☀️ **Daily** | Morning summary at 7:30 and a preview of tomorrow at 21:00. |
| ↩️ **Undo** | `undo` reverses the last add, edit, cancel, task, expense, note or reminder. |

It only talks to its owner: the first private chat that messages it. Anyone else gets "This is a private bot."

## How it works

```
Telegram app ⇄ Telegram servers ⇄ bot.py (on the laptop)
                                     ├─ Google Calendar / Tasks  (Evolution Data Server, GNOME Online Accounts)
                                     ├─ Gmail                    (IMAP + the same Google sign-in, for bank alerts)
                                     ├─ Ollama  qwen2.5:3b       (local AI: plain English → commands)
                                     ├─ brain.py qwen3:4b-instruct (local agent with read-only lookup tools)
                                     ├─ faster-whisper small     (local speech-to-text)
                                     └─ cards.py                 (Pillow: draws the picture cards)
```

1. `bot.py` long-polls Telegram. Messages sent while the laptop was off are kept by Telegram for 24 hours and answered when it comes back; "tomorrow" or "in 20 min" are read relative to when you sent them.
2. A message is matched against exact commands first (instant). If nothing matches, the local model maps it to one of those commands. For maths, the model only writes the expression and the bot computes it. Questions that need looking things up go to `brain.py`, which runs a tool-calling loop (up to 6 steps) over the calendar, payments, notes, files and Gmail and writes a short answer. The tools can only read; nothing is changed.
3. Calendar and tasks go through Evolution Data Server, so the bot uses the Google account already signed in under GNOME Settings → Online Accounts. No separate Google Cloud project is needed.
4. Bank alerts and the daily digest are read from Gmail every 5 minutes (only mail from the bank's alert address, and the digest you send yourself).
5. Reminders, notes, lists and cash expenses are stored in `~/.config/telegram-assistant/data.json`.

## Requirements

- Linux with GNOME, signed into a Google account in Settings → Online Accounts (Calendar, Tasks and Mail enabled)
- `python3` with PyGObject (`python3-gobject`), `evolution-data-server`, `python3-pillow`
- [Ollama](https://ollama.com) with `qwen2.5:3b` and `qwen3:4b-instruct` (optional, for plain English and questions)
- `poppler-utils` (`pdftotext`) for reading PDFs
- Python 3.11 for the voice venv (optional, for voice notes), and `ffmpeg`
- Fonts: Adwaita Sans, a Nerd Font for the card icons (JetBrainsMono Nerd Font by default, or set `CARD_ICON_FONT`), Noto Emoji

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy the token.
2. Install:
   ```bash
   git clone https://github.com/Mann0801/telegram-assistant.git
   cd telegram-assistant
   ./install.sh
   ```
3. Save the token and your settings:
   ```bash
   printf '%s' 'YOUR_BOT_TOKEN' > ~/.config/telegram-assistant/token && chmod 600 ~/.config/telegram-assistant/token
   cp config.example.json ~/.config/telegram-assistant/config.json   # then edit city / coordinates
   ```
4. Optional, plain English: `sudo dnf install ollama ollama-vulkan`, then `ollama pull qwen2.5:3b`, `ollama pull qwen3:4b-instruct` and `systemctl --user enable --now ollama`.
5. Start it: `systemctl --user enable --now telegram-assistant`
6. Open your bot in Telegram and send `hi`. That chat becomes the owner.

### config.json

| Key | Meaning |
|---|---|
| `city`, `lat`, `lon` | Weather location |
| `earbuds_mac` | Bluetooth address of earbuds to show on the laptop card (optional) |
| `earbuds_battery_json` | A JSON file with `left`/`right`/`case` battery levels written by another script (optional) |
| `digest_subject` | Subject of the daily email (sent from your own address) to forward to Telegram; default `HN Digest` |
| `goa_account` | GNOME Online Accounts object path; leave empty to auto-detect the Google account |

## Keeping it running

The bot runs as a user service, so it works while you're logged in, including with the screen locked. On a laptop you can keep it awake with the lid closed while charging:

```bash
sudo mkdir -p /etc/systemd/logind.conf.d
printf '[Login]\nHandleLidSwitchExternalPower=ignore\n' | sudo tee /etc/systemd/logind.conf.d/lid.conf
```

and turn on Settings → Power → "Preserve battery health" so it holds at 80%.

## Resource use

- Bot: ~30 MB RAM, ~0% CPU when idle
- Ollama: ~110 MB idle; each model takes ~2.3–3 GB while loaded and unloads after 10 idle minutes. Questions take ~5–25 s.
- Voice: ~1 GB for a few seconds per voice note
- Disk: ~4.4 GB for the two AI models, ~0.9 GB for the voice model and its venv

## Limitations

- Bank parsing is written for Axis Bank alert emails. Other banks need a new `parse_*` function.
- Repeating calendar events can't be edited from the bot.
- Telegram bots can send files up to 50 MB and download up to 20 MB.
- Files with names that look like keys, passwords or tokens, and hidden files, are never sent.

## License

MIT
