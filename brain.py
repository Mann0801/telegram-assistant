"""'Ask my life': a small local agent that answers questions by looking things up
across the calendar, payments, notes/tasks/reminders, laptop files and Gmail.

The local model (Ollama) gets read-only tools, decides which to call, and writes the answer.
Nothing here changes data; everything stays on the laptop."""
import datetime as dt, json, os, re, subprocess, time, urllib.request, zipfile, email, html
from email.header import decode_header, make_header

MODEL = 'qwen3:4b-instruct'
MAX_STEPS = 6
B = None          # the bot module, set by setup()


def setup(bot_module):
    global B
    B = bot_module


# ---------------- helpers ----------------
def _date(s, default):
    if not s:
        return default
    s = str(s).strip().lower()
    today = dt.date.today()
    if s == 'today': return today
    if s == 'yesterday': return today - dt.timedelta(days=1)
    if s == 'tomorrow': return today + dt.timedelta(days=1)
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        return default


def _words(q):
    return [w for w in re.findall(r'[a-z0-9]+', (q or '').lower()) if len(w) > 1 and w not in
            {'the', 'my', 'a', 'an', 'of', 'to', 'for', 'and', 'in', 'on', 'at', 'with', 'me', 'i'}]


def _match(text, words):
    t = text.lower()
    return not words or any(w in t for w in words)


def _day_start(d):
    return dt.datetime.combine(d, dt.time()).astimezone()


# ---------------- tools ----------------
def t_calendar(query='', start='', end=''):
    today = dt.date.today()
    if query and not start and not end:
        s, e = today - dt.timedelta(days=180), today + dt.timedelta(days=120)
    else:
        s = _date(start, today); e = _date(end, s + dt.timedelta(days=7))
    if e <= s: e = s + dt.timedelta(days=1)
    words = _words(query)
    evs = [x for x in B.events(_day_start(s), _day_start(e) + dt.timedelta(days=1)) if _match(x[3] + ' ' + x[4], words)]
    if not evs and words and (start or end):
        wide = t_calendar(query)               # nothing in that range: search all history instead
        return wide if wide.startswith('No events') else f'(none between {s} and {e}; searched all) ' + wide
    if not evs:
        return f'No events{" matching " + repr(query) if query else ""} between {s} and {e}.'
    lines = []
    for st, en, allday, title, loc in evs[:30]:
        when = f'{st:%a %d %b %Y}' + ('' if allday else f' {st:%H:%M}-{en:%H:%M}')
        lines.append(f'{when} | {title}' + (f' @ {loc}' if loc else '') + (' (past)' if en.date() < today else ''))
    more = f'\n(+{len(evs) - 30} more)' if len(evs) > 30 else ''
    return f'{len(evs)} event(s), today is {today}:\n' + '\n'.join(lines) + more


def t_payments(query='', start='', end='', direction='', category=''):
    res = _payments(query, start, end, direction, category)
    if res is None and category:              # the model often adds a wrong category; retry without it
        res = _payments(query, start, end, direction, '')
        if res: res = f'(nothing in category {category!r}; showing all categories)\n' + res
    if res is None and query and (start or end):   # nothing in that period: say when it last happened
        res = _payments(query, '', '', direction, '')
        if res: res = f'(nothing matching {query!r} between {start or "the start"} and {end or "today"}; all-time matches below)\n' + res
    if res is None and query:
        res = _payments('', start, end, direction, category)
        if res: res = f'(no payee matched {query!r}; showing all payments in the period)\n' + res
    return res or 'No payments in that period.'


