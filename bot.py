#!/usr/bin/python3 -I
"""Telegram assistant: Google Calendar + Google Tasks through GNOME's accounts (EDS).
Only answers its owner (the first chat that messages it). Token: ~/.config/telegram-assistant/token"""
import datetime as dt, html, json, os, re, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, socket, uuid
import gi
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cards
gi.require_version('EDataServer', '1.2'); gi.require_version('ECal', '2.0'); gi.require_version('ICalGLib', '3.0')
from gi.repository import ECal, EDataServer, GLib, ICalGLib

CONF = os.path.expanduser('~/.config/telegram-assistant')
TOKEN = open(os.path.join(CONF, 'token')).read().strip()
OWNER_F, STATE_F = os.path.join(CONF, 'owner'), os.path.join(CONF, 'state.json')
API = f'https://api.telegram.org/bot{TOKEN}/'
MORNING = (7, 30)          # daily summary time
EVENING = (21, 0)          # tomorrow preview
# personal settings live in ~/.config/telegram-assistant/config.json (see config.example.json)
try:
    CFG = json.load(open(os.path.join(CONF, 'config.json')))
except (OSError, ValueError):
    CFG = {}
CITY = CFG.get('city', 'Bengaluru')
LAT, LON = CFG.get('lat', 12.97), CFG.get('lon', 77.59)     # for weather
EARBUDS_MAC = CFG.get('earbuds_mac', '')                     # optional: Bluetooth earbuds to show on the laptop card
EARBUDS_JSON = os.path.expanduser(CFG.get('earbuds_battery_json', ''))  # optional: {"left","right","case"} written by another script
GOA_ACCOUNT = CFG.get('goa_account', '')
DIGEST_SUBJECT = CFG.get('digest_subject', 'HN Digest')     # a daily email you send yourself, forwarded to Telegram                     # optional: GNOME Online Accounts path; auto-detected if empty
DOWNLOADS = os.path.expanduser('~/Downloads/Telegram')
OLLAMA, MODEL = 'http://127.0.0.1:11434', 'qwen2.5:3b'
REMIND_MIN = 10            # minutes before an event
esc = html.escape
SENT_AT = None   # set while handling a message: its send time, so "tomorrow" / "in 20 min" mean what you meant

def now_ref():
    return SENT_AT or dt.datetime.now().astimezone()

def log(*a):
    print(time.strftime('%F %T'), *a, flush=True)

# Retry brief network drops (connection reset, timeouts) a couple of times before giving up.
_urlopen = urllib.request.urlopen
def _is_blip(e):
    if isinstance(e, urllib.error.HTTPError): return False
    r = getattr(e, 'reason', e)
    return isinstance(r, (ConnectionError, TimeoutError, socket.timeout)) or isinstance(e, (ConnectionError, TimeoutError, socket.timeout))
def _urlopen_retry(*a, **k):
    for n in range(3):
        try:
            return _urlopen(*a, **k)
        except Exception as e:
            if n == 2 or not _is_blip(e): raise
            time.sleep(1.5 * (n + 1))
urllib.request.urlopen = _urlopen_retry

EMOJI = re.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]')

def plain(t):
    """A clean message: no emoji, but bold/italic/code/quote formatting kept; markdown from the AI becomes HTML."""
    t = EMOJI.sub('', str(t or ''))
    t = re.sub(r'</?(u|s|pre)(\s[^>]*)?>', '', t)
    t = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', t)
    t = re.sub(r'(?m)^\s*[*-] +', '• ', t)
    t = re.sub(r'\*\*|__', '', t)
    t = re.sub(r'[ \t]+', ' ', t)
    t = re.sub(r' +([.,!?;:])', r'\1', t)
    return '\n'.join(l.strip() for l in t.split('\n')).strip()

def api(method, **params):
    for k in ('text', 'caption'):
        if isinstance(params.get(k), str): params[k] = plain(params[k])
    data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                                   for k, v in params.items()}).encode()
    with urllib.request.urlopen(API + method, data, timeout=70) as r:
        return json.load(r)

class Pic:
    """A reply drawn as a picture card. caption = short text for notifications/search."""
    def __init__(self, spec, caption=''):
        self.spec, self.caption, self.markup = spec, caption, None

