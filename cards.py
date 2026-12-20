"""Render bot replies as modern picture cards (PNG bytes).

A card spec is a dict:
  {'icon': 'calendar', 'title': 'Today', 'sub': 'Sun 20 Dec', 'accent': GREEN,
   'blocks': [block, ...], 'foot': 'small text'}
Blocks:
  {'t': 'hero', 'big': '25°', 'small': 'partly cloudy', 'icon': 'sunny'}
  {'t': 'head', 'text': 'Monday 21 Dec', 'note': 'free'}
  {'t': 'event', 'time': '12:30', 'end': '16:00', 'title': '…', 'meta': 'place', 'state': 'past|next|normal|allday'}
  {'t': 'task', 'title': '…', 'badge': 'overdue', 'level': 'red|yellow|none'}
  {'t': 'bar', 'label': 'food', 'frac': 0.7, 'value': '₹3,240'}
  {'t': 'row', 'label': 'Swiggy', 'value': '₹1,200'}
  {'t': 'tiles', 'items': [('battery', '80%', 'plugged in'), ...]}
  {'t': 'text', 'text': '…', 'dim': True}
  {'t': 'gap'}
"""
import io, os, re
from PIL import Image, ImageDraw, ImageFont

S = 2                                   # render at 2x for sharp text on phones
W = 540 * S
PAD = 28 * S
BG, PANEL, LINE = (24, 24, 24), (36, 36, 36), (52, 52, 52)
TEXT, DIM, FAINT = (236, 236, 236), (150, 150, 150), (95, 95, 95)
GREEN, RED, YELLOW, BLUE = (143, 209, 143), (232, 120, 120), (230, 196, 110), (130, 180, 235)

SANS = '/usr/share/fonts/adwaita-sans-fonts/AdwaitaSans-Regular.ttf'
SANS_I = '/usr/share/fonts/adwaita-sans-fonts/AdwaitaSans-Italic.ttf'
ICONS = os.path.expanduser(os.environ.get('CARD_ICON_FONT', '~/.local/share/fonts/JetBrainsMonoNerd/JetBrainsMonoNerdFont-Regular.ttf'))
EMOJI_MONO = '/usr/share/fonts/google-noto-emoji-fonts/NotoEmoji-Regular.ttf'

GLYPH = {'calendar': '\U000F00ED', 'today': '\U000F00F6', 'week': '\U000F0A33', 'clock': '\U000F0150',
         'pin': '\U000F07D9', 'check': '\U000F0135', 'cash': '\U000F0114', 'partly': '\U000F0595',
         'sunny': '\U000F0599', 'cloudy': '\U000F0590', 'rainy': '\U000F0597', 'pouring': '\U000F0596',
         'storm': '\U000F0593', 'fog': '\U000F0591', 'night': '\U000F0594', 'laptop': '\U000F0322',
         'battery': '\U000F0079', 'charging': '\U000F0084', 'therm': '\U000F050F', 'memory': '\U000F035B',
         'chip': '\U000F061A', 'lock': '\U000F033E', 'unlock': '\U000F033F', 'timer': '\U000F051B',
         'next': '\U000F04AD', 'alert': '\U000F0028', 'water': '\U000F058C', 'store': '\U000F04DC',
         'plug': '\U000F06A5', 'disk': '\U000F02CA', 'wifi': '\U000F05A9', 'bell': '\U000F009A', 'sun': '\U000F05A8',
         'up': '\U000F0535', 'down': '\U000F0533', 'cart': '\U000F0110', 'wallet': '\U000F0584', 'fire': '\U000F0238',
         'receipt': '\U000F0449', 'tag': '\U000F04F9', 'in': '\U000F0045'}

_fc = {}
def font(size, weight='Regular', italic=False, icons=False):
    key = (size, weight, italic, icons)
    if key not in _fc:
        if icons:
            f = ImageFont.truetype(ICONS, size * S)
        else:
            f = ImageFont.truetype(SANS_I if italic else SANS, size * S)
            try:
                f.set_variation_by_name(weight)
            except Exception:
                pass
        _fc[key] = f
    return _fc[key]