def _payments(query='', start='', end='', direction='', category=''):
    today = dt.date.today()
    s = _date(start, dt.date(2000, 1, 1)); e = _date(end, today)
    words = _words(query); cat = (category or '').lower().strip()
    word_cats = {B.category(w) for w in words} - {None, 'other'}   # "turf" -> sports, "swiggy" -> food
    d = (direction or '').lower()
    d = 'in' if d.startswith(('in', 'rec')) else 'out' if d.startswith(('out', 'paid', 'spent', 'sent')) else ''
    rows, by_cat = [], []
    for x in B.data['expenses']:
        try:
            xd = dt.date.fromisoformat(x['date'])
        except Exception:
            continue
        if not (s <= xd <= e): continue
        if d and x.get('dir', 'out') != d: continue
        if cat and x.get('cat', '') != cat: continue
        name = B.who(x)
        if _match(f"{name} {x.get('merchant', '')} {x.get('note', '')} {x.get('cat', '')}", words):
            rows.append((x, name))
        elif x.get('cat') in word_cats:
            by_cat.append((x, name))
    if not rows and by_cat:                     # no payee named like that: use the category ("turf" -> sports)
        rows = by_cat
    if not rows:
        return None
    out_t = sum(x['amt'] for x, _ in rows if x.get('dir', 'out') == 'out')
    in_t = sum(x['amt'] for x, _ in rows if x.get('dir') == 'in')
    first = min(x['date'] for x, _ in rows)
    head = f'{len(rows)} payment(s) from {first} to {max(x["date"] for x, _ in rows)}: spent ₹{out_t:,.0f}, received ₹{in_t:,.0f}. Newest first:'
    by = {}
    for x, name in rows:
        k = (name, x.get('dir', 'out')); c = by.setdefault(k, [0, 0, '']); c[0] += x['amt']; c[1] += 1; c[2] = max(c[2], x['date'])
    tops = sorted(by.items(), key=lambda kv: -kv[1][0])[:10]
    head += '\nTotals by payee: ' + '; '.join(f"{'from ' if d == 'in' else ''}{n} ₹{v[0]:,.0f} ({v[1]}x, last {v[2]})" for (n, d), v in tops)
    head += '\nPayments:'
    lines = [f"{x['date']} {x.get('time', '')} {'+' if x.get('dir') == 'in' else '-'}₹{x['amt']:,.0f} {name}{' [' + x['merchant'].strip().title() + ']' if x.get('merchant') and x['merchant'].strip().lower() != name.lower() else ''} ({x.get('cat', '')})"
             for x, name in sorted(rows, key=lambda r: (r[0]['date'], r[0].get('time', '')), reverse=True)[:25]]
    return head + '\n' + '\n'.join(lines) + (f'\n(+{len(rows) - 25} older)' if len(rows) > 25 else '')


def t_notes(query=''):
    words = _words(query); out = []
    for n in B.data.get('notes', []):
        txt = n.get('text', n) if isinstance(n, dict) else n
        if _match(str(txt), words): out.append(f'note: {txt}')
    for name, items in (B.data.get('lists') or {}).items() if isinstance(B.data.get('lists'), dict) else []:
        if _match(name + ' ' + ' '.join(items), words): out.append(f'list {name}: ' + ', '.join(items))
    for r in B.data.get('reminders', []):
        txt = r.get('text', '') if isinstance(r, dict) else str(r)
        if _match(txt, words):
            when = r.get('ts') if isinstance(r, dict) else ''
            if isinstance(when, (int, float)): when = dt.datetime.fromtimestamp(when).strftime('%a %d %b %H:%M')
            out.append(f'reminder {when}: {txt}')
    try:
        for due, title in B.tasks():
            if _match(title, words): out.append(f'task: {title}' + (f' (due {due})' if due else ''))
    except Exception:
        pass
    return '\n'.join(out[:40]) if out else 'Nothing matching in notes, lists, reminders or tasks.'


def t_find_files(query):
    hits = B.find_files(query, limit=6)
    if not hits:
        return 'No files found. Try fewer or different words from the file name or folder.'
    return '\n'.join(f'~/{os.path.relpath(f, B.HOME)}  ({B.human(sz)}, modified {dt.date.fromtimestamp(os.path.getmtime(f))})'
                     for _, f, sz in hits)


def _extract(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.pdf':
        return subprocess.run(['pdftotext', '-q', path, '-'], capture_output=True, text=True, timeout=30).stdout
    if ext in ('.docx', '.pptx', '.odt', '.odp'):
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if re.match(r'(word/document|ppt/slides/slide\d+|content)\.xml$', n)]
            names.sort(key=lambda n: int(re.sub(r'\D', '', n) or 0))
            xml = ' \n'.join(z.read(n).decode('utf8', 'ignore') for n in names)
        xml = re.sub(r'</(w:p|a:p|text:p)>', '\n', xml)
        return html.unescape(re.sub(r'<[^>]+>', '', xml))
    if ext in ('.txt', '.md', '.csv', '.py', '.c', '.cpp', '.java', '.js', '.sql', '.json', '.html', '.tex'):
        with open(path, errors='ignore') as f:
            return f.read(400_000)
    return ''