def send_photo(png, caption='', markup=None):
    boundary = '----tgbot' + os.urandom(8).hex(); parts = []
    fields = [('chat_id', str(owner())), ('caption', plain(caption)), ('parse_mode', 'HTML')]
    if markup: fields.append(('reply_markup', json.dumps(markup)))
    for k, v in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="card.png"\r\n'
                 f'Content-Type: image/png\r\n\r\n'.encode() + png + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    req = urllib.request.Request(API + 'sendPhoto', b''.join(parts), {'Content-Type': f'multipart/form-data; boundary={boundary}'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def send(text):
    if isinstance(text, Pic):
        try:
            return send_photo(cards.render(text.spec), text.caption, text.markup or KEYBOARD)
        except Exception as e:
            log('card render/send failed', e); text = text.caption or 'Something went wrong drawing that card.'
    try:
        api('sendMessage', chat_id=owner(), text=text, parse_mode='HTML', disable_web_page_preview='true',
            reply_markup=getattr(text, 'markup', None) or KEYBOARD)
    except Exception as e:
        log('send failed', e)

def owner():
    try:
        return int(open(OWNER_F).read())
    except Exception:
        return None

state = {}
try:
    state = json.load(open(STATE_F))
except Exception:
    pass
_save_lock = threading.Lock()
def save():
    with _save_lock:      # the Jarvis thread saves too
        with open(STATE_F + '.tmp', 'w') as f: json.dump(state, f)
        os.replace(STATE_F + '.tmp', STATE_F)

DATA_F = os.path.join(CONF, 'data.json')
data = {'notes': [], 'lists': {}, 'attendance': {}, 'expenses': [], 'reminders': []}
try:
    data.update(json.load(open(DATA_F)))
except Exception:
    pass
lock = threading.Lock()
def save_data():
    with lock:
        json.dump(data, open(DATA_F + '.tmp', 'w'), indent=1); os.replace(DATA_F + '.tmp', DATA_F)

def push_undo(item):
    state['undo'] = (state.get('undo', []) + [item])[-20:]; save()

# ---------------- calendar (EDS) ----------------
def to_local(t):
    if t.is_date():
        return dt.datetime(t.get_year(), t.get_month(), t.get_day()).astimezone(), True
    if t.is_utc() or t.get_timezone() is not None:
        t2 = t.clone(); t2.convert_to_zone_inplace(ICalGLib.Timezone.get_utc_timezone())
        return dt.datetime(t2.get_year(), t2.get_month(), t2.get_day(), t2.get_hour(), t2.get_minute(),
                           tzinfo=dt.timezone.utc).astimezone(), False
    return dt.datetime(t.get_year(), t.get_month(), t.get_day(), t.get_hour(), t.get_minute()).astimezone(), False

def events(start, end):
    reg = EDataServer.SourceRegistry.new_sync(None); out = []
    for src in reg.list_enabled(EDataServer.SOURCE_EXTENSION_CALENDAR):
        try:
            c = ECal.Client.connect_sync(src, ECal.ClientSourceType.EVENTS, 2, None)
        except GLib.Error:
            continue
        found = []
        try:
            c.generate_instances_sync(int(start.timestamp()), int(end.timestamp()), None,
                                      lambda comp, s, e, *_: found.append((comp, s, e)) or True)
        except Exception:
            continue
        for comp, s, e in found:
            ic = comp.get_icalcomponent() if hasattr(comp, 'get_icalcomponent') else comp
            s, allday = to_local(s); e, _ = to_local(e)
            out.append((s, e, allday, (ic.get_summary() or 'Untitled').strip(), (ic.get_location() or '').strip()))
    seen, uniq = set(), []
    for ev in sorted(out, key=lambda x: (not x[2], x[0])):
        if (ev[0], ev[3]) not in seen:
            seen.add((ev[0], ev[3])); uniq.append(ev)
    return uniq

def main_calendar():
    reg = EDataServer.SourceRegistry.new_sync(None)
    for src in reg.list_enabled(EDataServer.SOURCE_EXTENSION_CALENDAR):
        if '@' in (src.get_display_name() or ''):
            c = ECal.Client.connect_sync(src, ECal.ClientSourceType.EVENTS, 5, None)
            if not c.is_readonly():
                return c
    raise RuntimeError('no writable Google calendar found')

def ical_time(d, allday):
    if allday:
        t = ICalGLib.Time.new_null_time(); t.set_date(d.year, d.month, d.day); t.set_is_date(True); return t
    return ICalGLib.Time.new_from_timet_with_zone(int(d.timestamp()), False, ICalGLib.Timezone.get_utc_timezone())

def add_event(title, start, end, allday):
    ic = ICalGLib.Component.new_vevent()
    ic.set_summary(title)
    ic.set_dtstart(ical_time(start, allday)); ic.set_dtend(ical_time(end, allday))
    res = main_calendar().create_object_sync(ic, ECal.OperationFlags.NONE, None)
    return res[1] if isinstance(res, tuple) else res

def delete_event(uid):
    main_calendar().remove_object_sync(uid, None, ECal.ObjModType.ALL, ECal.OperationFlags.NONE, None)

def task_client():
    reg = EDataServer.SourceRegistry.new_sync(None)
    for src in reg.list_enabled(EDataServer.SOURCE_EXTENSION_TASK_LIST):
        if src.get_extension(EDataServer.SOURCE_EXTENSION_TASK_LIST).get_backend_name() == 'gtasks':
            c = ECal.Client.connect_sync(src, ECal.ClientSourceType.TASKS, 5, None)
            if not c.is_readonly():
                return c
    raise RuntimeError('no Google Tasks list found')

def add_task(title, due):
    ic = ICalGLib.Component.new_vtodo(); ic.set_summary(title)
    ic.set_status(ICalGLib.PropertyStatus.NEEDSACTION)
    if due:
        ic.set_due(ical_time(due, True))
    c = task_client(); res = c.create_object_sync(ic, ECal.OperationFlags.NONE, None)
    return res[1] if isinstance(res, tuple) else res

def open_task_comps():
    c = task_client(); _, comps = c.get_object_list_as_comps_sync('#t', None)
    return c, [x.get_icalcomponent() for x in comps
               if x.get_icalcomponent().get_status() != ICalGLib.PropertyStatus.COMPLETED]

def set_task_status(ic, c, done):
    ic.set_status(ICalGLib.PropertyStatus.COMPLETED if done else ICalGLib.PropertyStatus.NEEDSACTION)
    c.modify_object_sync(ic, ECal.ObjModType.THIS, ECal.OperationFlags.NONE, None)

def tasks():
    reg = EDataServer.SourceRegistry.new_sync(None); out = []
    for src in reg.list_enabled(EDataServer.SOURCE_EXTENSION_TASK_LIST):
        if src.get_extension(EDataServer.SOURCE_EXTENSION_TASK_LIST).get_backend_name() != 'gtasks':
            continue
        try:
            c = ECal.Client.connect_sync(src, ECal.ClientSourceType.TASKS, 5, None)
            _, comps = c.get_object_list_as_comps_sync('#t', None)
        except Exception:
            continue
        for comp in comps:
            ic = comp.get_icalcomponent()
            if ic.get_status() == ICalGLib.PropertyStatus.COMPLETED or not (ic.get_summary() or '').strip():
                continue
            due = ic.get_due()
            d = None if due is None or due.is_null_time() else dt.date(due.get_year(), due.get_month(), due.get_day())
            out.append((d, ic.get_summary().strip()))
    return sorted(out, key=lambda t: (t[0] is None, t[0] or dt.date.max))

# ---------------- natural-ish date parsing ----------------
DAYS = ['monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday']
MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']

def parse_when(text, want_parts=False):
    """'DBMS lab friday 5pm for 2h' -> (title, start, end, allday) or None."""
    s = ' ' + text.strip() + ' '; now = now_ref(); day = None; hm = None; dur = None
    def cut(m):
        nonlocal s; s = s[:m.start()] + ' ' + s[m.end():]
    m = re.search(r'\bfor (\d+(?:\.\d+)?) ?(h|hr|hrs|hours?|m|min|mins|minutes?)\b', s, re.I)
    if m:
        n = float(m.group(1)); dur = dt.timedelta(hours=n) if m.group(2)[0].lower() == 'h' else dt.timedelta(minutes=n); cut(m)
    s, hm, end_hm = take_range(s)
    m = None if hm or end_hm else re.search(r'\b(?:at )?(\d{1,2})(?::|\.)(\d{2}) ?(am|pm)?\b|\b(?:at )?(\d{1,2}) ?(am|pm)\b|\bat (\d{1,2})\b', s, re.I)
    if m:
        if m.group(1):
            h, mi, ap = int(m.group(1)), int(m.group(2)), m.group(3)
        elif m.group(4):
            h, mi, ap = int(m.group(4)), 0, m.group(5)
        else:
            h, mi, ap = int(m.group(6)), 0, None
            if h < 8: h += 12                       # "at 5" means 5 pm
        if ap and ap.lower() == 'pm' and h < 12: h += 12
        if ap and ap.lower() == 'am' and h == 12: h = 0
        if h < 24 and mi < 60:
            hm = (h, mi); cut(m)
    if re.search(r'\btonight\b', s, re.I):
        day = now.date(); hm = hm or (20, 0); cut(re.search(r'\btonight\b', s, re.I))
    for word, off in (('day after tomorrow', 2), ('tomorrow', 1), ('tmrw', 1), ('tmr', 1), ('today', 0)):
        m = re.search(r'\b' + word + r'\b', s, re.I)
        if m and day is None:
            day = now.date() + dt.timedelta(days=off); cut(m)
    m = re.search(r'\b(?:on |next |this )?(' + '|'.join(d[:3] + r'[a-z]*' for d in DAYS) + r')\b', s, re.I)
    if m and day is None:
        wd = [d[:3] for d in DAYS].index(m.group(1)[:3].lower())
        ahead = (wd - now.weekday()) % 7 or 7
        if 'next' in m.group(0).lower() and ahead < 7: ahead += 7 if (wd - now.weekday()) % 7 == 0 else 0
        day = now.date() + dt.timedelta(days=ahead); cut(m)
    m = re.search(r'\b(?:on )?(\d{1,2})(?:st|nd|rd|th)? (' + '|'.join(MONTHS) + r')[a-z]*\b|\b(?:on )?(' + '|'.join(MONTHS)
                  + r')[a-z]* (\d{1,2})(?:st|nd|rd|th)?\b|\b(?:on )?(\d{1,2})/(\d{1,2})\b', s, re.I)
    if m and day is None:
        if m.group(1): d_, mo = int(m.group(1)), MONTHS.index(m.group(2).lower()[:3]) + 1
        elif m.group(3): d_, mo = int(m.group(4)), MONTHS.index(m.group(3).lower()[:3]) + 1
        else: d_, mo = int(m.group(5)), int(m.group(6))
        try:
            day = dt.date(now.year, mo, d_)
            if day < now.date(): day = dt.date(now.year + 1, mo, d_)
            cut(m)
        except ValueError:
            day = None
    if want_parts:
        return {'title': re.sub(r'\s+', ' ', s).strip(' ,-'), 'day': day, 'start': hm, 'end': end_hm, 'dur': dur}
    if hm is None and end_hm:
        return None
    if day is None and hm is None:
        return None
    if end_hm and not dur:
        dur = dt.timedelta(hours=end_hm[0] - hm[0], minutes=end_hm[1] - hm[1])
    if day is None:
        day = now.date()
        if dt.time(*hm) <= now.time(): day += dt.timedelta(days=1)
    title = re.sub(r'\s+', ' ', re.sub(r'\b(on|at)\s*$', '', s.strip(), flags=re.I)).strip(' ,-') or 'Event'
    if hm is None:
        start = dt.datetime.combine(day, dt.time()).astimezone()
        return title, start, start + dt.timedelta(days=1), True
    start = dt.datetime.combine(day, dt.time(*hm)).astimezone()
    return title, start, start + (dur or dt.timedelta(hours=1)), False

# ---------------- replies ----------------
def card(icon, title, sub='', body=(), foot=''):
    """One message 'card': bold title line, the content in a quote box, a small footer."""
    out = f'<b>{esc(title)}</b>' + (f'  <i>{sub}</i>' if sub else '')
    if body:
        out += '\n<blockquote>' + '\n'.join(body) + '</blockquote>'
    if foot:
        out += f'\n<i>{foot}</i>'
    return out

def event_lines(day, now=None):
    now = now or dt.datetime.now().astimezone(); lines = []; marked = False
    for s, e, allday, title, loc in day:
        if allday:
            lines.append(f'<code> all day </code> {esc(title)}'); continue
        if e <= now:
            lines.append(f'<code>  {s:%H:%M} </code> <s>{esc(title)}</s>')
        elif not marked:
            lines.append(f'<code>▸ {s:%H:%M} </code> <b>{esc(title)}</b>'); marked = True
        else:
            lines.append(f'<code>  {s:%H:%M} </code> {esc(title)}')
        if loc and e > now:
            lines.append(f'<code>         </code> <i>📍 {esc(loc.split(",")[0])}</i>')
    return lines

def fmt_day(d0, evs, label, icon='📅'):
    day = [e for e in evs if e[0] < d0 + dt.timedelta(days=1) and e[1] > d0]
    lines = event_lines(day) or ['<i>Nothing planned ✨</i>']
    return card(icon, label, d0.strftime('%a %d %b'), lines)

def ev_blocks(day, now=None):
    now = now or dt.datetime.now().astimezone(); out = []; marked = False
    for s, e, allday, title, loc in day:
        if allday:
            out.append({'t': 'event', 'state': 'allday', 'title': title}); continue
        st = 'past' if e <= now else 'normal'
        if st == 'normal' and not marked:
            st = 'next'; marked = True
        right = ''
        if st == 'next' and s > now and s.date() == now.date():
            mins = int((s - now).total_seconds() // 60)
            right = f'in {mins} min' if mins < 90 else f'in {mins // 60}h {mins % 60}m'
        elif st == 'next' and s <= now:
            right = 'now'
        out.append({'t': 'event', 'state': st, 'time': f'{s:%H:%M}', 'end': f'{e:%H:%M}', 'title': title,
                    'meta': loc.split(',')[0] if loc else '', 'right': right})
    return out

def day_pic(d0, evs, label, icon='today', extra=(), foot=''):
    day = [e for e in evs if e[0] < d0 + dt.timedelta(days=1) and e[1] > d0]
    blocks = ev_blocks(day) or [{'t': 'text', 'text': 'Nothing planned ✨', 'dim': True}]
    n = len(day)
    cap = f'{label} · {d0:%a %d %b} · ' + (f'{n} event' + ('s' if n != 1 else '') if day else 'free')
    return Pic({'icon': icon, 'title': label, 'sub': d0.strftime('%d %B' if label == d0.strftime('%A') else '%A, %d %B'), 'blocks': blocks + list(extra), 'foot': foot}, esc(cap))

def task_blocks(ts, today, limit=12):
    out = []
    for d, t in ts[:limit]:
        if d is None: out.append({'t': 'task', 'title': t})
        elif d < today: out.append({'t': 'task', 'title': t, 'badge': 'overdue', 'level': 'red'})
        elif d == today: out.append({'t': 'task', 'title': t, 'badge': 'today', 'level': 'yellow'})
        else: out.append({'t': 'task', 'title': t, 'badge': d.strftime('%a %d')})
    return out

WICON = {0: 'sunny', 1: 'partly', 2: 'partly', 3: 'cloudy', 45: 'fog', 48: 'fog', 51: 'rainy', 53: 'rainy', 55: 'rainy',
         61: 'rainy', 63: 'pouring', 65: 'pouring', 80: 'rainy', 81: 'pouring', 82: 'pouring', 95: 'storm', 96: 'storm', 99: 'storm'}
def weather_pic():
    w = weather(); d = w['daily']; cur = w['current']
    label = WMO.get(cur['weather_code'], '🌡 –').split(' ', 1)[1]
    blocks = [{'t': 'hero', 'big': f"{cur['temperature_2m']:.0f}°", 'small': label, 'icon': WICON.get(cur['weather_code'], 'partly')}]
    for i, name in enumerate(('Today', 'Tomorrow')):
        lb = WMO.get(d['weather_code'][i], '🌡 –').split(' ', 1)[1]
        blocks.append({'t': 'row', 'label': f'{name} · {lb}', 'value': f"{d['temperature_2m_min'][i]:.0f}° – {d['temperature_2m_max'][i]:.0f}°"})
        p = d['precipitation_probability_max'][i]
        blocks.append({'t': 'bar', 'label': 'Chance of rain', 'value': f'{p}%', 'frac': p / 100, 'color': cards.BLUE, 'nosep': True})
    return Pic({'icon': 'partly', 'title': 'Weather', 'sub': CITY + ' · ' + time.strftime('%H:%M'), 'blocks': blocks,
                'accent': cards.BLUE}, esc(f"Weather · {cur['temperature_2m']:.0f}° {label}"))

def day0(offset=0):
    return (now_ref().replace(hour=0, minute=0, second=0, microsecond=0)
            + dt.timedelta(days=offset))

def task_lines(ts, today):
    out = []
    for d, t in ts[:12]:
        if d is None:
            out.append(f'⚪ {esc(t)}')
        elif d < today:
            out.append(f'🔴 {esc(t)}  <i>overdue</i>')
        elif d == today:
            out.append(f'🟡 {esc(t)}  <i>today</i>')
        else:
            out.append(f'⚪ {esc(t)}  <i>{d:%a %d}</i>')
    return out

def tasks_text(only_due=False):
    today = dt.date.today(); ts = tasks()
    if only_due:
        ts = [t for t in ts if t[0] and t[0] <= today]
        return '\n'.join(task_lines(ts, today))
    if not ts:
        return Pic({'icon': 'check', 'title': 'Tasks', 'sub': 'All done', 'blocks': [{'t': 'text', 'text': 'Nothing left 🎉', 'dim': True}]}, 'Tasks · all done')
    late = sum(1 for d, _ in ts if d and d < today)
    return Pic({'icon': 'check', 'title': 'Tasks', 'sub': f'{len(ts)} open' + (f' · {late} overdue' if late else ''),
                'blocks': task_blocks(ts, today), 'foot': 'send “done <name>” to tick one off'}, esc(f'Tasks · {len(ts)} open'))

# ---------------- attendance / expenses / notes / lists / weather ----------------
CATS = {'food': 'food swiggy zomato lunch dinner breakfast snacks snack canteen chai coffee tea maggi dominos mcdonalds kfc starbucks restaurant cafe bakery burrito pizza biryani juice hotel dhaba eatery foods kitchen munch munchmart eatclub burger subway chaayos momos shawarma rolls dosa idli thali bistro diner bar pub tiffin mess wrap wraps swish condiments chips groceries grocery instamart zepto blinkit bigbasket dmart general store stores mart supermarket kirana provision provisions honey dairy milk fruits vegetables zeptonow',
        'fun': 'fun movie movies district bookmyshow pvr inox party game games netflix spotify steam sports sport turf playo techmash climbing gym fitness fit badminton football cricket swimming',
        'travel': 'travel auto uber ola rapido metro bus cab petrol fuel train bmrcl irctc redbus namma bmtc parking fastag'}
def category(word):
    w = word.lower()
    return next((c for c, words in CATS.items() if w in words.split()), w)

def guess_category(text):
    """First known category word in a free-text note ('spent 80 auto to college' -> travel)."""
    for w in re.findall(r'[a-z]+', (text or '').lower()):
        if category(w) in CATS: return category(w)
    return 'other'

def merchant_category(name, kind):
    """Guess a category for a bank merchant name; remembers your corrections."""
    key = name.upper()
    if key in data.setdefault('merchant_cats', {}):
        return data['merchant_cats'][key]
    words = re.findall(r'[a-z]+', name.lower())
    for word in words:
        c = category(word)
        if c in CATS:
            return c
    return 'other'

def recategorize():
    """Re-guess bank payments you never corrected by hand (after the word lists improve)."""
    n = 0
    for e in data['expenses']:
        if e.get('src') == 'axis' and e.get('dir', 'out') == 'out' and e.get('cat') != '-' and not e.get('manual'):
            c = merchant_category(e.get('merchant', ''), e.get('kind', ''))
            if c != e['cat']: e['cat'] = c; n += 1
    if n: save_data()
    return n

PICK = ['food', 'fun', 'travel', 'other']
OLD_CATS = {'groceries': 'food', 'sports': 'fun', 'shopping': 'other', 'bills': 'other', 'study': 'other', 'people': 'other'}
def cat_buttons(eid):
    return {'inline_keyboard': [[{'text': c, 'callback_data': f'cat|{eid}|{c}'} for c in PICK],
                                [{'text': '✕ not an expense', 'callback_data': f'cat|{eid}|-'}]]}

def migrate_cats():
    """Fold the old categories into food / fun / travel / other."""
    n = 0
    for e in data['expenses']:
        if e.get('cat') in OLD_CATS: e['cat'] = OLD_CATS[e['cat']]; n += 1
    mc = data.get('merchant_cats', {})
    for k, v in list(mc.items()):
        if v in OLD_CATS: mc[k] = OLD_CATS[v]
    if n: save_data()
    return n

# ---- "other": ask what it was for ----
def remember_alert(message_id, eid):
    am = state.setdefault('alert_msgs', {}); am[str(message_id)] = eid
    if len(am) > 150:
        for k in list(am)[:-150]: am.pop(k)
    save()

def for_target(msg, text):
    """The payment a message describes: a reply to a payment alert/question, or the answer right after tapping 'other'."""
    rep_ = (msg.get('reply_to_message') or {}).get('message_id')
    if rep_ and str(rep_) in state.get('alert_msgs', {}):
        state.pop('await_for', None); return state['alert_msgs'][str(rep_)]
    w = state.get('await_for')
    if w and time.time() - w.get('ts', 0) < 900 and text.strip() not in BUTTON_CMD and not text.startswith('/'):
        state.pop('await_for', None); save(); return w['id']
    return None

def set_for(eid, text):
    e = next((x for x in data['expenses'] if x.get('id') == eid), None)
    if not e: return 'That payment is gone.'
    e['for'] = text.strip()[:80]; save_data()
    return card('💸', f"₹{e['amt']:,.0f}", esc(who(e)), [f"🏷 <b>{e.get('cat', 'other')}</b> · for <b>{esc(e['for'])}</b> ✓"])

CAT_ICON = {'other': 'tag'}
MONTHS = {m: i for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'], 1)}

def spends(start, end, cat=None):
    """Money that went out between two dates (inclusive), skipping 'not an expense'."""
    return [e for e in data['expenses'] if e.get('dir', 'out') == 'out' and e.get('cat') != '-'
            and start <= dt.date.fromisoformat(e['date']) <= end and (cat is None or e.get('cat') == cat)]

BRANDS = [('swiggy instamart', 'Swiggy Instamart'), ('instamart', 'Swiggy Instamart'), ('swiggy', 'Swiggy'), ('zomato', 'Zomato'),
          ('zepto', 'Zepto'), ('blinkit', 'Blinkit'), ('bangalore metro', 'Namma Metro'), ('bmrcl', 'Namma Metro'),
          ('district', 'District'), ('bookmyshow', 'BookMyShow'), ('amazon', 'Amazon'), ('flipkart', 'Flipkart'),
          ('uber', 'Uber'), ('rapido', 'Rapido'), ('ola', 'Ola'), ('techmash', 'Playo'), ('playo', 'Playo'), ('munchmart', 'MunchMart')]
def who(e):
    n = (e.get('merchant') or e.get('note') or e.get('cat') or '?').strip()
    low = n.lower()
    return next((nice for k, nice in BRANDS if low.startswith(k) or f' {k}' in f' {low}'), n.title())

def vs(now_amt, before_amt, label):
    if not before_amt: return ''
    pct = (now_amt - before_amt) / before_amt * 100
    if abs(pct) < 3: return f'about the same as {label}'
    return f"{'▲' if pct > 0 else '▼'} {abs(pct):.0f}% vs {label}"

def month_bounds(y, m):
    first = dt.date(y, m, 1)
    nxt = dt.date(y + (m == 12), m % 12 + 1, 1)
    return first, nxt - dt.timedelta(days=1)

def pay_rows(rows, today, limit=8):
    out = []
    for e in sorted(rows, key=lambda e: (e['date'], e.get('time', '')), reverse=True)[:limit]:
        d = dt.date.fromisoformat(e['date'])
        when = 'Today' if d == today else 'Yesterday' if d == today - dt.timedelta(days=1) else d.strftime('%a %d %b')
        out.append({'t': 'row', 'label': who(e) + (f" · {e['for']}" if e.get('for') else ''), 'note': when, 'value': f"₹{e['amt']:,.0f}"})
    return out

def cat_bars(rows):
    by, cnt = {}, {}
    for e in rows:
        by[e['cat']] = by.get(e['cat'], 0) + e['amt']; cnt[e['cat']] = cnt.get(e['cat'], 0) + 1
    total = sum(by.values()) or 1; big = max(by.values() or [1])
    return [{'t': 'bar', 'label': f"{c.title()}  ·  {cnt[c]}", 'value': f'₹{v:,.0f}  ·  {v / total * 100:.0f}%', 'frac': v / big}
            for c, v in sorted(by.items(), key=lambda x: -x[1])], by

def top_places(rows, n=5):
    tot, cnt = {}, {}
    for e in rows:
        k = who(e); tot[k] = tot.get(k, 0) + e['amt']; cnt[k] = cnt.get(k, 0) + 1
    return [{'t': 'row', 'label': k, 'note': f'{cnt[k]}×', 'value': f'₹{v:,.0f}'} for k, v in sorted(tot.items(), key=lambda x: -x[1])[:n]]

def exp_buttons(by, extra):
    cats = [c for c, _ in sorted(by.items(), key=lambda x: -x[1])][:6]
    rows = [[{'text': c.title(), 'callback_data': f'exp|{c}{extra}'} for c in cats[i:i + 3]] for i in range(0, len(cats), 3)]
    rows.append([{'text': 'This week', 'callback_data': 'exp|week'}, {'text': 'Last month', 'callback_data': 'exp|last month'},
                 {'text': 'Recent', 'callback_data': 'exp|recent'}])
    return {'inline_keyboard': rows}

def money_view(y, m, what=None):
    """what: None = overview, a category = its payments, 'in' = who sent money."""
    today = dt.date.today(); first, last = month_bounds(y, m); upto = min(today, last)
    name = first.strftime('%B'); tag = '' if (y, m) == (today.year, today.month) else ' ' + name.lower()
    out = spends(first, upto)
    got = [e for e in data['expenses'] if e.get('dir') == 'in' and str(first) <= e['date'] <= str(upto)]
    back = [{'text': '← ' + name, 'callback_data': 'exp|' + tag.strip()}]
    if what == 'in':
        tot, cnt = {}, {}
        for e in got:
            k = who(e); tot[k] = tot.get(k, 0) + e['amt']; cnt[k] = cnt.get(k, 0) + 1
        blocks = [{'t': 'hero', 'big': f"₹{sum(tot.values()):,.0f}", 'small': f'received in {name}'}]
        blocks += [{'t': 'row', 'label': k, 'note': f'{cnt[k]}×', 'value': f'₹{v:,.0f}'} for k, v in sorted(tot.items(), key=lambda x: -x[1])]
        if not got: blocks.append({'t': 'text', 'text': 'Nothing received yet.', 'dim': True})
        pic = Pic({'icon': 'in', 'title': 'Received · ' + name, 'sub': f'{len(got)} payments', 'blocks': blocks}, esc(f'Received · {name}'))
        pic.markup = {'inline_keyboard': [back]}; return pic
    if what:
        rows = [e for e in out if e.get('cat') == what]
        blocks = [{'t': 'hero', 'big': f"₹{sum(e['amt'] for e in rows):,.0f}", 'small': f'{what} in {name}'}]
        blocks += pay_rows(rows, today, 25) if rows else [{'t': 'text', 'text': 'Nothing here yet.', 'dim': True}]
        pic = Pic({'icon': 'cash', 'title': what.title() + ' · ' + name, 'sub': f'{len(rows)} payments', 'blocks': blocks},
                  esc(f'{what.title()} · {name}'))
        pic.markup = {'inline_keyboard': [back]}; return pic
    total = sum(e['amt'] for e in out); big = max([sum(e['amt'] for e in out if e['cat'] == c) for c in PICK] + [1])
    blocks = [{'t': 'hero', 'big': f'₹{total:,.0f}', 'small': f'spent in {name}'}]
    for c in PICK:
        v = sum(e['amt'] for e in out if e['cat'] == c)
        blocks.append({'t': 'bar', 'label': c.title(), 'value': f'₹{v:,.0f}', 'frac': v / big})
    blocks += [{'t': 'gap'}, {'t': 'row', 'label': 'Received', 'note': f'{len(got)}×', 'value': f"+₹{sum(e['amt'] for e in got):,.0f}"}]
    pic = Pic({'icon': 'cash', 'title': 'Money · ' + name, 'sub': f'{len(out)} payments', 'blocks': blocks},
              esc(f'{name} · ₹{total:,.0f} spent'))
    pic.markup = {'inline_keyboard': [[{'text': c.title(), 'callback_data': f'exp|{c}{tag}'} for c in PICK],
                                      [{'text': 'Received', 'callback_data': f'exp|received{tag}'}]]}
    return pic

def expenses_text(arg=''):
    """expenses [this month|last month|<month>|week|last week|recent] [<category>]"""
    if isinstance(arg, int): arg = 'last month' if arg else ''
    a = (arg or '').lower().strip(); today = dt.date.today()
    cat = next((c for c in PICK if re.search(r'\b' + c + r'\b', a)), None)
    if not cat:
        for w in re.findall(r'[a-z]+', a):
            if category(w) in CATS: cat = category(w); break
    if re.search(r'\b(week|7 days)\b', a):
        return week_spend(today - dt.timedelta(days=7) if 'last' in a else today, cat)
    if re.search(r'\b(recent|latest)\b', a):
        rows = [e for e in data['expenses'] if e.get('dir', 'out') == 'out' and e.get('cat') != '-']
        return Pic({'icon': 'receipt', 'title': 'Recent payments', 'sub': 'last 12', 'blocks': pay_rows(rows, today, 12)}, 'Recent payments')
    y, m = today.year, today.month
    if 'last month' in a or 'previous month' in a:
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    else:
        mm = next((MONTHS[w[:3]] for w in re.findall(r'[a-z]+', a) if w[:3] in MONTHS and len(w) >= 3), None)
        if mm: y, m = (y - 1 if mm > today.month else y), mm
    if re.search(r'\b(received|in|got)\b', a): return money_view(y, m, 'in')
    return money_view(y, m, cat)

# ---------------- bank balance: set once, then follows every Axis payment ----------------
def bank_now():
    """Balance you set, plus money in and minus money out since then (None if never set)."""
    b = data.get('balance')
    if not b: return None
    amt = b['amt']
    for e in data['expenses']:
        if e.get('src') == 'cash' or f"{e['date']} {e.get('time', '00:00')}" < b['at']: continue
        amt += e['amt'] if e.get('dir') == 'in' else -e['amt']
    return amt

def bank_line():
    v = bank_now()
    return '' if v is None else f'🏦 ₹{v:,.2f} in bank'

# ---------------- monthly average balance (banks average the closing balance of every day) ----------------
def bank_at(when):
    """Balance at a moment ('YYYY-MM-DD HH:MM'), worked out from the balance you set and the payments around it."""
    b = data.get('balance')
    if not b: return None
    amt = b['amt']
    for e in data['expenses']:
        if e.get('src') == 'cash': continue
        t = f"{e['date']} {e.get('time', '00:00')}"; sign = 1 if e.get('dir') == 'in' else -1
        if b['at'] < t <= when: amt += sign * e['amt']          # after the set point: apply it
        elif when < t <= b['at']: amt -= sign * e['amt']        # before it: undo it
    return amt

def mab_target():
    return data.get('mab_target', 12000)

def mab_now(today=None):
    """Where this month's average balance stands and what you need to keep to reach the target."""
    if not data.get('balance'): return None
    today = today or dt.date.today(); target = mab_target()
    first, last = month_bounds(today.year, today.month)
    days = (last - first).days + 1
    n_past = (today - first).days                          # days that have already closed
    # If you gave the bank app's average, it covers the days before that date; only later days are worked out.
    a = data.get('mab_anchor')
    if a and a['date'][:7] == str(today)[:7] and a['date'] <= str(today):
        ad = dt.date.fromisoformat(a['date']); k = (ad - first).days
        total = a['avg'] * k + sum(bank_at(f'{ad + dt.timedelta(days=i)} 23:59') for i in range((today - ad).days))
        estimate = False
    else:
        total = sum(bank_at(f'{first + dt.timedelta(days=i)} 23:59') for i in range(n_past))
        estimate = data['balance']['at'][:10] > str(first)
    cur = bank_now(); left = days - n_past
    need = (target * days - total) / left
    return {'target': target, 'now': cur, 'need': need, 'left_days': left, 'days': days,
            'avg': total / n_past if n_past else cur,
            'proj': (total + cur * left) / days,                  # if the balance stays where it is
            'estimate': estimate, 'month': today.strftime('%B')}

def mab_line(m=None):
    m = m or mab_now()
    if not m: return ''
    head = f"📊 Avg balance ₹{m['avg']:,.0f} so far · need ₹{m['target']:,.0f}"
    if m['need'] <= 0: return head + f"\n✅ {m['month']}'s average is safe whatever you spend"
    if m['now'] >= m['need']: return head + f"\n✅ On track: keep at least <b>₹{m['need']:,.0f}</b> for the last {m['left_days']} day{'s' * (m['left_days'] != 1)}"
    return head + (f"\n⚠️ Short: you need <b>₹{m['need']:,.0f}</b> every day for the last {m['left_days']} day{'s' * (m['left_days'] != 1)}. "
                   f"Add ₹{m['need'] - m['now']:,.0f} to get back on track")

# ---------------- monthly budget: allowance in, savings goal, what's left ----------------
def budget_cfg():
    return data.setdefault('budget', {'income': 6000, 'goal': 1000})

def money_month(y, m, upto=None):
    """(money in, money out) for a month. Everything counts: allowance, friends paying back, every payment.
    Payments marked 'not counted' are skipped."""
    first, last = month_bounds(y, m); upto = min(upto or last, last)
    ins = outs = 0.0
    for e in data['expenses']:
        d = e.get('date', '')
        if not (str(first) <= d <= str(upto)): continue
        if e.get('dir') == 'in': ins += e['amt']
        elif e.get('cat') != '-': outs += e['amt']
    return ins, outs

def budget_now(today=None):
    """Where this month stands. The allowance counts as 'expected' until a payment that size arrives."""
    today = today or dt.date.today(); cfg = budget_cfg()
    first, last = month_bounds(today.year, today.month)
    ins, outs = money_month(today.year, today.month, today)
    got_allowance = any(e.get('dir') == 'in' and e['amt'] >= 0.8 * cfg['income'] and e['date'][:7] == str(today)[:7]
                        for e in data['expenses'])
    expected = 0 if got_allowance else cfg['income']
    can_spend = ins + expected - cfg['goal']           # everything that came in, minus what you want to keep
    left = can_spend - outs
    days_left = (last - today).days + 1
    return {'in': ins, 'expected': expected, 'out': outs, 'goal': cfg['goal'], 'income': cfg['income'],
            'can_spend': can_spend, 'left': left, 'days_left': days_left, 'per_day': left / days_left,
            'saved': ins + expected - outs, 'first': first, 'last': last}

def budget_line(b=None):
    b = b or budget_now()
    if b['left'] >= 0:
        return f"₹{b['left']:,.0f} left to spend · ₹{b['per_day']:,.0f}/day"
    return f"₹{-b['left']:,.0f} over · eating into your ₹{b['goal']:,.0f} savings"

def saved_history():
    """Saved per finished month (money in − money out), oldest first."""
    months = sorted({e['date'][:7] for e in data['expenses'] if e.get('date')})
    out = []
    for ym in months:
        y, m = int(ym[:4]), int(ym[5:7])
        if ym >= str(dt.date.today())[:7]: continue
        i, o = money_month(y, m); out.append((dt.date(y, m, 1), i - o))
    return out

def budget_pic():
    b = budget_now(); today = dt.date.today()
    ok = b['left'] >= 0
    blocks = [{'t': 'hero', 'big': f"₹{abs(b['left']):,.0f}",
               'small': (f"left to spend this month · ₹{b['per_day']:,.0f} a day for {b['days_left']} days" if ok
                         else f"over budget · ₹{b['goal']:,.0f} savings goal at risk")}]
    spent_frac = b['out'] / b['can_spend'] if b['can_spend'] > 0 else 1
    colr = cards.RED if spent_frac > 1 else cards.YELLOW if spent_frac > 0.8 else None
    bar = {'t': 'bar', 'label': 'Spent of what you can spend', 'value': f"₹{b['out']:,.0f} / ₹{max(b['can_spend'], 0):,.0f}",
           'frac': min(max(spent_frac, 0), 1)}
    if colr: bar['color'] = colr
    blocks += [{'t': 'gap'}, bar]
    other = b['in'] - (0 if b['expected'] else min(b['in'], b['income']))
    tiles = [('in', f"₹{b['in'] + b['expected']:,.0f}", 'in' + (' · allowance due' if b['expected'] else f" · ₹{other:,.0f} from others" if other > 0 else '')),
             ('cash', f"₹{b['out']:,.0f}", 'spent'),
             ('wallet', f"₹{max(b['saved'], 0):,.0f}", f"saved so far · goal ₹{b['goal']:,.0f}"),
             ('fire', f"₹{b['out'] / today.day:,.0f}", 'spent a day so far')]
    blocks += [{'t': 'gap'}, {'t': 'tiles', 'items': tiles}]
    hist = saved_history()
    if hist:
        blocks += [{'t': 'gap'}, {'t': 'head', 'text': 'SAVED EACH MONTH', 'note': f"total ₹{sum(max(v, 0) for _, v in hist):,.0f}"}]
        for d, v in hist[-6:][::-1]:
            blocks.append({'t': 'row', 'label': d.strftime('%B'), 'note': 'goal met' if v >= b['goal'] else f"₹{b['goal'] - v:,.0f} short",
                           'value': (f'₹{v:,.0f}' if v >= 0 else f'−₹{-v:,.0f}')})
    foot = f"₹{b['income']:,.0f} a month · keep ₹{b['goal']:,.0f} · change with “budget goal 1500”"
    return Pic({'icon': 'wallet', 'title': 'Budget · ' + today.strftime('%B'), 'sub': 'on track' if ok else 'over',
                'blocks': blocks, 'foot': foot}, esc(f"Budget · {budget_line(b)}"))

def month_spend(y, m, cat=None):
    today = dt.date.today(); first, last = month_bounds(y, m); cur = first <= today <= last
    upto = today if cur else last
    rows = spends(first, upto, cat)
    name = first.strftime('%B'); title = (cat.title() + ' · ' if cat else '') + name
    if not rows:
        return Pic({'icon': 'cash', 'title': title, 'sub': 'nothing yet', 'blocks': [{'t': 'text', 'text': 'No spending logged.', 'dim': True}]}, esc(f'{title} · nothing'))
    total = sum(e['amt'] for e in rows)
    py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
    pf, pl = month_bounds(py, pm)
    prev_to = min(pl, pf + dt.timedelta(days=(upto - first).days)) if cur else pl
    before = sum(e['amt'] for e in spends(pf, prev_to, cat)) if any(dt.date.fromisoformat(e['date']) <= pl and dt.date.fromisoformat(e['date']) >= pf for e in data['expenses']) else 0
    cmp_ = vs(total, before, pf.strftime('%b') + (' by this date' if cur else ''))
    blocks = [{'t': 'hero', 'big': f'₹{total:,.0f}', 'small': 'spent' + (' so far' if cur else '') + (f' · {cmp_}' if cmp_ else '')}]
    daily = []
    for k in range(last.day):
        d = first + dt.timedelta(days=k)
        daily.append(None if d > upto else sum(e['amt'] for e in rows if e['date'] == str(d)))
    labels = {k: str(k + 1) for k in range(0, last.day, 7)}; labels[last.day - 1] = str(last.day)
    blocks.append({'t': 'cols', 'vals': daily, 'labels': labels, 'hl': (today.day - 1) if cur else None, 'note': 'per day'})
    days = (upto - first).days + 1
    biggest = max(rows, key=lambda e: e['amt'])
    tiles = [('cash', f'₹{total / days:,.0f}', 'a day on average')]
    if cur and days < last.day:
        tiles.append(('up', f'₹{total / days * last.day:,.0f}', 'by month end at this pace'))
    else:
        tiles.append(('receipt', str(len(rows)), 'payments'))
    tiles.append(('fire', f"₹{biggest['amt']:,.0f}", 'biggest · ' + who(biggest)[:14]))
    if cat:
        tiles.append(('receipt', str(len(rows)), 'payments'))
    else:
        got = sum(e['amt'] for e in data['expenses'] if e.get('dir') == 'in' and first <= dt.date.fromisoformat(e['date']) <= upto)
        tiles.append(('in', f'₹{got:,.0f}', 'received'))
    blocks.append({'t': 'gap'}); blocks.append({'t': 'tiles', 'items': tiles})
    if cat:
        blocks.append({'t': 'head', 'text': 'TOP PLACES'}); blocks += top_places(rows, 4)
        blocks.append({'t': 'gap'}); blocks.append({'t': 'head', 'text': 'PAYMENTS'}); blocks += pay_rows(rows, today, 10)
        by = {}
    else:
        bars, by = cat_bars(rows)
        blocks.append({'t': 'head', 'text': 'WHERE IT WENT'}); blocks += bars
        blocks.append({'t': 'gap'}); blocks.append({'t': 'head', 'text': 'MOST PAID TO'}); blocks += top_places(rows)
    foot = 'tap a category below for details' if not cat else f'send “expenses {name.lower()}” for everything'
    pic = Pic({'icon': CAT_ICON.get(cat, 'cash') if CAT_ICON.get(cat) in cards.GLYPH else 'cash', 'title': title,
               'sub': f'{len(rows)} payments', 'blocks': blocks, 'foot': foot},
              esc(f'{title} · ₹{total:,.0f} spent'))
    pic.markup = exp_buttons(by, '' if cur else ' ' + name.lower()) if not cat else {'inline_keyboard': [[
        {'text': '← All of ' + name, 'callback_data': 'exp|' + ('' if cur else name.lower())},
        {'text': 'This week', 'callback_data': f'exp|week {cat}'}]]}
    return pic

def week_spend(ref, cat=None):
    today = dt.date.today(); start = ref - dt.timedelta(days=ref.weekday()); end = start + dt.timedelta(days=6)
    upto = min(end, today); rows = spends(start, upto, cat)
    label = 'This week' if start <= today <= end else f'Week of {start:%d %b}'
    title = (cat.title() + ' · ' if cat else '') + label
    total = sum(e['amt'] for e in rows)
    ps = start - dt.timedelta(days=7)
    before = sum(e['amt'] for e in spends(ps, ps + dt.timedelta(days=(upto - start).days), cat))
    cmp_ = vs(total, before, 'last week' + (' so far' if upto < end else ''))
    blocks = [{'t': 'hero', 'big': f'₹{total:,.0f}', 'small': 'spent' + (f' · {cmp_}' if cmp_ else '')}]
    daily = [None if start + dt.timedelta(days=k) > upto else sum(e['amt'] for e in rows if e['date'] == str(start + dt.timedelta(days=k))) for k in range(7)]
    blocks.append({'t': 'cols', 'vals': daily, 'labels': {k: (start + dt.timedelta(days=k)).strftime('%a') for k in range(7)},
                   'hl': today.weekday() if start <= today <= end else None})
    blocks.append({'t': 'gap'})
    if rows:
        if not cat:
            bars, _ = cat_bars(rows); blocks.append({'t': 'head', 'text': 'WHERE IT WENT'}); blocks += bars; blocks.append({'t': 'gap'})
        blocks.append({'t': 'head', 'text': 'PAYMENTS'}); blocks += pay_rows(rows, today, 10)
    pic = Pic({'icon': 'week', 'title': title, 'sub': f'{start:%d %b} – {end:%d %b} · {len(rows)} payments', 'blocks': blocks,
               'foot': f'≈ ₹{total / ((upto - start).days + 1):,.0f} a day' if rows else ''}, esc(f'{title} · ₹{total:,.0f}'))
    pic.markup = {'inline_keyboard': [[{'text': 'Last week', 'callback_data': 'exp|last week' + (f' {cat}' if cat else '')},
                                       {'text': 'This month', 'callback_data': 'exp|' + (cat or '')}]]}
    return pic

WMO = {0: '☀️ clear', 1: '🌤 mostly clear', 2: '⛅ partly cloudy', 3: '☁️ cloudy', 45: '🌫 fog', 48: '🌫 fog',
       51: '🌦 drizzle', 53: '🌦 drizzle', 55: '🌦 drizzle', 61: '🌧 rain', 63: '🌧 rain', 65: '🌧 heavy rain',
       80: '🌦 showers', 81: '🌧 showers', 82: '⛈ heavy showers', 95: '⛈ thunderstorm', 96: '⛈ thunderstorm', 99: '⛈ thunderstorm'}
def weather():
    url = ('https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s&current=temperature_2m,weather_code'
           '&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code'
           '&timezone=Asia%%2FKolkata&forecast_days=2' % (LAT, LON))
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)

def weather_text():
    w = weather(); d = w['daily']; cur = w['current']
    now = WMO.get(cur['weather_code'], '🌡 ')
    icon, label = now.split(' ', 1)
    body = [f"<b>{cur['temperature_2m']:.0f}°C</b>  {label}"]
    for i, name in enumerate(('Today', 'Tomorrow')):
        ic, lb = WMO.get(d['weather_code'][i], '🌡 –').split(' ', 1)
        body.append(f"<code>{name:<8}</code> {ic} {d['temperature_2m_min'][i]:.0f}–{d['temperature_2m_max'][i]:.0f}°  "
                    f"💧{d['precipitation_probability_max'][i]}%")
    return card(icon, 'Weather', CITY, body)

# ---------------- rain warnings ----------------
RAIN_PROB, RAIN_MM = 50, 0.2          # an hour counts as rainy at >= 50% chance and >= 0.2 mm expected
RAIN_WINDOW = (7, 22)                  # only warn about rain between 7 am and 10 pm
_rain_cache = {'at': 0, 'hours': []}

def rain_hours():
    """Next ~24 hours as (start, chance %, mm). Fetched at most every 15 minutes."""
    if time.time() - _rain_cache['at'] > 900:
        url = ('https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s'
               '&hourly=precipitation_probability,precipitation&timezone=Asia%%2FKolkata&forecast_days=2' % (LAT, LON))
        with urllib.request.urlopen(url, timeout=10) as r:
            h = json.load(r)['hourly']
        _rain_cache['hours'] = [(dt.datetime.fromisoformat(t), p or 0, m or 0)
                                for t, p, m in zip(h['time'], h['precipitation_probability'], h['precipitation'])]
        _rain_cache['at'] = time.time()
    return _rain_cache['hours']

def rain_spells(day):
    """Rainy stretches on a day within RAIN_WINDOW: [(start, end, max chance), ...]."""
    spells = []
    for t, p, m in rain_hours():
        if t.date() != day or not (RAIN_WINDOW[0] <= t.hour < RAIN_WINDOW[1]) or p < RAIN_PROB or m < RAIN_MM:
            continue
        if spells and spells[-1][1] == t:
            spells[-1] = (spells[-1][0], t + dt.timedelta(hours=1), max(spells[-1][2], p))
        else:
            spells.append((t, t + dt.timedelta(hours=1), p))
    return spells

def _hr(t):
    return t.strftime('%I %p').lstrip('0')

def umbrella_line():
    try:
        sp = rain_spells(dt.date.today())
        if not sp: return ''
        when = ', '.join(_hr(a) if b - a <= dt.timedelta(hours=1) else f'{_hr(a)}–{_hr(b)}' for a, b, _ in sp[:3])
        return f'☔ Rain likely {when} ({max(p for *_, p in sp)}%), take an umbrella'
    except Exception:
        return ''

def rain_alert(now):
    """'Rain in about an hour' heads-up, once per rainy stretch, at most twice a day."""
    today = str(now.date()); sent = [x for x in state.get('rain_alerted', []) if x.startswith(today)]
    if len(sent) >= 2: return None
    for a, b, p in rain_spells(now.date()):
        key = f'{a:%Y-%m-%d %H}'
        if key in sent: continue
        mins = (a - now.replace(tzinfo=None)).total_seconds() / 60
        if -30 <= mins <= 75:
            state['rain_alerted'] = state.get('rain_alerted', [])[-20:] + [key]; save()
            soon = 'now' if mins <= 10 else f'in about {"an hour" if mins > 45 else f"{round(mins / 5) * 5} min"}'
            till = f' until around {_hr(b)}' if b - a > dt.timedelta(hours=1) else ''
            return f'🌧 Rain likely {soon} ({p}%){till}. Take an umbrella if you\'re heading out.'
    return None

HELP = ('<b>Tap a button, or just type or say it</b>\n<blockquote>'
        '<b>Calendar</b>  <code>add gym friday 6-8pm</code> · <code>move gym to 7pm</code> · <code>cancel gym</code>\n'
        '<b>Tasks</b>  <code>task assignment friday</code> · <code>done assignment</code>\n'
        '<b>Money</b>  <code>spent 100 chai</code> · <code>balance 5000</code> · <code>mab</code> · <code>coach</code>\n'
        '<b>Notes</b>  <code>note …</code> · <code>list groceries milk, eggs</code>\n'
        '<b>More</b>  <code>digest</code> · <code>weather</code> · <code>send me dbms notes</code> · <code>undo</code></blockquote>')

# persistent button grid under the message box
BUTTONS = [['Week', 'Tasks', 'Money', 'Laptop']]
KEYBOARD = {'keyboard': [[{'text': b} for b in row] for row in BUTTONS], 'resize_keyboard': True, 'is_persistent': True,
            'input_field_placeholder': 'Message'}
BUTTON_CMD = {b: b.lower() for row in BUTTONS for b in row}
# old buttons still typed or tapped from history keep working
BUTTON_CMD.update({'🗓 Week': 'week', '✅ Tasks': 'tasks', '💻 Laptop': 'laptop', '🌤 Weather': 'weather',
                   '💸 Expenses': 'expenses', '🏦 Balance': 'balance', '📰 Digest': 'digest'})

class Text(str):
    """A text reply that carries its own inline buttons."""
    markup = None

TOK = r'(\d{1,2})(?:[:.](\d{2}))? ?(am|pm)?'
def _hm(h, mi, ap, guess=True):
    h = int(h); mi = int(mi or 0)
    if ap:
        if ap.lower() == 'pm' and h < 12: h += 12
        if ap.lower() == 'am' and h == 12: h = 0
    elif guess and h < 8:
        h += 12                                     # "4" on its own means 4 pm
    return (h, mi) if h < 24 and mi < 60 else None

def take_range(s):
    """Pull '12:30-4', 'from 12:30 to 4pm', 'till 4 from 12:30', 'till 4' out of s -> (rest, start, end)."""
    pats = [(r'\b(?:from )?' + TOK + r' ?(?:-|–|to|till|until|til) ?' + TOK + r'\b', 'se'),
            (r'\b(?:till|until|til|upto|up to) ' + TOK + r' (?:from|starting) ' + TOK + r'\b', 'es'),
            (r'\b(?:till|until|til|upto|up to|ending at|ends at|end at) ' + TOK + r'\b', 'e')]
    for pat, kind in pats:
        m = re.search(pat, s, re.I)
        if not m: continue
        g = m.groups()
        if kind == 'e':
            a, b = None, _hm(*g[0:3])
        else:
            x, y = _hm(*g[0:3]), _hm(*g[3:6])
            a, b = (x, y) if kind == 'se' else (y, x)
            if kind == 'se' and not (g[2] or g[5] or ':' in m.group(0) or '.' in m.group(0) or re.match(r'\s*from ', m.group(0), re.I)):
                continue                            # "room 2-4" with no time hints: leave it alone
            if a and b and b <= a and not (g[5] if kind == 'se' else g[2]):
                b = (b[0] + 12, b[1]) if b[0] + 12 < 24 else b
        if (kind != 'e' and not a) or not b:
            continue
        return s[:m.start()] + ' ' + s[m.end():], a, b
    return s, None, None

# ---------------- editing existing events ----------------
def event_objs(start, end):
    reg = EDataServer.SourceRegistry.new_sync(None); out = []
    for src in reg.list_enabled(EDataServer.SOURCE_EXTENSION_CALENDAR):
        try:
            c = ECal.Client.connect_sync(src, ECal.ClientSourceType.EVENTS, 2, None)
        except GLib.Error:
            continue
        if c.is_readonly(): continue
        found = []
        try:
            c.generate_instances_sync(int(start.timestamp()), int(end.timestamp()), None,
                                      lambda comp, s, e, *_: found.append((comp, s, e)) or True)
        except Exception:
            continue
        for comp, s, e in found:
            ic = comp.get_icalcomponent() if hasattr(comp, 'get_icalcomponent') else comp
            s, allday = to_local(s); e, _ = to_local(e)
            out.append({'c': c, 'src': src.get_uid(), 'uid': ic.get_uid(), 's': s, 'e': e, 'allday': allday,
                        'title': (ic.get_summary() or 'Untitled').strip()})
    return out

STOP = {'the', 'my', 'event', 'events', 'it', 'that', 'this', 'one', 'a', 'an', 'for', 'of', 'calendar', 'meeting'}
def find_event(query):
    now = dt.datetime.now().astimezone()
    evs = [e for e in event_objs(now - dt.timedelta(days=1), now + dt.timedelta(days=90)) if e['e'] > now - dt.timedelta(hours=12)]
    words = [w for w in re.findall(r"[\w']+", query.lower()) if w not in STOP]
    if not words:
        last = state.get('last_event')
        hit = [e for e in evs if e['uid'] == last]
        return hit[0] if hit else None
    best, score = None, 0
    for e in evs:
        t = e['title'].lower(); sc = sum(w in t for w in words) / len(words)
        if sc > score or (sc == score and best and e['s'] < best['s']):
            best, score = e, sc
    return best if score >= 0.5 else None

def _get_ic(ev):
    r = ev['c'].get_object_sync(ev['uid'], None, None); return r[1] if isinstance(r, tuple) else r

def _client_for(src_uid):
    reg = EDataServer.SourceRegistry.new_sync(None)
    return ECal.Client.connect_sync(reg.ref_source(src_uid), ECal.ClientSourceType.EVENTS, 5, None)

def when_str(s, e, allday):
    return s.strftime('%a %d %b') + ('' if allday else s.strftime(', %H:%M–') + e.strftime('%H:%M'))

def edit_event(query, spec=None, new_title=None):
    ev = find_event(query)
    if not ev:
        return f"Couldn't find an event matching <b>{esc(query)}</b>. Send <code>week</code> to see the names."
    ic = _get_ic(ev)
    if ic.get_first_property(ICalGLib.PropertyKind.RRULE_PROPERTY):
        return 'That one repeats, so change it in Google Calendar itself.'
    old = ic.as_ical_string(); s, e, allday = ev['s'], ev['e'], ev['allday']
    if new_title:
        ic.set_summary(new_title)
    if spec:
        p = parse_when(spec, want_parts=True)
        if not (p['day'] or p['start'] or p['end'] or p['dur']):
            return 'What should it change to? e.g. <code>change lunch to 12:30-4pm</code> or <code>move gym to friday</code>'
        if p['day']:
            shift = dt.timedelta(days=(p['day'] - s.date()).days); s += shift; e += shift
        if p['start'] or p['end']:
            if allday:
                st = p['start'] or (max(p['end'][0] - 1, 0), p['end'][1])
                s = dt.datetime.combine(s.date(), dt.time(*st)).astimezone(); e = s + dt.timedelta(hours=1); allday = False
            dur = e - s
            if p['start']:
                s = dt.datetime.combine(s.date(), dt.time(*p['start'])).astimezone(); e = s + (p['dur'] or dur)
            if p['end']:
                e = dt.datetime.combine(s.date(), dt.time(*p['end'])).astimezone()
            if e <= s:
                return f"That would end before it starts ({s:%H:%M} → {e:%H:%M})."
        elif p['dur'] and not allday:
            e = s + p['dur']
        dprop = ic.get_first_property(ICalGLib.PropertyKind.DURATION_PROPERTY)
        if dprop: ic.remove_property(dprop)
        ic.set_dtstart(ical_time(s, allday)); ic.set_dtend(ical_time(e, allday))
    ev['c'].modify_object_sync(ic, ECal.ObjModType.ALL, ECal.OperationFlags.NONE, None)
    push_undo({'t': 'edit', 'src': ev['src'], 'ical': old}); state['last_event'] = ev['uid']; save()
    return card('✏️', 'Updated', '', [f'<b>{esc(new_title or ev["title"])}</b>', f'🕒 {when_str(s, e, allday)}'], 'send “undo” to change it back')

def cancel_event(query):
    ev = find_event(query)
    if not ev:
        return f"Couldn't find an event matching <b>{esc(query)}</b>."
    ic = _get_ic(ev)
    if ic.get_first_property(ICalGLib.PropertyKind.RRULE_PROPERTY):
        return 'That one repeats, so remove it in Google Calendar itself.'
    old = ic.as_ical_string()
    ev['c'].remove_object_sync(ev['uid'], None, ECal.ObjModType.ALL, ECal.OperationFlags.NONE, None)
    push_undo({'t': 'deleted', 'src': ev['src'], 'ical': old})
    return card('🗑', 'Cancelled', '', [f'<s>{esc(ev["title"])}</s>', f'🕒 {when_str(ev["s"], ev["e"], ev["allday"])}'], 'send “undo” to bring it back')

# ---------------- laptop: find & send files ----------------
HOME = os.path.expanduser('~')
SKIP_DIRS = {'node_modules', 'venv', '.venv', '__pycache__', 'site-packages', 'VirtualBox VMs', 'isos', 'snap', 'build', 'dist', 'target'}
DOC_EXT = {'.pdf': 3, '.docx': 3, '.doc': 3, '.pptx': 3, '.ppt': 3, '.xlsx': 3, '.csv': 2, '.txt': 2, '.md': 2, '.odt': 3,
           '.jpg': 2, '.jpeg': 2, '.png': 2, '.heic': 2, '.zip': 1, '.ipynb': 2, '.py': 1, '.c': 1, '.cpp': 1, '.java': 1,
           '.sql': 1, '.mp3': 1, '.mp4': 1}
_index = {'t': 0, 'files': []}
def file_index():
    if time.time() - _index['t'] > 600:
        files = []
        for root, dirs, names in os.walk(HOME):
            dirs[:] = [d for d in dirs if not d.startswith('.') and d not in SKIP_DIRS]
            for n in names:
                if not n.startswith('.'):
                    files.append(os.path.join(root, n))
        _index.update(t=time.time(), files=files)
    return _index['files']

SECRET_RE = re.compile(r'api.?keys?|passw|secret|token|credential|\.env\b|\.pem$|\.key$|id_rsa|wallet', re.I)
FILE_STOP = {'in', 'inside', 'within', 'under', 'folder', 'folders', 'directory', 'dir', 'called', 'named', 'name', 'and', 'with', 'is', 'it', 'which', 'one', 'can', 'you', 'u', 'pdf', 'notes', 'note', 'my', 'the', 'a', 'an', 'me', 'file', 'files', 'send', 'please', 'pls', 'from', 'laptop', 'of', 'for', 'that', 'this'}
def find_files(query, limit=5):
    exact = set(re.findall(r'[\w\-()]+\.[a-z0-9]{1,5}\b', query.lower()))   # "commands.txt" typed in full
    words = [w for w in re.findall(r'[a-z0-9]+', query.lower()) if w not in FILE_STOP or w == 'pdf']
    exts = {w for w in words if '.' + w in DOC_EXT}; words = [w for w in words if w not in exts]
    if not words: return []
    need = max(1, -(-len(words) * 2 // 3))             # at least 2/3 of the words must appear in the path
    scored = []
    for f in file_index():
        name = os.path.basename(f).lower(); rel = os.path.relpath(f, HOME).lower()
        if exact and name not in exact:
            continue
        if SECRET_RE.search(rel):
            continue                                   # never send keys/passwords
        hits_name = sum(w in name for w in words); hits_path = sum(w in rel for w in words)
        if hits_path < need:
            continue
        if exts and os.path.splitext(name)[1][1:] not in exts:
            continue
        try:
            st = os.stat(f)
        except OSError:
            continue
        age_days = (time.time() - st.st_mtime) / 86400
        score = hits_name * 10 + hits_path * 4 + DOC_EXT.get(os.path.splitext(name)[1], 0) * 2 - min(age_days / 60, 5)
        scored.append((score, f, st.st_size))
    scored.sort(reverse=True)
    return scored[:limit]

def human(n):
    for u in ('B', 'KB', 'MB', 'GB'):
        if n < 1024: return f'{n:.0f} {u}' if u == 'B' else f'{n:.1f} {u}'
        n /= 1024
    return f'{n:.1f} TB'

def send_document(path, caption=''):
    boundary = '----tgbot' + os.urandom(8).hex()
    parts = []
    for k, v in (('chat_id', str(owner())), ('caption', plain(caption)), ('parse_mode', 'HTML')):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    fname = os.path.basename(path).replace('"', '')
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="document"; filename="{fname}"\r\n'
                 f'Content-Type: application/octet-stream\r\n\r\n'.encode() + open(path, 'rb').read() + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    req = urllib.request.Request(API + 'sendDocument', b''.join(parts), {'Content-Type': f'multipart/form-data; boundary={boundary}'})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)

def deliver(path):
    real = os.path.realpath(path)
    if not real.startswith(HOME + os.sep) or '/.' in real[len(HOME):] or SECRET_RE.search(real):
        return 'That file is off-limits.'
    size = os.path.getsize(real)
    if size > 50 * 1024 * 1024:
        return f'<b>{esc(os.path.basename(real))}</b> is {human(size)}, and Telegram bots can only send up to 50 MB.'
    api('sendChatAction', chat_id=owner(), action='upload_document')
    send_document(real, f'📎 <code>~/{esc(os.path.relpath(real, HOME))}</code>')
    return ''

def file_cmd(query):
    found = find_files(query)
    if not found:
        return card('🔎', 'No match', esc(query), ['<i>Try fewer or different words, e.g. part of the file name.</i>'])
    if len(found) == 1 or found[0][0] - found[1][0] >= 8:
        return deliver(found[0][1])
    state['file_pick'] = [f for _, f, _ in found]; save()
    rows = [[{'text': f'{os.path.basename(f)[:40]} · {human(sz)}', 'callback_data': f'file|{i}'}] for i, (_, f, sz) in enumerate(found)]
    body = [f'{i + 1}. <code>~/{esc(os.path.relpath(f, HOME))}</code>' for i, (_, f, _) in enumerate(found)]
    api('sendMessage', chat_id=owner(), text=card('🔎', 'Which one?', esc(query), body), parse_mode='HTML',
        reply_markup={'inline_keyboard': rows})
    return ''

# ---------------- laptop: status & control ----------------
def sh(*a, timeout=5):
    try:
        return subprocess.run(a, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ''

def rd(p):
    try: return open(p).read().strip()
    except OSError: return ''

def now_playing():
    names = re.findall(r"org\.mpris\.MediaPlayer2\.[^']+", sh('gdbus', 'call', '--session', '--dest', 'org.freedesktop.DBus',
                       '--object-path', '/org/freedesktop/DBus', '--method', 'org.freedesktop.DBus.ListNames'))
    for n in sorted(names, key=lambda n: not n.endswith('spotify')):
        get = lambda prop: sh('gdbus', 'call', '--session', '--dest', n, '--object-path', '/org/mpris/MediaPlayer2', '--method',
                              'org.freedesktop.DBus.Properties.Get', 'org.mpris.MediaPlayer2.Player', prop)
        st = get('PlaybackStatus')
        if 'Playing' in st or 'Paused' in st:
            md = get('Metadata')
            title = re.search(r"'xesam:title': <'((?:[^'\\]|\\.)*)'>", md); artist = re.search(r"'xesam:artist': <\['((?:[^'\\]|\\.)*)'", md)
            if title:
                return ('▶️' if 'Playing' in st else '⏸'), title.group(1), artist.group(1) if artist else ''
    return None

def _top_apps(n=4):
    """CPU over ~0.6 s and RAM, summed per app name."""
    def snap():
        out = {}
        for pid in os.listdir('/proc'):
            if not pid.isdigit(): continue
            try:
                st = open(f'/proc/{pid}/stat').read(); comm = st[st.index('(') + 1:st.rindex(')')]
                f = st[st.rindex(')') + 2:].split()
                out[pid] = (comm, int(f[11]) + int(f[12]), int(f[21]) * 4096)
            except Exception:
                pass
        return out
    a = snap(); t0 = time.time(); time.sleep(0.6); b = snap(); dt_ = time.time() - t0
    hz = os.sysconf('SC_CLK_TCK'); apps = {}
    for pid, (comm, ticks, rss) in b.items():
        name = {'gnome-shell': 'GNOME', 'Xwayland': 'GNOME', 'python3': 'Python scripts', 'ollama': 'AI (Ollama)'}.get(comm, comm)
        name = re.sub(r'^(brave|chrome|firefox|spotify|code|kitty)\b.*', lambda m: m.group(1), name, flags=re.I).title() if name == comm else name
        cpu = (ticks - a[pid][1]) / hz / dt_ * 100 / (os.cpu_count() or 1) if pid in a else 0   # % of the whole CPU
        c, r = apps.get(name, (0, 0)); apps[name] = (c + cpu, r + rss)
    return sorted(apps.items(), key=lambda x: -(x[1][0] * 50e6 + x[1][1]))[:n]

def laptop_status():
    bat = '/sys/class/power_supply/BAT0/'
    pct, st = rd(bat + 'capacity'), rd(bat + 'status')
    ac = rd('/sys/class/power_supply/AC0/online') == '1'
    try:
        health = int(rd(bat + 'energy_full')) / int(rd(bat + 'energy_full_design')) * 100
        now_e, pw = int(rd(bat + 'energy_now')), int(rd(bat + 'power_now'))
    except ValueError:
        health, now_e, pw = 0, 0, 0
    if st == 'Discharging' and pw > 0:
        h = now_e / pw; bat_lab = f'{int(h)}h {int(h % 1 * 60)}m left'
    elif st == 'Charging':
        bat_lab = 'charging'
    else:
        bat_lab = 'plugged in, held at 80%' if ac else 'on battery'
    temp = '–'
    for hw in os.listdir('/sys/class/hwmon'):
        if rd(f'/sys/class/hwmon/{hw}/name') == 'k10temp':
            temp = f"{int(rd(f'/sys/class/hwmon/{hw}/temp1_input') or 0) / 1000:.0f}°C"
    load = os.getloadavg()[0]; cores = os.cpu_count() or 1
    mem = dict(l.split(':') for l in open('/proc/meminfo').read().splitlines() if ':' in l)
    tot = int(mem['MemTotal'].split()[0]); avail = int(mem['MemAvailable'].split()[0])
    dsk = os.statvfs(HOME); free_gb = dsk.f_bavail * dsk.f_frsize / 1e9; tot_gb = dsk.f_blocks * dsk.f_frsize / 1e9
    wifi = sh('nmcli', '-t', '-f', 'ACTIVE,SSID,SIGNAL', 'dev', 'wifi'); wm = re.search(r'^yes:(.*):(\d+)$', wifi, re.M)
    up = int(float(rd('/proc/uptime').split()[0])); upt = f'{up // 86400}d {up % 86400 // 3600}h' if up >= 86400 else f'{up // 3600}h {up % 3600 // 60}m'
    locked = 'true' in sh('gdbus', 'call', '--session', '--dest', 'org.gnome.ScreenSaver', '--object-path', '/org/gnome/ScreenSaver',
                          '--method', 'org.gnome.ScreenSaver.GetActive')
    tiles = [('charging' if st == 'Charging' else 'battery', f'{pct}%', bat_lab),
             ('therm', temp, 'CPU temp'),
             ('memory', f'{min(load / cores * 100, 100):.0f}%', f'CPU · {cores} threads'),
             ('chip', f'{(tot - avail) / 1048576:.1f} GB', f'of {tot / 1048576:.0f} GB RAM'),
             ('disk', f'{free_gb:.0f} GB', f'free of {tot_gb:.0f} GB'),
             ('wifi', f'{wm.group(2)}%' if wm else 'Off', (wm.group(1) or 'Wi-Fi')[:16] if wm else 'Wi-Fi')]
    blocks = [{'t': 'tiles', 'items': tiles}, {'t': 'head', 'text': 'USING THE MOST'}]
    for name, (cpu, rss) in _top_apps():
        blocks.append({'t': 'row', 'label': name, 'value': f'{rss / 1e9:.1f} GB RAM' + (f' · {cpu:.0f}% CPU' if cpu >= 1 else '')})
    dev = []
    disp = sh('gdbus', 'call', '--session', '-d', 'org.gnome.Mutter.DisplayConfig', '-o', '/org/gnome/Mutter/DisplayConfig',
              '-m', 'org.gnome.Mutter.DisplayConfig.GetCurrentState')
    for mon in re.split(r"\(\('", disp)[1:]:
        nm = re.search(r"'display-name': <'([^']*)'>", mon)
        if nm and "'is-builtin': <true>" not in mon:
            dev.append((nm.group(1).replace('Inc. ', '').strip(), 'connected'))
    if EARBUDS_MAC:
        info = sh('bluetoothctl', 'info', EARBUDS_MAC)
        if 'Connected: yes' in info:
            nm = re.search(r'Name: (.+)', info); label = nm.group(1).strip() if nm else 'Earbuds'
            try:
                e = json.load(open(EARBUDS_JSON))
                dev.append((label, f"L {e['left']}% · R {e['right']}% · case {e['case']}%"))
            except Exception:
                dev.append((label, 'connected'))
    phone = [l.split()[0] for l in sh('adb', 'devices').splitlines()[1:] if l.endswith('device')]
    if phone:
        lvl = re.search(r'level: (\d+)', sh('adb', '-s', phone[0], 'shell', 'dumpsys', 'battery', timeout=4))
        dev.append(('Phone', f'{lvl.group(1)}%' if lvl else 'connected'))
    if dev:
        blocks += [{'t': 'gap'}, {'t': 'head', 'text': 'CONNECTED'}] + [{'t': 'row', 'label': a, 'value': b} for a, b in dev]
    ai = 'AI loaded' if '"models":[{' in sh('curl', '-s', '--max-time', '2', 'http://127.0.0.1:11434/api/ps').replace(' ', '') else 'AI asleep'
    foot = f'Battery health {health:.0f}% · up {upt} · {"🔒 locked" if locked else "unlocked"} · {ai}'
    return Pic({'icon': 'laptop', 'title': 'Laptop', 'sub': os.uname().nodename + ' · ' + time.strftime('%H:%M'), 'blocks': blocks, 'foot': foot},
               esc(f'Laptop · {pct}% · {temp}'))

def handle(text):
    t = BUTTON_CMD.get(text.strip(), text.strip()); low = t.lower().lstrip('/')
    if low in ('start', 'help', 'hi', 'hello', 'hey', 'menu'):
        return HELP
    if low == 'today':
        return day_pic(day0(), events(day0(), day0(1)), 'Today')
    if low in ('tomorrow', 'tmrw'):
        return day_pic(day0(1), events(day0(1), day0(2)), 'Tomorrow', 'calendar')
    if low == 'week':
        evs = events(day0(), day0(7)); blocks = []; busy = 0
        for i in range(7):
            d0 = day0(i); day = [e for e in evs if e[0] < d0 + dt.timedelta(days=1) and e[1] > d0]
            head = ('Today' if i == 0 else 'Tomorrow' if i == 1 else d0.strftime('%A')) + d0.strftime(' · %d %b')
            blocks.append({'t': 'head', 'text': head.upper(), 'note': '' if day else 'free', 'hl': i == 0})
            for b in ev_blocks(day):
                b['nosep'] = True; blocks.append(b)
            busy += bool(day)
        return Pic({'icon': 'week', 'title': 'This week', 'sub': f'{day0(0):%d %b} – {day0(6):%d %b}', 'blocks': blocks},
                   esc(f'This week · {len([e for e in evs if not e[2]])} events'))
    if low == 'next':
        now = dt.datetime.now().astimezone()
        up = [e for e in events(now - dt.timedelta(hours=1), now + dt.timedelta(days=14)) if not e[2] and e[1] > now]
        if not up:
            return Pic({'icon': 'next', 'title': 'Next up', 'blocks': [{'t': 'text', 'text': 'Nothing in the next 2 weeks ✨', 'dim': True}]}, 'Next up · nothing')
        s, e, _, title, loc = up[0]
        mins = int((s - now).total_seconds() // 60)
        days = (s.date() - now.date()).days
        rel = 'now' if mins <= 0 else f'in {mins} min' if mins < 90 else f'in {mins // 60} h {mins % 60} min' if days == 0 else 'tomorrow' if days == 1 else f'in {days} days'
        return Pic({'icon': 'next', 'title': 'Next up', 'sub': rel[0].upper() + rel[1:],
                    'blocks': [{'t': 'event', 'state': 'next', 'time': f'{s:%H:%M}', 'end': f'{e:%H:%M}', 'title': title,
                                'meta': loc.split(',')[0] if loc else '', 'right': s.strftime('%a %d %b')}]},
                   esc(f'Next: {title} · {s:%a %H:%M} ({rel})'))
    if low in ('laptop', 'pc', 'status', 'laptop status'):
        return laptop_status()
    m = re.match(r'^/?(?:send(?: me)?|get(?: me)?|find|file|fetch)\s+(.+)$', t, re.I)
    if m and not re.match(r'^(money|₹|rs)\b', m.group(1), re.I):
        return file_cmd(m.group(1))
    if low == 'tasks':
        return tasks_text()
    if low == 'undo':
        st = state.get('undo', [])
        if not st:
            return 'Nothing to undo.'
        u = st.pop(); save(); k = u['t']
        if k == 'event':
            delete_event(u['uid']); return 'Removed the event.'
        if k == 'edit':
            _client_for(u['src']).modify_object_sync(ICalGLib.Component.new_from_string(u['ical']), ECal.ObjModType.ALL, ECal.OperationFlags.NONE, None)
            return 'Changed it back.'
        if k == 'deleted':
            _client_for(u['src']).create_object_sync(ICalGLib.Component.new_from_string(u['ical']), ECal.OperationFlags.NONE, None)
            return 'Put the event back.'
        if k == 'task':
            task_client().remove_object_sync(u['uid'], None, ECal.ObjModType.ALL, ECal.OperationFlags.NONE, None)
            return 'Removed the task.'
        if k == 'done':
            c, ics = open_task_comps()
            c2 = task_client(); r = c2.get_object_sync(u['uid'], None, None); ic = r[1] if isinstance(r, tuple) else r
            set_task_status(ic, c2, False); return 'Marked it as not done.'
        if k in ('exp', 'note'):
            key = {'exp': 'expenses', 'note': 'notes'}[k]
            if data[key]: data[key].pop(); save_data()
            return 'Removed it.'
        if k == 'got':
            for name, it in u['items']:
                data['lists'].setdefault(name, []).append(it)
            save_data(); return 'Put it back on the list.'
        if k == 'list':
            lst = data['lists'].get(u['name'], [])
            for it in u['items']:
                if it in lst: lst.remove(it)
            save_data(); return 'Removed those items.'
        return 'Undone.'
    m = re.match(r'^/?(?:rename|retitle) (.*?) (?:to|as) (.+)$', t, re.I)
    if m:
        return edit_event(m.group(1), new_title=m.group(2).strip())
    m = re.match(r'^/?(?:change|move|edit|reschedule|shift|push|time) (.*?) ((?:to|till|until|from|on|at) .+|\d.*)$', t, re.I)
    if m:
        spec = re.sub(r'^to\s+', '', m.group(2), flags=re.I)
        return edit_event(m.group(1), spec)
    m = re.match(r'^/?(?:cancel|delete|remove) (?:the )?(?:event )?(.+)$', t, re.I)
    if m and not re.match(r'^(note|item)\b', m.group(1), re.I):
        return cancel_event(m.group(1))
    if low.startswith('add ') or low.startswith('/add'):
        p = parse_when(re.sub(r'^/?add\s*', '', t, flags=re.I))
        if not p:
            return 'When is it? e.g. <code>add DBMS lab friday 5pm</code>'
        title, s, e, allday = p
        uid = add_event(title, s, e, allday); push_undo({'t': 'event', 'uid': uid}); state['last_event'] = uid; save()
        when = s.strftime('%a %d %b') + ('' if allday else s.strftime(', %H:%M–') + e.strftime('%H:%M'))
        return card('📅', 'Added', '', [f'<b>{esc(title)}</b>', f'🕒 {when}'], 'send “undo” to remove')
    # ---- a specific day ----
    if low.startswith('day ') or low.startswith('on ') or low in [d for d in DAYS] or low in [d[:3] for d in DAYS]:
        p = parse_when(re.sub(r'^(day|on)\s+', '', low))
        if p:
            d0 = dt.datetime.combine(p[1].date(), dt.time()).astimezone()
            return day_pic(d0, events(d0, d0 + dt.timedelta(days=1)), d0.strftime('%A'), 'calendar')
    # ---- tasks ----
    m = re.match(r'^/?task\s+(.+)$', t, re.I)
    if m:
        p = parse_when(m.group(1)); title, due = (p[0], p[1].date()) if p else (m.group(1).strip(), None)
        push_undo({'t': 'task', 'uid': add_task(title, due)})
        return card('✅', 'Task added', '', [f'<b>{esc(title)}</b>'] + ([f'📆 due {due:%a %d %b}'] if due else []))
    m = re.match(r'^/?done\s+(.+)$', t, re.I)
    if m:
        q = m.group(1).lower().strip(); c, ics = open_task_comps()
        hits = [ic for ic in ics if q in (ic.get_summary() or '').lower()]
        if not hits:
            return f'No open task matching “{esc(q)}”.'
        if len(hits) > 1:
            return 'Which one?\n' + '\n'.join(f'○ {esc(ic.get_summary())}' for ic in hits[:8])
        set_task_status(hits[0], c, True); push_undo({'t': 'done', 'uid': hits[0].get_uid()})
        return f'✅ <s>{esc(hits[0].get_summary())}</s>  done!'
    # ---- expenses ----
    m = re.match(r'^(?:spent|paid)\s+(?:rs\.?|₹)?\s*(\d+(?:\.\d+)?)\s*(?:on|for)?\s*(.*)$', low)
    if m:
        amt = float(m.group(1)); cat = guess_category(m.group(2))
        data['expenses'].append({'date': str(now_ref().date()), 'amt': amt, 'cat': cat, 'note': m.group(2), 'dir': 'out', 'src': 'cash'})
        save_data(); push_undo({'t': 'exp'})
        month = sum(e['amt'] for e in data['expenses'] if e.get('dir', 'out') == 'out' and e['cat'] != '-' and e['date'][:7] == str(dt.date.today())[:7])
        api('sendMessage', chat_id=owner(), parse_mode='HTML', reply_markup=cat_buttons(data['expenses'][-1].setdefault('id', os.urandom(5).hex())),
            text=card('💸', f'₹{amt:,.0f}', esc(m.group(2) or cat), [f'🏷 <b>{cat}</b>'], f'₹{month:,.0f} spent this month · tap to change'))
        save_data(); return ''
    if re.match(r'^(received|incoming|credits?|payments?|transactions?|paid|debits?)\b', low) and not re.match(r'^paid \d', low):
        return payments_pic(low)
    if low in ('digest', 'news', 'hn', 'tech news', 'hacker news'):
        dg = latest_digest(3)
        if not dg: return 'No digest email in the last 3 days.'
        send_digest(dg); return ''
    m = re.match(r'^(?:expenses?|spending|spends|money(?=\s)|last month)\b\s*(.*)$', low)
    if m:
        return expenses_text(('last month ' if low.startswith('last month') else '') + m.group(1))
    # ---- notes ----
    m = re.match(r'^/?note\s+(.+)$', t, re.I | re.S)
    if m:
        data['notes'].append({'date': str(dt.date.today()), 'text': m.group(1).strip()}); save_data(); push_undo({'t': 'note'})
        return f'Noted ({len(data["notes"])}).'
    if low == 'notes':
        if not data['notes']:
            return card('📝', 'Notes', '', ['<i>None yet. Send</i> <code>note …</code>'])
        return card('📝', 'Notes', f'{len(data["notes"])}', [f'<code>{i}</code>  {esc(n["text"])}' for i, n in enumerate(data['notes'], 1)],
                    'delnote 2 removes note 2')
    m = re.match(r'^delnote\s+(\d+)$', low)
    if m:
        i = int(m.group(1)) - 1
        if 0 <= i < len(data['notes']):
            n = data['notes'].pop(i); save_data(); return f'Deleted: {esc(n["text"])}'
        return 'No note with that number.'
    # ---- lists ----
    if low == 'lists':
        if not data['lists']:
            return card('🛒', 'Lists', '', ['<i>None yet. Send</i> <code>list groceries milk, eggs</code>'])
        return card('🛒', 'Lists', '', [f'<b>{esc(k)}</b>  <i>{len(v)} item{"s" * (len(v) != 1)}</i>' for k, v in data['lists'].items()],
                    'list groceries shows one')
    m = re.match(r'^list\s+(\S+)\s*(.*)$', t, re.I)
    if m:
        name, rest = m.group(1).lower(), m.group(2).strip()
        lst = data['lists'].setdefault(name, [])
        if rest:
            items = [x.strip() for x in (rest.split(',') if ',' in rest else rest.split()) if x.strip()]
            lst.extend(items); save_data(); push_undo({'t': 'list', 'name': name, 'items': items})
        if not lst:
            data['lists'].pop(name, None); save_data(); return f'“{esc(name)}” is empty.'
        return card('🛒', name, f'{len(lst)} item{"s" * (len(lst) != 1)}', [f'▫️ {esc(x)}' for x in lst], 'got milk ticks one off')
    m = re.match(r'^(got|bought|remove)\s+(.+)$', low)
    if m:
        q = m.group(2).strip(); gone = []
        for name, lst in list(data['lists'].items()):
            for it in [x for x in lst if q in x.lower()]:
                lst.remove(it); gone.append((name, it))
            if not lst:
                del data['lists'][name]
        save_data()
        if gone:
            push_undo({'t': 'got', 'items': gone})
        return ('✓ ' + ', '.join(f'{esc(it)} ({esc(n)})' for n, it in gone)) if gone else f'“{esc(q)}” isn\'t on any list.'
    m = re.match(r'^clear\s+(\S+)$', low)
    if m and m.group(1) in data['lists']:
        del data['lists'][m.group(1)]; save_data(); return f'Cleared {esc(m.group(1))}.'
    if low in ('weather', 'rain', 'temperature', 'temp'):
        return weather_pic()
    if low == 'money': low = 'balance'
    m = re.match(r'^(?:balance|bank|bank balance)(?:\s+₹?\s*([\d,]+(?:\.\d+)?))?\s*$', low)
    if m:
        if m.group(1):
            data['balance'] = {'amt': float(m.group(1).replace(',', '')), 'at': dt.datetime.now().strftime('%Y-%m-%d %H:%M')}; save_data()
        v = bank_now()
        if v is None: return 'Send <code>balance 5000</code> with what your bank app shows.'
        cfg = budget_cfg(); first = dt.date.today().replace(day=1)
        spent = sum(e['amt'] for e in spends(first, dt.date.today()))
        left = cfg['income'] - cfg['goal'] - spent
        out = Text(f"<b>₹{v:,.2f}</b>  in bank\n<blockquote>"
                + (f"<b>₹{left:,.0f}</b> left to spend this month" if left >= 0 else f"<b>₹{-left:,.0f} over</b> this month's ₹{cfg['income'] - cfg['goal']:,.0f}")
                + ('\n' + mab_line() if data.get('balance') else '') + '</blockquote>')
        out.markup = {'inline_keyboard': [[{'text': 'Spending', 'callback_data': 'exp|'}, {'text': 'Last month', 'callback_data': 'exp|last month'}]]}
        return out
    m = re.match(r'^(?:mab|avg balance|average balance)\s+(?:avg|now|is|current)\s+₹?\s*([\d,]+(?:\.\d+)?)\s*$', low)
    if m:
        # the bank app's "current month average" so far: counts the days before today
        data['mab_anchor'] = {'date': str(dt.date.today()), 'avg': float(m.group(1).replace(',', ''))}; save_data()
        low = 'mab'
    m = re.match(r'^(?:mab|avg balance|average balance|min balance)(?:\s+₹?\s*([\d,]+))?\s*$', low)
    if m:
        if m.group(1): data['mab_target'] = int(m.group(1).replace(',', '')); save_data()
        mb = mab_now()
        if not mb: return 'Send <code>balance 5000</code> first, with what your bank app shows.'
        note = f"\n<i>Days before {dt.date.fromisoformat(data['balance']['at'][:10]):%d %b} are estimated from the balance you set.</i>" if mb['estimate'] else ''
        return (f"📊 <b>Average balance · {mb['month']}</b>\nNeed ₹{mb['target']:,.0f} · so far ₹{mb['avg']:,.0f}\n"
                f"If you spend nothing more: ₹{mb['proj']:,.0f}\n" + mab_line(mb).split('\n', 1)[1] + note)
    if low in ('coach', 'week check', 'how am i doing', 'spending'):
        return coach_text()
    m = re.match(r'^budget(?:\s+(goal|save|saving|savings|income|allowance)\s+₹?\s*([\d,]+))?\s*$', low)
    if m:
        if m.group(1):
            key = 'income' if m.group(1) in ('income', 'allowance') else 'goal'
            budget_cfg()[key] = int(m.group(2).replace(',', '')); save_data()
        return budget_pic()
    return None

# ---------------- background: event heads-up + morning/evening summary ----------------
# ---------------- spending coach: weekly check-in + a nudge when the month goes off pace ----------------
COACH_WEEKLY = (6, 20, 0)      # Sunday 8 pm
COACH_NUDGE = (21, 30)         # daily pace check

def month_pace(today=None):
    """How this month is going against allowance − savings goal."""
    today = today or dt.date.today(); cfg = budget_cfg()
    first, last = month_bounds(today.year, today.month)
    spent = sum(e['amt'] for e in spends(first, today))
    allowed = cfg['income'] - cfg['goal']
    days = (last - first).days + 1; gone = (today - first).days + 1; left_days = days - gone + 1
    # only project once there's a few days of data, or early spikes look like disasters
    proj = spent / gone * days if gone >= 5 else None
    left = allowed - spent
    return {'spent': spent, 'allowed': allowed, 'left': left, 'per_day': max(left, 0) / left_days,
            'proj': proj, 'save_proj': cfg['income'] - proj if proj is not None else None,
            'goal': cfg['goal'], 'left_days': left_days, 'month': today.strftime('%B')}

def coach_text(today=None):
    today = today or dt.date.today()
    start = today - dt.timedelta(days=6)
    week = spends(start, today)
    total = sum(e['amt'] for e in week)
    pace = month_pace(today)
    lines = [f'🧠 <b>Week check</b> · {start:%d %b} – {today:%d %b}']
    if not week:
        lines.append('No payments this week. Nothing to coach, nice.')
    else:
        lines.append(f'Spent <b>₹{total:,.0f}</b> in {len(week)} payment{"s" * (len(week) != 1)} · ₹{total / 7:,.0f}/day')
        # where it went
        by = {}
        for e in week: by[e.get('cat') or 'other'] = by.get(e.get('cat') or 'other', 0) + e['amt']
        top_cat, top_amt = max(by.items(), key=lambda kv: kv[1])
        if len(by) > 1:
            lines.append(f'Most went on <b>{esc(top_cat)}</b>: ₹{top_amt:,.0f} ({top_amt / total * 100:.0f}%)')
        # compare with the weeks before, once there's history
        prev = [sum(e['amt'] for e in spends(start - dt.timedelta(days=7 * k), today - dt.timedelta(days=7 * k)))
                for k in (1, 2, 3, 4)]
        prev = [x for x in prev if x > 0]
        if len(prev) >= 2:
            avg = sum(prev) / len(prev); diff = total - avg
            if abs(diff) >= max(150, 0.15 * avg):
                lines.append(f"{'▲' if diff > 0 else '▼'} ₹{abs(diff):,.0f} {'more' if diff > 0 else 'less'} than your usual week (₹{avg:,.0f})")
        # one concrete thing to act on: the place you paid most often
        places = {}
        for e in week: places.setdefault(who(e), []).append(e['amt'])
        name, amts = max(places.items(), key=lambda kv: (len(kv[1]), sum(kv[1])))
        if len(amts) >= 3:
            each = sum(amts) / len(amts)
            lines.append(f'{len(amts)}× {esc(name)} this week (₹{sum(amts):,.0f}). One less a week saves ~₹{each * 4:,.0f}/month')
        big = max(week, key=lambda e: e['amt'])
        if big['amt'] >= 0.25 * total and len(week) > 1:
            lines.append(f"Biggest: ₹{big['amt']:,.0f} · {esc(big.get('for') or who(big))}")
    # the month
    lines.append('')
    if pace['left'] < 0:
        lines.append(f"⚠️ {pace['month']}: ₹{-pace['left']:,.0f} over the ₹{pace['allowed']:,.0f} you can spend. That's coming out of your ₹{pace['goal']:,.0f} savings.")
    elif pace['save_proj'] is not None and pace['save_proj'] < pace['goal']:
        lines.append(f"⚠️ At this pace you'll save ₹{max(pace['save_proj'], 0):,.0f} in {pace['month']}, not ₹{pace['goal']:,.0f}. "
                     f"Keep it under <b>₹{pace['per_day']:,.0f}/day</b> to get there.")
    else:
        lines.append(f"✅ {pace['month']} is on track: ₹{pace['left']:,.0f} left · ₹{pace['per_day']:,.0f}/day for {pace['left_days']} days")
    return '\n'.join(lines)

def coach_nudge(today=None):
    """A short warning, only when the month has gone off pace."""
    pace = month_pace(today)
    if pace['left'] < 0:
        return f"⚠️ You're ₹{-pace['left']:,.0f} over this month's ₹{pace['allowed']:,.0f}. Anything more comes out of your savings."
    if pace['save_proj'] is not None and pace['save_proj'] < pace['goal'] - 100:
        return (f"⚠️ Heads up: at this pace you'll save ₹{max(pace['save_proj'], 0):,.0f} this month, not ₹{pace['goal']:,.0f}. "
                f"₹{pace['per_day']:,.0f}/day for the rest of {pace['month']} gets you back on track.")
    return None

# ---------------- heartbeat to the status page (optional) ----------------
# Put the check-in URL in ~/.config/status/beat_url and its key in ~/.config/status/beat_key to turn this on.
BEAT_URL_F = os.path.expanduser('~/.config/status/beat_url')
BEAT_KEY_F = os.path.expanduser('~/.config/status/beat_key')

OLA_KEY_F = os.path.expanduser('~/.config/ridecompare/olamaps.key')
_ola = {}

def ola_probe():
    """One Ola Maps place search, like RideCompare's. The status page can't reach Ola itself, so the laptop does."""
    t0 = time.time()
    try:
        key = open(OLA_KEY_F).read().strip()
        url = ('https://api.olamaps.io/places/v1/autocomplete?input=MG%20Road&location=12.9716,77.5946&api_key=' + key)
        req = urllib.request.Request(url, headers={'X-Request-Id': str(uuid.uuid4()), 'user-agent': 'status-check'})
        with urllib.request.urlopen(req, timeout=15) as r:
            n = len(json.load(r).get('predictions') or [])
        ok, detail = n > 0, (f'search ok, {n} results' if n else 'answered, but found nothing')
    except urllib.error.HTTPError as e:
        ok = False
        detail = {401: 'key rejected (401)', 403: 'key rejected (403)', 429: 'limit reached (429)'}.get(e.code, f'answered {e.code}')
        detail += ': RideCompare search is on backups'
    except Exception:
        return None                                  # the laptop's own internet blipped: not Ola's fault, check again soon
    return {'ok': ok, 'detail': detail, 'ms': int((time.time() - t0) * 1000), 'at': int(time.time())}

def heartbeat_loop():
    if not (os.path.exists(BEAT_KEY_F) and os.path.exists(BEAT_URL_F)): return
    key = open(BEAT_KEY_F).read().strip(); STATUS_URL = open(BEAT_URL_F).read().strip()
    while True:
        try:
            info = {}
            try: info['battery'] = open('/sys/class/power_supply/BAT0/capacity').read().strip() + '%'
            except OSError: pass
            for h in os.listdir('/sys/class/hwmon'):
                try:
                    if open(f'/sys/class/hwmon/{h}/name').read().strip() == 'k10temp':
                        info['cpu temp'] = f"{int(open(f'/sys/class/hwmon/{h}/temp1_input').read()) / 1000:.0f}°C"
                except OSError: pass
            up = float(open('/proc/uptime').read().split()[0])
            info['laptop up'] = f'{up / 3600:.0f} h' if up >= 3600 else f'{up / 60:.0f} min'
            # Ola Maps every ~30 minutes (about 1,500 requests a month)
            if os.path.exists(OLA_KEY_F) and time.time() - _ola.get('at', 0) > 1740:
                r = ola_probe()
                if r: _ola.update(r)
                else: _ola['at'] = time.time() - 1500    # retry in ~4 minutes
            if 'ok' in _ola: info['_ola'] = dict(_ola)
            req = urllib.request.Request(STATUS_URL, json.dumps(info).encode(),
                                         {'authorization': f'Bearer {key}', 'content-type': 'application/json',
                                          'user-agent': 'telegram-assistant-heartbeat'})
            urllib.request.urlopen(req, timeout=20).close()
        except Exception as e:
            log('heartbeat error', e)
        time.sleep(240)

def background():
    while True:
        try:
            if owner():
                now = dt.datetime.now().astimezone()
                for s, e, allday, title, loc in events(now, now + dt.timedelta(minutes=REMIND_MIN + 1)):
                    key = f'{s.isoformat()}|{title}'
                    if not allday and s > now and key not in state.setdefault('reminded', []):
                        state['reminded'] = state['reminded'][-200:] + [key]; save()
                        send(card('⏰', 'In 10 minutes', '', [f'<b>{esc(title)}</b>', f'🕒 {s:%H:%M}'] + ([f'📍 {esc(loc.split(",")[0])}'] if loc else [])))
                if RAIN_WINDOW[0] <= now.hour < RAIN_WINDOW[1] and (now.hour, now.minute) >= MORNING:
                    try:
                        msg = rain_alert(now)
                        if msg: send(msg)
                    except Exception as e: log('rain error', e)
                if (now.hour, now.minute) >= MORNING and state.get('morning') != str(now.date()):
                    state['morning'] = str(now.date()); save()
                    td = dt.date.today(); due = [t for t in tasks() if t[0] and t[0] <= td]
                    extra = ([{'t': 'gap'}, {'t': 'head', 'text': 'DUE TODAY'}] + task_blocks(due, td)) if due else []
                    try: money = bank_line()
                    except Exception: money = ''
                    send(day_pic(day0(), events(day0(), day0(1)), 'Good morning', 'sun', extra,
                                 '  ·  '.join(x for x in (umbrella_line(), money) if x)))
                    if False and now.day == 1 and state.get('budget_month') != str(now.date())[:7]:
                        state['budget_month'] = str(now.date())[:7]; save()
                        lm = (now.date().replace(day=1) - dt.timedelta(days=1)); i_, o_ = money_month(lm.year, lm.month)
                        g = budget_cfg()['goal']; v = i_ - o_
                        send(card('💰', lm.strftime('%B') + ' done', '', [
                            f"Saved <b>₹{v:,.0f}</b>" + (f" ✅ goal ₹{g:,.0f} met" if v >= g else f" · goal was ₹{g:,.0f}"),
                            f"In ₹{i_:,.0f} · spent ₹{o_:,.0f}"], 'new month: send budget to see this month'))
                wk = str(now.date())
                if (now.weekday(), now.hour, now.minute) >= COACH_WEEKLY and now.weekday() == COACH_WEEKLY[0] and state.get('coach_week') != wk:
                    state['coach_week'] = wk; save(); send(coach_text())
                if (now.hour, now.minute) >= COACH_NUDGE and state.get('coach_day') != wk:
                    state['coach_day'] = wk; save()
                    last = state.get('coach_nudged')
                    msg = coach_nudge()
                    if msg and (not last or (now.date() - dt.date.fromisoformat(last)).days >= 3):
                        state['coach_nudged'] = wk; save(); send(msg)
                if (now.hour, now.minute) >= COACH_NUDGE and state.get('mab_day') != wk:
                    state['mab_day'] = wk; save()
                    mb = mab_now(); last = state.get('mab_nudged')
                    if mb and mb['need'] > 0 and mb['now'] < mb['need'] and (not last or (now.date() - dt.date.fromisoformat(last)).days >= 2):
                        state['mab_nudged'] = wk; save()
                        send(f"⚠️ Your balance (₹{mb['now']:,.0f}) is below the ₹{mb['need']:,.0f} you need each day to keep a ₹{mb['target']:,.0f} average in {mb['month']}. "
                             f"Add ₹{mb['need'] - mb['now']:,.0f} to stay clear of the bank's charge.")
                if (now.hour, now.minute) >= EVENING and state.get('evening') != str(now.date()):
                    state['evening'] = str(now.date()); save()
                    tmr = dt.date.today() + dt.timedelta(days=1)
                    due = [t for d, t in tasks() if d == tmr]
                    extra = ([{'t': 'gap'}, {'t': 'head', 'text': 'DUE TOMORROW'}] + [{'t': 'task', 'title': t} for t in due]) if due else []
                    send(day_pic(day0(1), events(day0(1), day0(2)), 'Tomorrow', 'night', extra))
        except Exception as e:
            log('background error', e)
        time.sleep(30)

def save_file(msg):
    if msg.get('photo'):
        f = msg['photo'][-1]; name = time.strftime('photo-%Y%m%d-%H%M%S.jpg')
    else:
        f = msg.get('document') or msg.get('video'); name = f.get('file_name') or time.strftime('file-%Y%m%d-%H%M%S')
    if f.get('file_size', 0) > 20 * 1024 * 1024:
        return 'Telegram only lets bots download files up to 20 MB.'
    path = api('getFile', file_id=f['file_id'])['result']['file_path']
    os.makedirs(DOWNLOADS, exist_ok=True)
    name = os.path.basename(name).lstrip('.') or 'file'
    dest = os.path.join(DOWNLOADS, name); base, ext = os.path.splitext(dest); i = 1
    while os.path.exists(dest):
        dest = f'{base}-{i}{ext}'; i += 1
    with urllib.request.urlopen(f'https://api.telegram.org/file/bot{TOKEN}/{path}', timeout=60) as r, open(dest, 'wb') as out:
        out.write(r.read())
    return card('📥', 'Saved to laptop', '', [f'<code>~/Downloads/Telegram/{esc(os.path.basename(dest))}</code>'])

STT_PY = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stt-venv/bin/python')
STT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stt.py')
def transcribe(f):
    """Voice note -> text, with a local Whisper model (nothing leaves the laptop)."""
    if f.get('duration', 0) > 180:
        raise ValueError('voice notes up to 3 minutes')
    if f.get('file_size', 0) > 20 * 1024 * 1024:
        raise ValueError('too big')
    api('sendChatAction', chat_id=owner(), action='typing')
    path = api('getFile', file_id=f['file_id'])['result']['file_path']
    tmp = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'bot-voice' + os.path.splitext(path)[1])
    with urllib.request.urlopen(f'https://api.telegram.org/file/bot{TOKEN}/{path}', timeout=60) as r, open(tmp, 'wb') as out:
        out.write(r.read())
    try:
        r = subprocess.run([STT_PY, '-I', STT_SCRIPT, tmp], capture_output=True, text=True, timeout=180,
                           env={**os.environ, 'HF_HUB_OFFLINE': '1'})
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
        if not out:
            raise RuntimeError((r.stderr or 'no output').strip().splitlines()[-1][:120])
        log('voice', out.get('lang'), out.get('text'))
        return out.get('text', '')
    finally:
        try: os.remove(tmp)
        except OSError: pass

# ---------------- Jarvis (the voice assistant on the laptop) from the phone ----------------
RUNTIME = os.environ.get('XDG_RUNTIME_DIR', '/tmp')
JARVIS_SOCK = os.path.join(RUNTIME, 'assistant.sock')
JARVIS_DIR = os.path.join(RUNTIME, 'assistant-remote')
JARVIS_RE = re.compile(r'^\s*(?:hey|ok|okay|yo|hi)?[\s,]*(?:jarvis|assistant)\b[\s,.:!?-]*', re.I)
JARVIS_FOLLOW = 180      # messages this soon after Jarvis answered go back to Jarvis
# ...except the bot's own buttons and commands, which always stay with the bot
BOT_CMD_RE = re.compile(r'^/|^(spent|paid|task|done|note|notes|delnote|list|lists|got|bought|clear|balance|bank|budget|mab|'
                        r'expenses?|spending|digest|undo|week|today|tomorrow|next|tasks|coach|received|rename|cancel)\b', re.I)

def for_jarvis(msg, text, was_voice):
    # (BUTTON_CMD is defined further down; this only runs once the bot is going)
    """The request for Jarvis in this message, or None if it's for the bot."""
    m = JARVIS_RE.match(text)
    if m: return text[m.end():].strip() or 'hello'
    if was_voice and os.path.exists(JARVIS_SOCK): return text     # every voice note goes to Jarvis (the bot if Jarvis is off)
    rep_id = (msg.get('reply_to_message') or {}).get('message_id')
    if rep_id and rep_id in state.get('jarvis_msgs', []): return text
    if time.time() - state.get('jarvis_at', 0) < JARVIS_FOLLOW:
        if was_voice or not (text.strip() in BUTTON_CMD or BOT_CMD_RE.match(text.strip())): return text
    return None

def send_voice(path, caption):
    bnd = uuid.uuid4().hex
    parts = b''
    for k, v in (('chat_id', str(owner())), ('caption', plain(caption)[:1000]), ('reply_markup', json.dumps(KEYBOARD))):
        parts += f'--{bnd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    parts += (f'--{bnd}\r\nContent-Disposition: form-data; name="voice"; filename="assistant.ogg"\r\n'
              f'Content-Type: audio/ogg\r\n\r\n').encode() + open(path, 'rb').read() + f'\r\n--{bnd}--\r\n'.encode()
    req = urllib.request.Request(API + 'sendVoice', parts, {'Content-Type': f'multipart/form-data; boundary={bnd}'})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r).get('result', {}).get('message_id')

def ask_jarvis(text):
    """Hand the request to Jarvis on the laptop and send back its answer as a voice note (runs in a thread)."""
    rid = uuid.uuid4().hex[:12]
    out = os.path.join(JARVIS_DIR, rid + '.json')
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        s.sendto(f'remote:{rid}:{text}'.encode()[:8000], JARVIS_SOCK); s.close()
    except OSError:
        send("🤖 The laptop assistant isn't running right now."); return
    deadline = time.time() + 300
    while not os.path.exists(out):
        if time.time() > deadline:
            send("🤖 The laptop assistant didn't answer in time."); return
        try: api('sendChatAction', chat_id=owner(), action='record_voice')
        except Exception: pass
        for _ in range(5):
            if os.path.exists(out): break
            time.sleep(1)
    try:
        res = json.load(open(out))
    except Exception:
        res = {}
    say = res.get('say') or 'Something went wrong on my end.'
    mid = None
    try:
        if res.get('voice') and os.path.exists(res['voice']):
            mid = send_voice(res['voice'], say)
    except Exception as e:
        log('jarvis voice send failed', e)
    if not mid:
        try:
            mid = api('sendMessage', chat_id=owner(), text=f'🤖 {say}', reply_markup=json.dumps(KEYBOARD)).get('result', {}).get('message_id')
        except Exception as e:
            log('jarvis send failed', e)
    if mid:
        state['jarvis_msgs'] = (state.get('jarvis_msgs', []) + [mid])[-50:]
    state['jarvis_at'] = time.time(); save()
    for f in (out, res.get('voice') or ''):
        try: os.remove(f)
        except OSError: pass

# ---------------- Axis Bank alert emails -> expenses (via the laptop's Google account) ----------------
import imaplib, email as emaillib, email.utils, subprocess
def goa_google():
    """Path of the Google account signed in under Settings → Online Accounts."""
    if GOA_ACCOUNT: return GOA_ACCOUNT
    out = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.gnome.OnlineAccounts', '--object-path', '/org/gnome/OnlineAccounts',
                          '--method', 'org.freedesktop.DBus.ObjectManager.GetManagedObjects'], capture_output=True, text=True).stdout
    for path in dict.fromkeys(re.findall(r"'(/org/gnome/OnlineAccounts/Accounts/[^']+)'", out)):
        pt = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.gnome.OnlineAccounts', '--object-path', path, '--method',
                             'org.freedesktop.DBus.Properties.Get', 'org.gnome.OnlineAccounts.Account', 'ProviderType'],
                            capture_output=True, text=True).stdout
        if 'google' in pt:
            return path
    raise RuntimeError('no Google account in GNOME Online Accounts')

