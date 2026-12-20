"""stt.py <audio file> -> prints JSON {"text", "lang"}. Hindi/Hinglish is translated to English."""
import json, os, sys
os.environ.setdefault('HF_HUB_DISABLE_TELEMETRY', '1')
from faster_whisper import WhisperModel
MODEL_DIR = os.path.expanduser('~/.local/share/telegram-assistant/whisper-small')
m = WhisperModel(MODEL_DIR if os.path.isdir(MODEL_DIR) else 'small', device='cpu', compute_type='int8',
                 cpu_threads=8, download_root=os.path.expanduser('~/.local/share/telegram-assistant/whisper-cache'))
path = sys.argv[1]
segs, info = m.transcribe(path, beam_size=1, vad_filter=True,
                          initial_prompt='Remind me, add, spent, rupees, tomorrow, DBMS, Swiggy, auto.')
lang = info.language
if lang != 'en' and info.language_probability > 0.5:
    segs, _ = m.transcribe(path, task='translate', beam_size=1, vad_filter=True)
text = ' '.join(s.text.strip() for s in segs).strip()
print(json.dumps({'text': text, 'lang': lang}))