def t_read_file(path, query=''):
    p = os.path.expanduser(path.strip())
    if not p.startswith('/'): p = os.path.join(B.HOME, p)
    p = os.path.realpath(p)
    if p not in set(B.file_index()) or B.SECRET_RE.search(os.path.relpath(p, B.HOME)):
        return 'Not allowed or not found. Use find_files first and pass the exact path it returned.'
    try:
        text = _extract(p)
    except Exception as e:
        return f'Could not read it: {e}'
    text = re.sub(r'[ \t]+', ' ', re.sub(r'\n{3,}', '\n\n', text or '')).strip()
    if not text:
        return 'This file has no readable text (scanned PDF, image or unsupported type).'
    words = _words(query)
    if words and len(text) > 6000:                  # big file: keep the parts about the question
        paras = [p_ for p_ in re.split(r'\n\s*\n', text) if p_.strip()]
        scored = sorted(range(len(paras)), key=lambda i: -sum(paras[i].lower().count(w) for w in words))
        keep = sorted(scored[:14]); text = '\n\n'.join(paras[i] for i in keep)
    return text[:6000] + ('\n…(truncated)' if len(text) > 6000 else '')


def t_email(query, days=60):
    try:
        days = max(1, min(int(days or 60), 365))
    except (TypeError, ValueError):
        days = 60
    raw = re.sub(r'["\\]', ' ', query or '').strip()
    M = B.gmail()
    try:
        typ, d = M.search(None, 'X-GM-RAW', f'"{raw} newer_than:{days}d"')
        ids = d[0].split()[-6:][::-1]
        out = []
        for i in ids:
            typ, m = M.fetch(i, '(BODY.PEEK[])')
            msg = email.message_from_bytes(m[0][1])
            subj = str(make_header(decode_header(msg['Subject'] or '')))
            frm = str(make_header(decode_header(msg['From'] or '')))
            body = ''
            for part in msg.walk():
                if part.get_content_type() in ('text/plain', 'text/html') and not part.get_filename():
                    t = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf8', 'ignore')
                    if part.get_content_type() == 'text/html':
                        t = html.unescape(re.sub(r'<[^>]+>', ' ', re.sub(r'(?is)<(style|script).*?</\1>', '', t)))
                    body = re.sub(r'\s+', ' ', t).strip()
                    if part.get_content_type() == 'text/plain': break
            out.append(f'[{(msg["Date"] or "")[:22]}] From: {frm[:60]} | Subject: {subj[:120]}\n  {body[:500]}')
        return '\n'.join(out) if out else f'No emails matching {query!r} in the last {days} days.'
    finally:
        try: M.logout()
        except Exception: pass


TOOLS = {
    'calendar': (t_calendar, 'Search calendar events (past and future). With only a query it searches the last 6 months and next 4. Use for "when did I last…", "when is…", schedules, birthdays.',
                 {'query': 'words in the event title/place (optional)', 'start': 'YYYY-MM-DD (optional)', 'end': 'YYYY-MM-DD (optional)'}),
    'payments': (t_payments, 'Search UPI/bank payments and cash expenses (Sep 2026 onwards). Returns totals, totals per payee, and rows. Use for spending, who paid me, how much at a place, and when I last went somewhere (a payment there = a visit). Several names allowed in query, e.g. "swiggy zomato".',
                 {'query': 'person/shop/category words (optional)', 'start': 'YYYY-MM-DD (optional)', 'end': 'YYYY-MM-DD (optional)',
                  'direction': '"out" = I paid, "in" = I received (optional)', 'category': 'food|groceries|travel|shopping|fun|sports|bills|study|people|other (optional)'}),
    'notes': (t_notes, 'Search my saved notes, shopping lists, reminders and to-do tasks.', {'query': 'words (optional; empty = everything)'}),
    'find_files': (t_find_files, 'Find files on the laptop by words in their name or folder (e.g. "dbms unit 3", "resume pdf").', {'query': 'file/folder name words'}),
    'read_file': (t_read_file, 'Read the text of a file found with find_files (pdf, docx, pptx, txt, md, code).',
                  {'path': 'exact path from find_files', 'query': 'what you are looking for in it (optional, helps with big files)'}),
    'email': (t_email, 'Search my Gmail (Gmail search syntax works, e.g. from:amazon, subject:exam). Returns the newest 6 matches with a snippet.',
              {'query': 'search words', 'days': 'how far back, default 60'}),
}
REQUIRED = {'find_files': ['query'], 'read_file': ['path'], 'email': ['query']}