def gmail():
    GOA = goa_google()
    out = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.gnome.OnlineAccounts', '--object-path', GOA,
                          '--method', 'org.gnome.OnlineAccounts.OAuth2Based.GetAccessToken'], capture_output=True, text=True).stdout
    tok = re.search(r"\('([^']+)'", out).group(1)
    props = subprocess.run(['gdbus', 'call', '--session', '--dest', 'org.gnome.OnlineAccounts', '--object-path', GOA,
                            '--method', 'org.freedesktop.DBus.Properties.GetAll', 'org.gnome.OnlineAccounts.Account'],
                           capture_output=True, text=True).stdout
    user = re.search(r"'Identity': <'([^']+)'>", props).group(1)
    global MY_EMAIL; MY_EMAIL = user
    M = imaplib.IMAP4_SSL('imap.gmail.com', timeout=30)
    M.authenticate('XOAUTH2', lambda _: f'user={user}\x01auth=Bearer {tok}\x01\x01'.encode())
    M.select('"[Gmail]/All Mail"', readonly=True)
    return M

import hashlib
def tx_id(tx):
    return hashlib.sha1(f"{tx.get('info')}|{tx.get('date')}|{tx.get('time')}|{tx.get('amt')}".encode()).hexdigest()[:10]

def fix_old_payments():
    """One-time repair: unique ids and the real sender name for incoming UPI."""
    changed = False
    for e in data.get('expenses', []):
        if e.get('src') == 'axis':
            parts = (e.get('info') or '').split('/')
            if len(parts) >= 4 and parts[3].strip() and e.get('merchant') != parts[3].strip():
                e['merchant'] = parts[3].strip(); changed = True
            if e.get('id') in (None, 'axis.bank.in') or len(e.get('id', '')) != 10:
                e['id'] = tx_id(e); changed = True
    if changed: save_data()

