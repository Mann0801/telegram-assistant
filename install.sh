#!/bin/bash
# Installs the bot into ~/.local/share/telegram-assistant and sets up the user services.
set -e
DEST=~/.local/share/telegram-assistant
mkdir -p "$DEST" ~/.config/telegram-assistant ~/.config/systemd/user
chmod 700 ~/.config/telegram-assistant
cp bot.py brain.py cards.py stt.py "$DEST/"
cp systemd/telegram-assistant.service ~/.config/systemd/user/
[ -f ~/.config/systemd/user/ollama.service ] || cp systemd/ollama.service ~/.config/systemd/user/
[ -f ~/.config/telegram-assistant/config.json ] || cp config.example.json ~/.config/telegram-assistant/config.json

# voice notes (optional): local Whisper in its own venv
if command -v python3.11 >/dev/null && [ ! -d "$DEST/stt-venv" ]; then
    python3.11 -m venv "$DEST/stt-venv"
    "$DEST/stt-venv/bin/pip" install -q faster-whisper
    "$DEST/stt-venv/bin/python" -c "from faster_whisper import WhisperModel; import os; WhisperModel('small', device='cpu', compute_type='int8', download_root=os.path.expanduser('$DEST/whisper-cache'))"
fi
systemctl --user daemon-reload
echo "Installed. Put your bot token in ~/.config/telegram-assistant/token, then:"
echo "  systemctl --user enable --now telegram-assistant"