TOOL_SPECS = [{'type': 'function', 'function': {
    'name': n, 'description': d,
    'parameters': {'type': 'object', 'properties': {k: {'type': 'string', 'description': v} for k, v in props.items()},
                   'required': REQUIRED.get(n, [])}}} for n, (_, d, props) in TOOLS.items()]

SYSTEM = '''You are the owner's personal assistant inside their Telegram bot, running on their laptop.
Now: {now}. Timezone: India (IST). Currency: ₹.
Answer the question by calling tools to look things up; never guess facts about their life.
- Use several tools if the question mixes things (e.g. calendar + payments).
- "When did I last…" questions: search WITHOUT start/end so all history is checked.
- Dates: convert "last week", "this month", "yesterday" into YYYY-MM-DD yourself.
- For a document's content: find_files, then read_file with the best path.
- "What's on / what events" questions: call calendar with start/end and NO query.
- Always put the person/shop/place name in the payments query. A payment at a place also shows when they were there.
- Copy totals from the tool output; never estimate or "infer" amounts.
- Only pass category/direction filters to payments when the question clearly asks for them.
- If a tool finds nothing, try once more with simpler words, then say you couldn't find it.
Final answer: short and direct (1-6 lines), plain text, no markdown headings or tables. Use "•" for lists.
Give exact dates, times and ₹ amounts from the tool results. Do not mention the tools.'''


def _chat(messages):
    body = json.dumps({'model': MODEL, 'stream': False, 'keep_alive': '10m', 'messages': messages, 'tools': TOOL_SPECS,
                       'options': {'temperature': 0.1, 'num_ctx': 12288}}).encode()
    req = urllib.request.Request(B.OLLAMA + '/api/chat', body, {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.load(r)['message']


LABEL = {'calendar': '📅 calendar', 'payments': '💸 payments', 'notes': '📝 notes', 'find_files': '📁 files',
         'read_file': '📄 file', 'email': '✉️ email'}


def ask(question, sent=None, typing=None):
    """Returns (answer_text, sources_used)."""
    now = (sent or dt.datetime.now()).strftime('%A %d %B %Y, %H:%M')
    msgs = [{'role': 'system', 'content': SYSTEM.format(now=now)}, {'role': 'user', 'content': question}]
    used = []
    for step in range(MAX_STEPS + 1):
        if typing: typing()
        if step == MAX_STEPS:
            msgs.append({'role': 'user', 'content': 'Answer now with what you found.'})
        m = _chat(msgs)
        calls = m.get('tool_calls') or []
        if not calls or step == MAX_STEPS:
            return (m.get('content') or '').strip(), used
        msgs.append(m)
        for c in calls[:4]:
            fn = c.get('function', {}); name = fn.get('name'); args = fn.get('arguments') or {}
            if isinstance(args, str):
                try: args = json.loads(args)
                except ValueError: args = {}
            if name not in TOOLS:
                res = f'Unknown tool {name}.'
            else:
                f, _, props = TOOLS[name]
                args = {k: v for k, v in args.items() if k in props}
                t0 = time.time()
                try:
                    res = f(**args)
                except Exception as e:
                    res = f'Error: {e}'
                B.log('brain', name, json.dumps(args, ensure_ascii=False)[:120], f'{time.time() - t0:.1f}s')
                if LABEL.get(name) and LABEL[name] not in used: used.append(LABEL[name])
            msgs.append({'role': 'tool', 'content': str(res)[:7000], 'tool_name': name})
    return '', used