def payments_pic(arg):
    """received/paid lists: 'received today', 'payments this week', 'paid alex'."""
    a = arg.lower().strip(); direction = None
    m = re.match(r'^(received|incoming|got paid|credits?|money in|in)\b\s*(.*)$', a)
    if m: direction, a = 'in', m.group(2)
    m = re.match(r'^(paid|payments?|sent|spent|debits?|money out|out|transactions?)\b\s*(.*)$', a)
    if m and direction is None: direction, a = ('out' if m.group(1) not in ('payments', 'payment', 'transactions', 'transaction') else None), m.group(2)
    a = re.sub(r'^(to|from|by|on|for)\s+', '', a).strip()
    today = dt.date.today(); start, end, label = None, today, 'Recent'
    for word, s0, lab in (('today', today, 'Today'), ('yesterday', today - dt.timedelta(days=1), 'Yesterday'),
                          ('this week', today - dt.timedelta(days=today.weekday()), 'This week'),
                          ('week', today - dt.timedelta(days=6), 'Last 7 days'),
                          ('this month', today.replace(day=1), today.strftime('%B')), ('month', today.replace(day=1), today.strftime('%B'))):
        if re.search(r'\b' + word + r'\b', a):
            start, label = s0, lab; a = re.sub(r'\b' + word + r'\b', '', a).strip()
            if word == 'yesterday': end = s0
            break
    who = re.sub(r'^(me|someone|anyone)\b\s*', '', a).strip()
    rows = []
    for e in data['expenses']:
        d = dt.date.fromisoformat(e['date'])
        if start and not (start <= d <= end): continue
        if direction and e.get('dir', 'out') != direction: continue
        if who and who not in (e.get('merchant') or '').lower(): continue
        if e.get('cat') == '-': continue
        rows.append(e)
    if not start and not who:
        rows = rows[-12:]
    rows.sort(key=lambda e: (e['date'], e.get('time', '')), reverse=True)
    title = {'in': 'Received', 'out': 'Paid'}.get(direction, 'Payments')
    sub = label + (f' · {who.title()}' if who else '')
    if not rows:
        return Pic({'icon': 'cash', 'title': title, 'sub': sub, 'blocks': [{'t': 'text', 'text': 'Nothing found.', 'dim': True}]},
                   esc(f'{title} · {sub} · nothing'))
    tin = sum(e['amt'] for e in rows if e.get('dir') == 'in'); tout = sum(e['amt'] for e in rows if e.get('dir', 'out') == 'out')
    big = f'₹{tin:,.0f}' if direction == 'in' else f'₹{tout:,.0f}' if direction == 'out' else f'+₹{tin:,.0f}'
    small = ('received' if direction == 'in' else 'paid' if direction == 'out' else f'in · −₹{tout:,.0f} out') + f' · {len(rows)} payment' + ('s' if len(rows) != 1 else '')
    blocks = [{'t': 'hero', 'big': big, 'small': small}]
    for e in rows[:15]:
        d = dt.date.fromisoformat(e['date'])
        when = ('Today' if d == today else 'Yesterday' if d == today - dt.timedelta(days=1) else d.strftime('%a %d %b')) + (f" · {e['time']}" if e.get('time') else '')
        inn = e.get('dir') == 'in'
        blocks.append({'t': 'event', 'state': 'normal', 'time': ('+' if inn else '−') + f"₹{e['amt']:,.0f}", 'title': (e.get('merchant') or '?').title(),
                       'meta': '', 'right': when, 'tcolor': cards.GREEN if inn else cards.TEXT})
    caption = f'{title} · {sub} · ' + (f'₹{tin:,.0f} in' if direction != 'out' else '') + (' · ' if direction is None else '') + (f'₹{tout:,.0f} out' if direction != 'in' else '')
    return Pic({'icon': 'cash', 'title': title, 'sub': sub, 'blocks': blocks}, esc(caption))