EMOJI_RE = re.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]+')
_emoji_font = None
def _emoji_img(ch, px, color=(200, 200, 200)):
    global _emoji_font
    try:
        if _emoji_font is None:
            _emoji_font = ImageFont.truetype(EMOJI_MONO, 109)
        im = Image.new('RGBA', (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(im).text((8, 8), ch, font=_emoji_font, fill=color)
        bb = im.getbbox()
        if not bb: return None
        im = im.crop(bb); r = px / max(im.size)
        return im.resize((max(1, int(im.width * r)), max(1, int(im.height * r))), Image.LANCZOS)
    except Exception:
        return None

class Canvas:
    def __init__(self, accent):
        self.im = Image.new('RGB', (W, 6000 * S // 2), BG)
        self.d = ImageDraw.Draw(self.im)
        self.y = PAD
        self.accent = accent

    def width(self, text, f):
        return self.d.textlength(EMOJI_RE.sub('  ', text), font=f)

    def text(self, x, y, text, f, fill, strike=False):
        """Draw text with colour emoji; returns end x."""
        size = f.size
        for part in re.split('(' + EMOJI_RE.pattern + ')', text):
            if not part: continue
            if EMOJI_RE.fullmatch(part):
                for ch in re.findall(r'[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF](?:\uFE0F|\u200D[\U0001F000-\U0001FAFF\u2600-\u27BF])*', part):
                    em = _emoji_img(ch, int(size * 0.95), fill)
                    if em:
                        self.im.paste(em, (int(x), int(y + size * 0.12)), em); x += em.width + size * 0.12
                continue
            self.d.text((x, y), part, font=f, fill=fill)
            w = self.d.textlength(part, font=f)
            if strike:
                ly = y + size * 0.62
                self.d.line((x, ly, x + w, ly), fill=fill, width=max(2, S))
            x += w
        return x

    def fit(self, text, f, maxw, lines=2):
        """Wrap into at most `lines` lines, ellipsis on the last."""
        words, out, cur = text.split(), [], ''
        for w in words:
            t = (cur + ' ' + w).strip()
            if self.width(t, f) <= maxw:
                cur = t
            else:
                if cur: out.append(cur)
                cur = w
                if len(out) == lines: break
        if cur and len(out) < lines: out.append(cur)
        if len(out) == lines and ' '.join(out) != ' '.join(words):
            last = out[-1]
            while last and self.width(last + '…', f) > maxw: last = last[:-1]
            out[-1] = last.rstrip() + '…'
        return out or ['']

def _panel(c, y0, y1):
    c.d.rounded_rectangle((PAD, y0, W - PAD, y1), radius=18 * S, fill=PANEL)

def render(spec):
    accent = spec.get('accent', GREEN)
    c = Canvas(accent)
    # ---- header ----
    ic = GLYPH.get(spec.get('icon', ''), '')
    x = PAD
    if ic:
        r = 22 * S
        c.d.ellipse((x, c.y, x + 2 * r, c.y + 2 * r), fill=tuple(int(v * 0.22) + 20 for v in accent))
        fi = font(22, icons=True); w = c.d.textlength(ic, font=fi)
        c.d.text((x + r - w / 2, c.y + r - fi.size * 0.62), ic, font=fi, fill=accent)
        x += 2 * r + 14 * S
    c.text(x, c.y + 1 * S, spec.get('title', ''), font(23, 'Bold'), TEXT)
    if spec.get('sub'):
        c.text(x, c.y + 28 * S, spec['sub'], font(14), DIM)
    c.y += 44 * S + 18 * S

    blocks = spec.get('blocks', [])
    # group consecutive list-like blocks into one rounded panel
    i = 0
    while i < len(blocks):
        b = blocks[i]
        if b['t'] in ('hero', 'tiles', 'gap', 'text_out'):
            _draw_block(c, b, standalone=True); i += 1; continue
        j = i
        while j < len(blocks) and blocks[j]['t'] not in ('hero', 'tiles', 'gap', 'text_out'):
            j += 1
        group = blocks[i:j]
        y0 = c.y; snap = c.im.crop((0, y0, W, min(c.im.height, y0 + 3000 * S)))
        for rnd in (0, 1):                      # pass 0 measures, pass 1 draws on the panel
            c.y = y0 + 14 * S
            if rnd: _panel(c, y0, y1)
            for k, g in enumerate(group):
                _draw_block(c, g, first=(k == 0), last=(k == len(group) - 1))
            if not rnd:
                y1 = c.y + 6 * S; c.im.paste(snap, (0, y0))
        c.y = y1 + 14 * S
        i = j
    if spec.get('foot'):
        for line in c.fit(spec['foot'], font(13, italic=True), W - 2 * PAD, 3):
            c.text(PAD + 4 * S, c.y, line, font(13, italic=True), DIM); c.y += 19 * S
        c.y += 4 * S
    c.y += PAD - 10 * S
    out = c.im.crop((0, 0, W, int(c.y)))
    buf = io.BytesIO(); out.save(buf, 'PNG', optimize=True)
    return buf.getvalue()

def _draw_block(c, b, standalone=False, first=False, last=False):
    L, R = PAD + 18 * S, W - PAD - 18 * S
    t = b['t']
    if t == 'gap':
        c.y += 8 * S; return
    if t == 'hero':
        x = PAD + 4 * S
        if b.get('icon') in GLYPH:
            fi = font(54, icons=True); c.d.text((x, c.y - 6 * S), GLYPH[b['icon']], font=fi, fill=c.accent)
            x += c.d.textlength(GLYPH[b['icon']], font=fi) + 18 * S
        c.text(x, c.y - 4 * S, b['big'], font(46, 'Bold'), TEXT)
        if b.get('small'):
            bx = x + c.width(b['big'], font(46, 'Bold')) + 14 * S
            lines = c.fit(b['small'], font(16), W - PAD - bx, 2)
            for k, ln in enumerate(lines):
                c.text(bx, c.y + 8 * S + k * 22 * S, ln, font(16), DIM)
        if b.get('sub'):
            c.text(PAD + 4 * S, c.y + 62 * S, b['sub'], font(15), DIM); c.y += 24 * S
        c.y += 70 * S; return
    if t == 'tiles':
        items = b['items']; cols = 2; gap = 12 * S
        tw = (W - 2 * PAD - gap) / cols; th = 78 * S
        for k, (ic, val, lab) in enumerate(items):
            col, row = k % cols, k // cols
            x0 = PAD + col * (tw + gap); y0 = c.y + row * (th + gap)
            c.d.rounded_rectangle((x0, y0, x0 + tw, y0 + th), radius=16 * S, fill=PANEL)
            c.d.text((x0 + 16 * S, y0 + 14 * S), GLYPH.get(ic, ''), font=font(18, icons=True), fill=c.accent)
            c.text(x0 + 16 * S, y0 + 38 * S, val, font(20, 'Bold'), TEXT)
            c.text(x0 + 46 * S, y0 + 13 * S, lab, font(13), DIM)
        rows = (len(items) + cols - 1) // cols
        c.y += rows * th + (rows - 1) * gap + 14 * S; return
    if t == 'text_out':
        for ln in c.fit(b['text'], font(15), W - 2 * PAD, 4):
            c.text(PAD + 4 * S, c.y, ln, font(15), DIM if b.get('dim') else TEXT); c.y += 22 * S
        c.y += 6 * S; return
    if not first and t in ('event', 'task', 'row') and not b.get('nosep'):
        c.d.line((L, c.y, R, c.y), fill=LINE, width=max(1, S)); c.y += 1 * S
    if t == 'head':
        c.y += 6 * S
        c.text(L, c.y, b['text'], font(13, 'Bold'), c.accent if b.get('hl') else DIM)
        if b.get('note'):
            c.text(R - c.width(b['note'], font(13, italic=True)), c.y, b['note'], font(13, italic=True), FAINT)
        c.y += 24 * S; return
    if t == 'text':
        for ln in c.fit(b['text'], font(16, italic=b.get('dim', False)), R - L, 4):
            c.text(L, c.y + 8 * S, ln, font(16, italic=b.get('dim', False)), DIM if b.get('dim') else TEXT); c.y += 23 * S
        c.y += 12 * S; return
    if t == 'event':
        st = b.get('state', 'normal'); top = c.y + 12 * S
        tf = font(16, 'SemiBold' if st == 'next' else 'Regular')
        col = FAINT if st == 'past' else TEXT
        if st == 'next':
            c.d.rounded_rectangle((PAD + 6 * S, top + 2 * S, PAD + 10 * S, top + 40 * S), radius=2 * S, fill=c.accent)
        if st == 'allday':
            c.d.rounded_rectangle((L, top + 1 * S, L + 62 * S, top + 23 * S), radius=11 * S, fill=LINE)
            c.text(L + 9 * S, top + 3 * S, 'all day', font(12, 'Medium'), DIM)
        else:
            c.text(L, top, b['time'], font(16, 'SemiBold'), b.get('tcolor') or (c.accent if st == 'next' else (FAINT if st == 'past' else TEXT)))
            if b.get('end'):
                c.text(L, top + 21 * S, b['end'], font(12), FAINT if st == 'past' else DIM)
        tx = L + (122 * S if b.get('tcolor') else 76 * S)
        lines = c.fit(b['title'], tf, R - tx, 2)
        for k, ln in enumerate(lines):
            c.text(tx, top + k * 22 * S, ln, tf, col, strike=(st == 'past'))
        hh = max(len(lines) * 22 * S, 40 * S if b.get('end') else 22 * S)
        if b.get('meta') and st != 'past':
            c.d.text((tx, top + hh + 1 * S), GLYPH['pin'], font=font(12, icons=True), fill=DIM)
            c.text(tx + 16 * S, top + hh, c.fit(b['meta'], font(13), R - tx - 16 * S, 1)[0], font(13), DIM)
            hh += 20 * S
        if b.get('right'):
            c.text(R - c.width(b['right'], font(12, 'Medium')), top + 2 * S, b['right'], font(12, 'Medium'), DIM if b.get('tcolor') else c.accent)
        c.y = top + hh + 12 * S; return
    if t == 'task':
        top = c.y + 13 * S
        colr = {'red': RED, 'yellow': YELLOW}.get(b.get('level'), FAINT)
        c.d.ellipse((L, top + 4 * S, L + 14 * S, top + 18 * S), outline=colr, width=2 * S)
        badge = b.get('badge', '')
        bw = c.width(badge, font(12, 'Medium')) + 18 * S if badge else 0
        lines = c.fit(b['title'], font(16), R - L - 26 * S - bw - 8 * S, 2)
        for k, ln in enumerate(lines):
            c.text(L + 26 * S, top + k * 22 * S, ln, font(16), TEXT)
        if badge:
            bg = tuple(int(v * 0.25) + 26 for v in colr) if b.get('level') in ('red', 'yellow') else LINE
            c.d.rounded_rectangle((R - bw, top, R, top + 22 * S), radius=11 * S, fill=bg)
            c.text(R - bw + 9 * S, top + 2 * S, badge, font(12, 'Medium'), colr if b.get('level') in ('red', 'yellow') else DIM)
        c.y = top + len(lines) * 22 * S + 12 * S; return
    if t == 'bar':
        top = c.y + 10 * S
        c.text(L, top, b['label'], font(15), TEXT)
        c.text(R - c.width(b['value'], font(15, 'SemiBold')), top, b['value'], font(15, 'SemiBold'), TEXT)
        by = top + 26 * S
        c.d.rounded_rectangle((L, by, R, by + 8 * S), radius=4 * S, fill=LINE)
        c.d.rounded_rectangle((L, by, L + max(8 * S, (R - L) * b['frac']), by + 8 * S), radius=4 * S, fill=b.get('color', c.accent))
        c.y = by + 8 * S + 10 * S; return
    if t == 'cols':
        vals = b['vals']; n = len(vals); top = c.y + 14 * S; h = 74 * S
        mx = max([v for v in vals if v] or [1]); gap = 3 * S if n > 14 else 8 * S
        bw = (R - L - gap * (n - 1)) / n
        for k, v in enumerate(vals):
            x0 = L + k * (bw + gap)
            if v is None:
                c.d.rounded_rectangle((x0, top + h - 3 * S, x0 + bw, top + h), radius=1 * S, fill=LINE); continue
            bh = max(3 * S, h * v / mx) if v else 3 * S
            col = c.accent if k == b.get('hl') else (FAINT if not v else tuple(int(x * 0.55) + 20 for x in c.accent))
            c.d.rounded_rectangle((x0, top + h - bh, x0 + bw, top + h), radius=min(3 * S, bw / 2), fill=col)
        for k, lab in (b.get('labels') or {}).items():
            x0 = L + k * (bw + gap) + bw / 2; w = c.width(lab, font(11))
            c.text(min(max(L, x0 - w / 2), R - w), top + h + 6 * S, lab, font(11), DIM)
        if b.get('note'):
            c.text(R - c.width(b['note'], font(11, italic=True)), c.y + 2 * S, b['note'], font(11, italic=True), FAINT)
        c.y = top + h + 26 * S; return
    if t == 'row':
        top = c.y + 11 * S
        vf = font(15, 'SemiBold'); vw = c.width(b['value'], vf)
        lw = R - L - vw - 16 * S
        if b.get('note'):
            nw = c.width(b['note'], font(13)); c.text(R - vw - 14 * S - nw, top + 2 * S, b['note'], font(13), FAINT); lw -= nw + 14 * S
        c.text(L, top, c.fit(b['label'], font(15), lw, 1)[0], font(15), TEXT)
        c.text(R - vw, top, b['value'], vf, b.get('color', TEXT))
        c.y = top + 22 * S + 10 * S; return