def parse_axis(msg):
    part = next((p for p in msg.walk() if p.get_content_type() in ('text/plain', 'text/html')), msg)
    t = part.get_payload(decode=True).decode(errors='ignore')
    t = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', t)))
    m = re.search(r'Amount (Debited|Credited): INR ([\d,]+(?:\.\d+)?)', t)
    if not m:
        return None
    when = re.search(r'Date & Time: (\d\d-\d\d-\d\d), (\d\d:\d\d)', t)
    info = re.search(r'Transaction Info: (.+?)(?: If this| Feel free| Always| Regards| Call us|$)', t)
    info = info.group(1).strip() if info else ''
    parts = info.split('/')
    kind = parts[1] if len(parts) > 2 else ''
    name = parts[3].strip() if len(parts) >= 4 and parts[3].strip() else (info or 'Unknown')
    d = dt.datetime.strptime(when.group(1) + ' ' + when.group(2), '%d-%m-%y %H:%M') if when else dt.datetime.now()
    return {'dir': 'out' if m.group(1) == 'Debited' else 'in', 'amt': float(m.group(2).replace(',', '')),
            'date': str(d.date()), 'time': d.strftime('%H:%M'), 'merchant': name, 'kind': kind, 'info': info}

def check_axis(announce=True):
    seen = set(state.get('axis_seen', []))
    first = not state.get('axis_seen')
    since = (dt.date.today().replace(day=1) if first else dt.date.today() - dt.timedelta(days=3)).strftime('%d-%b-%Y')
    M = gmail()
    try:
        _, d = M.search(None, f'(SINCE {since} FROM "alerts@axis.bank.in")')
        for i in d[0].split():
            _, hdr = M.fetch(i, '(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])')
            mid = (re.search(rb'<([^>]+)>', hdr[0][1]) or [None, b''])[1].decode() if hdr and hdr[0] else ''
            if not mid or mid in seen:
                continue
            seen.add(mid)
            msg = emaillib.message_from_bytes(M.fetch(i, '(BODY.PEEK[])')[1][0][1])
            tx = parse_axis(msg)
            if not tx:
                continue
            tx['id'] = tx_id(tx); tx['src'] = 'axis'
            tx['cat'] = merchant_category(tx['merchant'], tx['kind']) if tx['dir'] == 'out' else 'in'
            tx['note'] = tx['merchant']
            data['expenses'].append(tx); save_data()
            if announce and not first and tx['dir'] == 'out':
                month = sum(e['amt'] for e in data['expenses'] if e.get('dir', 'out') == 'out' and e['cat'] != '-'
                            and e['date'][:7] == tx['date'][:7])
                line = f"<b>−₹{tx['amt']:,.0f}</b>  to {esc(who(tx))}\n<i>{tx['cat']}" + (f" · ₹{bank_now():,.0f} in bank" if bank_now() is not None else '') + "</i>"
                try:
                    mb = mab_now()
                    if mb and mb['need'] > 0 and mb['now'] < mb['need']:
                        line += f"\n⚠️ Below the ₹{mb['need']:,.0f} you need for the ₹{mb['target']:,.0f} average"
                except Exception as e: log('mab error', e)
                if tx['cat'] == 'other': line += "\n<i>reply with what it was for</i>"
                r = api('sendMessage', chat_id=owner(), parse_mode='HTML', reply_markup=cat_buttons(tx['id']), text=line)
                mid = (r or {}).get('result', {}).get('message_id')
                if mid: remember_alert(mid, tx['id'])
            elif announce and not first and tx['dir'] == 'in':
                api('sendMessage', chat_id=owner(), parse_mode='HTML',
                    text=f"<b>+₹{tx['amt']:,.0f}</b>  from {esc(who(tx))}" + (f"\n<i>₹{bank_now():,.0f} in bank</i>" if bank_now() is not None else ''))
    finally:
        state['axis_seen'] = list(seen)[-500:]; save()
        try: M.logout()
        except Exception: pass
    return first

def backfill_axis(since):
    """Quietly import older Axis alerts (for month-to-month comparisons). Skips anything already saved."""
    have = {e.get('id') for e in data['expenses']}; n = 0
    M = gmail()
    try:
        _, d = M.search(None, f'(SINCE {since} FROM "alerts@axis.bank.in")')
        ids = d[0].split()
        for k in range(0, len(ids), 40):
            _, got = M.fetch(b','.join(ids[k:k + 40]), '(BODY.PEEK[])')
            for part in got:
                if not isinstance(part, tuple): continue
                tx = parse_axis(emaillib.message_from_bytes(part[1]))
                if not tx: continue
                tx['id'] = tx_id(tx)
                if tx['id'] in have: continue
                have.add(tx['id']); tx['src'] = 'axis'; tx['note'] = tx['merchant']
                tx['cat'] = merchant_category(tx['merchant'], tx['kind']) if tx['dir'] == 'out' else 'in'
                data['expenses'].append(tx); n += 1
    finally:
        try: M.logout()
        except Exception: pass
    data['expenses'].sort(key=lambda e: (e['date'], e.get('time', '')))
    save_data()
    return n

def on_callback(cb):
    kind, eid, cat = ((cb.get('data') or '').split('|') + ['', ''])[:3]
    if kind == 'file':
        api('answerCallbackQuery', callback_query_id=cb['id'], text='Sending…')
        picks = state.get('file_pick', [])
        r = deliver(picks[int(eid)]) if eid.isdigit() and int(eid) < len(picks) else 'That list expired, search again.'
        if r: send(r)
        return
    if kind == 'exp':
        api('answerCallbackQuery', callback_query_id=cb['id'])
        send(expenses_text(eid)); return
    if kind != 'cat':
        return
    e = next((x for x in data['expenses'] if x.get('id') == eid), None)
    if e:
        e['cat'] = cat; e['manual'] = True
        if cat != '-' and e.get('merchant') and e.get('kind') != 'P2A':   # shops only: a friend can be paid for anything
            for x in data['expenses']:                  # apply to that shop's other payments too
                if x.get('merchant', '').upper() == e['merchant'].upper() and x.get('dir', 'out') == 'out' and not x.get('manual'):
                    x['cat'] = cat
            data.setdefault('merchant_cats', {})[e['merchant'].upper()] = cat   # remember for next time
        save_data()
        label = 'not counted' if cat == '-' else cat
        api('editMessageText', chat_id=cb['message']['chat']['id'], message_id=cb['message']['message_id'],
            parse_mode='HTML', text=card('💸', f"₹{e['amt']:,.0f}", esc(e['merchant'].title()),
                                         [f"🏷 <b>{label}</b> ✓" + (f" · for <b>{esc(e['for'])}</b>" if e.get('for') else '')]))
        if cat == 'other':
            r = api('sendMessage', chat_id=owner(), parse_mode='HTML',
                    text=f"✏️ What was <b>₹{e['amt']:,.0f}</b> to {esc(who(e))} for? Just type it.",
                    reply_markup=json.dumps({'force_reply': True, 'input_field_placeholder': 'e.g. birthday gift, printouts'}))
            state['await_for'] = {'id': eid, 'ts': time.time()}
            mid = (r or {}).get('result', {}).get('message_id')
            if mid: remember_alert(mid, eid)
            else: save()
    api('answerCallbackQuery', callback_query_id=cb['id'])

MY_EMAIL = ''
def digest_messages(text, date_label):
    """Hacker News digest email (plain text) -> list of Telegram HTML messages."""
    t = text.replace('\r\n', '\n')
    items = re.findall(r'^(\d+)\. (.+?)\n\s+(\S+)\n\s*\n(.*?)\n\s*\n\s+(\d+) points? · (\d+) comments? · (\S+)', t, re.M | re.S)
    if not items:
        return [f'📰 <b>DAILY DIGEST</b>\n<blockquote expandable>{esc(t.strip()[:3800])}</blockquote>']
    head = f'📰 <b>HACKER NEWS</b>   <i>{date_label} · {len(items)} stories</i>'
    msgs, cur = [], head
    for n, title, url, summ, pts, com, hn in items:
        summ = re.sub(r'\s+', ' ', summ).strip()
        block = (f'\n\n<b>{n}. <a href="{esc(url, quote=True)}">{esc(title.strip())}</a></b>'
                 f'\n<blockquote expandable>{esc(summ)}</blockquote>'
                 f'\n▲ {int(pts):,} · <a href="{esc(hn, quote=True)}">💬 {int(com):,} comments</a>')
        if len(cur) + len(block) > 3900:
            msgs.append(cur); cur = block.lstrip('\n')
        else:
            cur += block
    msgs.append(cur)
    return msgs

def latest_digest(since_days=1):
    M = gmail()
    try:
        since = (dt.date.today() - dt.timedelta(days=since_days)).strftime('%d-%b-%Y')
        typ, d = M.search(None, f'(SINCE {since} FROM "{MY_EMAIL}" SUBJECT "{DIGEST_SUBJECT}")')
        ids = d[0].split()
        if not ids: return None
        typ, m = M.fetch(ids[-1], '(BODY.PEEK[])')
        msg = emaillib.message_from_bytes(m[0][1])
        part = next((p for p in msg.walk() if p.get_content_type() == 'text/plain'), None)
        if part is None:
            part = next((p for p in msg.walk() if p.get_content_type() == 'text/html'), msg)
            text = html.unescape(re.sub(r'<[^>]+>', '\n', part.get_payload(decode=True).decode(errors='ignore')))
        else:
            text = part.get_payload(decode=True).decode(errors='ignore')
        sent = emaillib.utils.parsedate_to_datetime(msg['Date']).astimezone()
        return {'id': msg['Message-ID'] or str(sent), 'sent': sent, 'text': text}
    finally:
        try: M.logout()
        except Exception: pass

def send_digest(dg):
    for i, part in enumerate(digest_messages(dg['text'], dg['sent'].strftime('%a %d %b'))):
        api('sendMessage', chat_id=owner(), text=part, parse_mode='HTML', disable_web_page_preview='true',
            disable_notification='true' if i else 'false', reply_markup=KEYBOARD)

def check_digest():
    dg = latest_digest()
    if not dg or dg['id'] in state.get('digest_seen', []):
        return
    state['digest_seen'] = state.get('digest_seen', [])[-30:] + [dg['id']]; save()
    if (dt.datetime.now().astimezone() - dg['sent']).total_seconds() < 20 * 3600:   # don't replay old ones
        send_digest(dg)

def axis_loop():
    if not state.get('axis_backfill'):
        try:
            log('backfilled', backfill_axis((dt.date.today().replace(day=1) - dt.timedelta(days=95)).replace(day=1).strftime('%d-%b-%Y')),
                'recategorized', recategorize())
            state['axis_backfill'] = 1; save()
        except Exception as e:
            log('backfill error', e)
    while True:
        try:
            if owner():
                if check_axis():
                    n = sum(1 for e in data['expenses'] if e.get('src') == 'axis' and e.get('dir') == 'out')
                    send(f'Connected to your Axis Bank alerts 💳 Imported {n} payments from this month. '
                         'New ones will show up here automatically. Send <code>expenses</code> to see the summary.')
        except Exception as e:
            log('axis error', e)
        try:
            if owner(): check_digest()
        except Exception as e:
            log('digest error', e)
        time.sleep(300)

# ---------------- free local AI (Ollama) for normal sentences ----------------
AI_PROMPT = '''You turn a user's message into ONE command for a personal assistant bot, or answer briefly.
Today is {today}. Commands (exact syntax):
today | tomorrow | week | next | day <date> | tasks | weather | notes | lists | undo
expenses [this week|last week|last month|<month name>|recent] [food|fun|travel|other]
add <title> <day> <time> [for <N>m|<N>h]      (NEW calendar event; time range ok: 12:30-4pm; no time = all day)
change <event words> to <new day/time/range>   (edit an EXISTING event; "it" = the last one touched)
rename <event words> to <new title>
cancel <event words>
received [today|yesterday|this week|this month] [name]   (money that came IN)
payments [today|yesterday|this week] [name]   (all UPI payments in and out; "paid <name>" = what I paid someone)
digest     (today's tech news / Hacker News digest)
laptop     (laptop battery / charging / temperature / RAM)
send me <file name words>     (find a file on the laptop and send it)
task <title> [<day>]    done <part of task name>
spent <amount> <category>
balance    (money in the bank)   balance <amount> (set it)
note <text> | list <name> <item, item> | list <name> | got <item>
Reply with JSON only: {{"command": "..."}} when a command fits; {{"calc": "<python arithmetic>"}} for any maths;
otherwise {{"reply": "short friendly answer"}}. Never do arithmetic in your head. Use the commands' exact words.
Examples:
"am I free friday evening?" -> {{"command": "day friday"}}
"what's on today" -> {{"command": "today"}}
"paid 120 for auto" -> {{"command": "spent 120 travel"}}
"put lunch with alex on saturday 1pm" -> {{"command": "add lunch with alex saturday 1pm"}}
"need to buy milk and bread" -> {{"command": "list groceries milk, bread"}}
"how much did I spend this month" -> {{"command": "expenses"}}
"how much money do I have" -> {{"command": "balance"}}
"my bank has 5000 now" -> {{"command": "balance 5000"}}
"how much have I spent on food" -> {{"command": "expenses food"}}
"what did I spend this week" -> {{"command": "expenses week"}}
"spending in november on travel" -> {{"command": "expenses november travel"}}
"will it rain tomorrow" -> {{"command": "weather"}}
"whats my next class" -> {{"command": "next"}}
"finished the DBMS assignment" -> {{"command": "done DBMS assignment"}}
"move gym to 7pm" -> {{"command": "change gym to 7pm"}}
"time it till 4 from 12:30" -> {{"command": "change it to 12:30-4pm"}}
"change the lunch timing from 12:30-1:30 to 12:30-4" -> {{"command": "change lunch to 12:30-4pm"}}
"push the dentist to next monday" -> {{"command": "change dentist to next monday"}}
"rename the event to lunch and escape room" -> {{"command": "rename it to lunch and escape room"}}
"call off the movie" -> {{"command": "cancel movie"}}
"is my laptop charging" -> {{"command": "laptop"}}
"did someone pay me today" -> {{"command": "received today"}}
"did sam send me money" -> {{"command": "received sam"}}
"what did I pay yesterday" -> {{"command": "paid yesterday"}}
"how much did I pay swiggy this month" -> {{"command": "paid swiggy this month"}}
"can you send me the dbms unit 3 pdf" -> {{"command": "send me dbms unit 3 pdf"}}
Only use add for a NEW event. If the message is about an event that already exists, use change/rename/cancel.
Upcoming events: {upcoming}
"what is 15% of 2400" -> {{"calc": "0.15*2400"}}
"split 1260 between 4 people" -> {{"calc": "1260/4"}}'''

import ast, operator as _op
_OPS = {ast.Add: _op.add, ast.Sub: _op.sub, ast.Mult: _op.mul, ast.Div: _op.truediv, ast.Pow: _op.pow,
        ast.Mod: _op.mod, ast.FloorDiv: _op.floordiv, ast.USub: _op.neg, ast.UAdd: _op.pos}
def calc(expr):
    """Safe arithmetic only (no names, no calls)."""
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)): return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            if isinstance(n.op, ast.Pow) and abs(ev(n.right)) > 100: raise ValueError('too big')
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS: return _OPS[type(n.op)](ev(n.operand))
        raise ValueError('not arithmetic')
    v = ev(ast.parse(expr.replace('×', '*').replace('^', '**'), mode='eval').body)
    return f'{v:,.2f}'.rstrip('0').rstrip('.')

ACTION_RE = r'^/?(add|task|spent|paid|change|move)\b'

def upcoming_titles():
    try:
        now = dt.datetime.now().astimezone()
        evs = [e for e in events(now - dt.timedelta(hours=6), now + dt.timedelta(days=7)) if not re.search(r'birthday', e[3], re.I)]
        return '; '.join(f'{e[3]} ({e[0]:%a %H:%M})' for e in evs[:12]) or 'none'
    except Exception:
        return 'unknown'

def ask_ai(text, sent=None):
    try:
        api('sendChatAction', chat_id=owner(), action='typing')
        body = json.dumps({'model': MODEL, 'stream': False, 'format': 'json', 'keep_alive': '90s',
                           'options': {'temperature': 0},
                           'messages': [{'role': 'system', 'content': AI_PROMPT.format(today=(sent or dt.datetime.now()).strftime('%A %d %B %Y, %H:%M'), upcoming=upcoming_titles())},
                                        {'role': 'user', 'content': text}]}).encode()
        req = urllib.request.Request(OLLAMA + '/api/chat', body, {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=90) as r:
            out = json.loads(json.load(r)['message']['content'])
    except Exception as e:
        log('ai unavailable', e)
        return "Didn't get that. Send <code>help</code> to see what I can do."
    if out.get('command'):
        cmd = out['command'].strip()
        # small-model slips: "task X done" means tick it off; don't invent "last month"
        cmd = re.sub(r'^task (.+?) (done|completed|finished|complete)$', r'done \1', cmd, flags=re.I)
        if 'last month' in cmd.lower() and 'last month' not in text.lower():
            cmd = re.sub(r'\s*last month', '', cmd, flags=re.I)
        out['command'] = cmd
        log('ai ->', cmd)
        global SENT_AT
        if sent and re.match(ACTION_RE, out['command'].strip(), re.I):
            SENT_AT = sent            # the AI's "tomorrow" means tomorrow from when you wrote it
        try:
            res = handle(out['command'])
            if res is None:                        # e.g. "weather tomorrow" -> "weather"
                res = handle(out['command'].split()[0])
        finally:
            SENT_AT = None
        return res if res is not None else "Didn't get that. Send <code>help</code> to see what I can do."
    if out.get('calc'):
        try:
            return f'🧮 <code>{esc(out["calc"])}</code> = <b>{calc(out["calc"])}</b>'
        except Exception:
            pass
    return '🤖 ' + esc(str(out.get('reply') or "Didn't get that. Send help to see what I can do."))

WHERE = os.path.join(os.environ.get('XDG_RUNTIME_DIR', '/tmp'), 'assistant-where.json')


def where_update(msg, quiet=False):
    """A location (or live-location update) he shared: Jarvis's maps start from here."""
    loc = msg['location']
    try:
        with open(WHERE) as f: w = json.load(f)
    except (OSError, ValueError): w = {}
    live = loc.get('live_period') or 0
    sent = msg.get('date', time.time())
    w['phone'] = {'lat': float(loc['latitude']), 'lon': float(loc['longitude']), 'acc': int(loc.get('horizontal_accuracy') or 0),
                  'at': time.time(), 'live_until': (sent + live) if live else 0}
    tmp = WHERE + '.tmp'
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f: json.dump(w, f)
    os.replace(tmp, WHERE)
    if not quiet:
        send('📍 Got your live location: the assistant will use it for maps and directions while you share it.' if live
             else '📍 Got it: the assistant will use this location for the next 30 minutes. Share your <b>live</b> location to keep it updated.')


def main():
    try:
        log('categories folded', migrate_cats())
    except Exception as e:
        log('migrate cats', e)
    try:
        fix_old_payments()
    except Exception as e:
        log('fix payments', e)
    api('setMyCommands', commands=[{'command': c, 'description': d} for c, d in [
        ('today', 'today'), ('expenses', 'spending this month'), ('help', 'what you can type')]])
    threading.Thread(target=background, daemon=True).start()
    threading.Thread(target=axis_loop, daemon=True).start()
    threading.Thread(target=heartbeat_loop, daemon=True).start()
    offset = state.get('offset', 0)
    log('running')
    while True:
        try:
            r = api('getUpdates', offset=offset, timeout=50, allowed_updates=['message', 'edited_message', 'callback_query'])
        except Exception as e:
            log('poll error', e); time.sleep(10); continue
        for u in r.get('result', []):
            offset = u['update_id'] + 1; state['offset'] = offset; save()
            if u.get('callback_query'):
                cb = u['callback_query']
                if cb.get('from', {}).get('id') == owner():
                    try:
                        on_callback(cb)
                    except Exception as e:
                        log('callback error', e)
                continue
            if u.get('edited_message'):        # live location updates arrive as edits
                em = u['edited_message']
                if em.get('location') and em.get('chat', {}).get('id') == owner(): where_update(em, quiet=True)
                continue
            msg = u.get('message') or {}
            chat, text = msg.get('chat', {}).get('id'), msg.get('text')
            if msg.get('location') and chat == owner():
                where_update(msg); continue
            if not chat:
                continue
            vm = msg.get('voice') or msg.get('video_note') or msg.get('audio')
            was_voice = bool(not text and vm)
            if not text and vm and chat == owner():
                try:
                    text = transcribe(vm)
                except Exception as e:
                    log('voice error', e); send(f"Couldn't understand that voice note ({esc(str(e))[:80]})."); continue
                if not text:
                    send("🎙 Didn't catch anything in that voice note."); continue
                api('sendMessage', chat_id=chat, text=f'🎙 <i>“{esc(text)}”</i>', parse_mode='HTML', reply_markup=json.dumps(KEYBOARD))
                text = text.strip().rstrip('.!?').strip()
            if not text:
                if chat == owner() and (msg.get('photo') or msg.get('document') or msg.get('video')):
                    try:
                        send(save_file(msg))
                    except Exception as e:
                        send(f'Couldn\'t save that: {esc(str(e))}')
                continue
            if owner() is None and msg.get('chat', {}).get('type') == 'private':
                open(OWNER_F, 'w').write(str(chat)); os.chmod(OWNER_F, 0o600)
                log('owner set')
            if chat != owner():
                api('sendMessage', chat_id=chat, text='This is a private bot.'); continue
            jt = for_jarvis(msg, text, was_voice)
            if jt:
                threading.Thread(target=ask_jarvis, args=(jt,), daemon=True).start(); continue
            fe = for_target(msg, text)
            if fe:
                send(set_for(fe, text)); continue
            global SENT_AT
            sent = dt.datetime.fromtimestamp(msg.get('date', time.time())).astimezone()
            late = (dt.datetime.now().astimezone() - sent).total_seconds() > 120
            # questions about "today"/"next" should use the real time; adds use when you sent it
            SENT_AT = sent if late and re.match(ACTION_RE, text.strip(), re.I) else None
            try:
                reply = handle(text)
                if reply is None:
                    reply = ask_ai(text, sent if late else None)
            except Exception as e:
                log('handle error', e)
                reply = ('Network hiccup, try that again in a moment.' if _is_blip(e)
                         else f'Something went wrong: {esc(str(e))}')
            finally:
                SENT_AT = None
            if late and isinstance(reply, str) and reply.startswith(("Didn't get that", '🤖 Didn')):
                log('skipping a late reply it could not understand:', text[:40]); reply = None
            if late and isinstance(reply, Pic):
                reply.caption = f'<i>↪ your {sent:%H:%M} message: “{esc(text[:60])}”</i>\n' + reply.caption
            elif late and reply:
                reply = f'<i>↪ your {sent:%H:%M} message: “{esc(text[:60])}”</i>\n' + reply
            if reply:
                send(reply)

if __name__ == '__main__':
    main()
