"""Grafici SVG generati lato server: identici in dashboard e PDF (WeasyPrint non esegue JavaScript).

Regole: un solo asse Y per grafico, segni sottili, griglia leggera, etichette selettive,
tooltip nativo (<title>) su ogni punto/barra, palette categoriale validata in ordine fisso.
"""
from __future__ import annotations

from datetime import date
from html import escape

SERIES = ["#6c3cf0", "#d63ec4", "#00a888", "#f2a600", "#257de0"]
PREV = "#b9b3cc"
GRID = "#e6e6e6"
TEXT = "#1d1a2e"
TEXT2 = "#6b6880"


def fmt_num(v: float | None, nd: int = 0) -> str:
    if v is None:
        return "n/d"
    if abs(v) >= 1_000_000:
        return f"{v / 1_000_000:.1f} Mln".replace(".", ",")
    if abs(v) >= 10_000:
        return f"{v / 1000:.1f}k".replace(".", ",")
    s = f"{v:,.{nd}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    import math
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


def _date_label(s: str) -> str:
    try:
        d = date.fromisoformat(s)
        return f"{d.day}/{d.month}"
    except ValueError:
        return s


def line_chart(labels: list[str], series: list[tuple[str, list[float | None]]], *, width: int = 640, height: int = 220,
               title: str = "", unit: str = "", prev_series: tuple[str, list[float | None]] | None = None,
               zero_base: bool = True) -> str:
    """Grafico a linee. `series` = [(nome, valori)]. `prev_series` = periodo precedente (grigio tratteggiato)."""
    pad_l, pad_r, pad_t, pad_b = 48, 16, 28 if title else 12, 28
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    all_vals = [v for _, vals in series for v in vals if v is not None]
    if prev_series:
        all_vals += [v for v in prev_series[1] if v is not None]
    if not labels or not all_vals:
        return _empty(width, height, title)
    if zero_base:
        vmin, vmax = min(0, min(all_vals)), _nice_max(max(all_vals))
    else:  # es. follower totali: partire da zero appiattirebbe la curva
        lo, hi = min(all_vals), max(all_vals)
        span = max(hi - lo, abs(hi) * 0.01, 1)
        vmin, vmax = lo - span * 0.15, hi + span * 0.15
    n = len(labels)

    def x(i):
        return pad_l + (w * i / (n - 1) if n > 1 else w / 2)

    def y(v):
        return pad_t + h - (v - vmin) / (vmax - vmin or 1) * h

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
           f'aria-label="{escape(title)}" font-family="DM Sans, Inter, Helvetica, Arial, sans-serif" class="chart">']
    if title:
        out.append(f'<text x="{pad_l}" y="16" font-size="12" font-weight="600" fill="{TEXT}">{escape(title)}</text>')
    for k in range(5):
        gv = vmin + (vmax - vmin) * k / 4
        gy = y(gv)
        out.append(f'<line x1="{pad_l}" x2="{pad_l + w}" y1="{gy:.1f}" y2="{gy:.1f}" stroke="{GRID}" stroke-width="1"/>')
        out.append(f'<text x="{pad_l - 6}" y="{gy + 3:.1f}" font-size="10" text-anchor="end" fill="{TEXT2}">{fmt_num(gv)}</text>')
    step = max(1, n // 7)
    for i in range(0, n, step):
        out.append(f'<text x="{x(i):.1f}" y="{height - 8}" font-size="10" text-anchor="middle" fill="{TEXT2}">{escape(_date_label(labels[i]))}</text>')

    def path(vals, color, dash=""):
        pts, segs = [], []
        for i, v in enumerate(vals):
            if v is None:
                if pts:
                    segs.append(pts)
                pts = []
                continue
            pts.append(f"{x(i):.1f},{y(v):.1f}")
        if pts:
            segs.append(pts)
        for sp in segs:
            if len(sp) == 1:
                cx, cy = sp[0].split(",")
                out.append(f'<circle cx="{cx}" cy="{cy}" r="3" fill="{color}"/>')
            else:
                out.append(f'<polyline points="{" ".join(sp)}" fill="none" stroke="{color}" stroke-width="2" '
                           f'stroke-linejoin="round" stroke-linecap="round" {dash}/>')

    if prev_series:
        path(prev_series[1], PREV, 'stroke-dasharray="4 4"')
    for si, (name, vals) in enumerate(series):
        color = SERIES[si % len(SERIES)]
        if si == 0 and len(series) == 1:
            pts = [(x(i), y(v)) for i, v in enumerate(vals) if v is not None]
            if len(pts) > 1:
                base = y(vmin)
                d_ = "M" + " L".join(f"{px:.1f},{py:.1f}" for px, py in pts) + f" L{pts[-1][0]:.1f},{base:.1f} L{pts[0][0]:.1f},{base:.1f} Z"
                out.append(f'<path d="{d_}" fill="{color}" fill-opacity="0.08"/>')
        path(vals, color)
        # hit target + tooltip per punto
        for i, v in enumerate(vals):
            if v is not None:
                out.append(f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="7" fill="transparent"><title>'
                           f'{escape(name)} · {escape(_date_label(labels[i]))}: {fmt_num(v, 1 if unit == "%" else 0)}{unit}</title></circle>')
        last = next((i for i in range(n - 1, -1, -1) if vals[i] is not None), None)
        if last is not None:
            out.append(f'<circle cx="{x(last):.1f}" cy="{y(vals[last]):.1f}" r="4" fill="{color}" stroke="#fff" stroke-width="2"/>')
    if len(series) > 1 or prev_series:
        lx = pad_l + w
        items = [(n_, SERIES[i % len(SERIES)]) for i, (n_, _) in enumerate(series)]
        if prev_series:
            items.append((prev_series[0], PREV))
        for name, color in reversed(items):
            tw = 7 * len(name) + 18
            lx -= tw
            out.append(f'<rect x="{lx}" y="{(pad_t - 22) if title else 2}" width="10" height="3" rx="1.5" fill="{color}" transform="translate(0,4)"/>'
                       f'<text x="{lx + 14}" y="{(pad_t - 12) if title else 12}" font-size="10" fill="{TEXT2}">{escape(name)}</text>')
    out.append("</svg>")
    return "".join(out)


def bar_chart(items: list[tuple[str, float | None]], *, width: int = 640, height: int | None = None, title: str = "",
              unit: str = "", reference: float | None = None, reference_label: str = "", highlight: str | None = None) -> str:
    """Barre orizzontali. `reference` disegna una linea (es. indice 100 = norma del cliente)."""
    items = [(k, v) for k, v in items if v is not None]
    bar_h, gap = 18, 12
    pad_t = 26 if title else 8
    label_w = min(200, max([7 * len(k) for k, _ in items] + [60]))
    height = height or pad_t + len(items) * (bar_h + gap) + 18
    if not items:
        return _empty(width, 120, title)
    vmax = _nice_max(max([v for _, v in items] + [reference or 0]))
    x0, w = label_w + 12, width - label_w - 70
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
           f'aria-label="{escape(title)}" font-family="DM Sans, Inter, Helvetica, Arial, sans-serif" class="chart">']
    if title:
        out.append(f'<text x="0" y="16" font-size="12" font-weight="600" fill="{TEXT}">{escape(title)}</text>')
    for i, (k, v) in enumerate(items):
        y0 = pad_t + i * (bar_h + gap)
        bw = max(2, v / vmax * w)
        color = SERIES[1] if highlight and k == highlight else (SERIES[0] if (reference is None or v >= reference) else "#a888f7")
        out.append(f'<text x="{label_w}" y="{y0 + 12}" font-size="11" text-anchor="end" fill="{TEXT}">{escape(k[:34])}</text>')
        out.append(f'<rect x="{x0}" y="{y0}" width="{w:.1f}" height="{bar_h}" rx="9" fill="#f1edfb"/>')
        out.append(f'<rect x="{x0}" y="{y0}" width="{bw:.1f}" height="{bar_h}" rx="9" fill="{color}"><title>{escape(k)}: {fmt_num(v, 1 if unit == "%" else 0)}{unit}</title></rect>')
        out.append(f'<text x="{x0 + bw + 6:.1f}" y="{y0 + 12}" font-size="11" fill="{TEXT2}">{fmt_num(v, 1 if unit == "%" else 0)}{unit}</text>')
    if reference:
        rx = x0 + reference / vmax * w
        out.append(f'<line x1="{rx:.1f}" x2="{rx:.1f}" y1="{pad_t - 4}" y2="{height - 14}" stroke="{TEXT2}" stroke-dasharray="3 3" stroke-width="1"/>')
        out.append(f'<text x="{rx:.1f}" y="{height - 3}" font-size="10" text-anchor="middle" fill="{TEXT2}">{escape(reference_label)}</text>')
    out.append("</svg>")
    return "".join(out)


def compare_bars(items: list[tuple[str, float | None, float | None]], *, cur_label: str, prev_label: str,
                 width: int = 640, title: str = "") -> str:
    """Barre verticali raggruppate periodo attuale vs precedente, una metrica per gruppo (scale indipendenti)."""
    items = [(k, c, p) for k, c, p in items if c is not None or p is not None]
    if not items:
        return _empty(width, 160, title)
    height = 190
    pad_t, pad_b = 30 if title else 16, 36
    h = height - pad_t - pad_b
    gw = width / len(items)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" role="img" '
           f'aria-label="{escape(title)}" font-family="DM Sans, Inter, Helvetica, Arial, sans-serif" class="chart">']
    if title:
        out.append(f'<text x="0" y="16" font-size="12" font-weight="600" fill="{TEXT}">{escape(title)}</text>')
    out.append(f'<rect x="{width - 190}" y="6" width="10" height="10" rx="2" fill="{SERIES[0]}"/><text x="{width - 176}" y="15" font-size="10" fill="{TEXT2}">{escape(cur_label)}</text>')
    out.append(f'<rect x="{width - 95}" y="6" width="10" height="10" rx="2" fill="{PREV}"/><text x="{width - 81}" y="15" font-size="10" fill="{TEXT2}">{escape(prev_label)}</text>')
    for i, (k, c, p) in enumerate(items):
        m = max(c or 0, p or 0) or 1
        cx = i * gw + gw / 2
        bw = min(26, gw / 4)
        for j, (v, color) in enumerate(((p, PREV), (c, SERIES[0]))):
            if v is None:
                continue
            bh = v / m * h
            bx = cx - bw - 1 + j * (bw + 2)
            out.append(f'<rect x="{bx:.1f}" y="{pad_t + h - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="4" fill="{color}">'
                       f'<title>{escape(k)} · {escape(prev_label if j == 0 else cur_label)}: {fmt_num(v)}</title></rect>')
        out.append(f'<line x1="{i * gw + 8:.1f}" x2="{(i + 1) * gw - 8:.1f}" y1="{pad_t + h}" y2="{pad_t + h}" stroke="{GRID}"/>')
        out.append(f'<text x="{cx:.1f}" y="{height - 20}" font-size="11" text-anchor="middle" fill="{TEXT}">{escape(k)}</text>')
        delta = ((c - p) / p * 100) if (c is not None and p) else None
        if delta is not None:
            out.append(f'<text x="{cx:.1f}" y="{height - 6}" font-size="10" text-anchor="middle" fill="{TEXT2}">'
                       f'{"+" if delta >= 0 else ""}{delta:.0f}%</text>')
    out.append("</svg>")
    return "".join(out)


def sparkline(vals: list[float | None], width: int = 120, height: int = 32) -> str:
    v = [x for x in vals if x is not None]
    if len(v) < 2:
        return ""
    lo, hi = min(v), max(v)
    pts = []
    n = len(vals)
    for i, x in enumerate(vals):
        if x is None:
            continue
        px = 2 + (width - 4) * i / (n - 1)
        py = height - 3 - (x - lo) / ((hi - lo) or 1) * (height - 6)
        pts.append(f"{px:.1f},{py:.1f}")
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" aria-hidden="true">'
            f'<polyline points="{" ".join(pts)}" fill="none" stroke="{SERIES[0]}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>')


def _empty(width, height, title):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" font-family="DM Sans, Inter, Helvetica, Arial, sans-serif" class="chart">'
            f'<text x="0" y="16" font-size="12" font-weight="600" fill="{TEXT}">{escape(title)}</text>'
            f'<text x="{width / 2}" y="{height / 2 + 8}" font-size="12" text-anchor="middle" fill="{TEXT2}">Dati non ancora disponibili</text></svg>')


# ============================================================ stile "slide" (report cliente)
VIOLET = "#6c3cf0"
MAGENTA = "#d63ec4"
VIOLET_LIGHT = "#c9b8fb"
MAGENTA_LIGHT = "#e9a8de"
TRACK = "#efeaf9"
INK = "#1d1a2e"
INK2 = "#6b6880"
FONT = "DM Sans, Inter, Helvetica, Arial, sans-serif"


def donut(segments: list[tuple[str, float | None, str]], center: str = "", size: int = 240, stroke: int = 34) -> str:
    """Ciambella: segments = [(etichetta, valore, colore)]."""
    import math
    vals = [(l, v or 0, c) for l, v, c in segments if v]
    tot = sum(v for _, v, _ in vals)
    r = (size - stroke) / 2
    cx = cy = size / 2
    circ = 2 * math.pi * r
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" height="{size}" font-family="{FONT}" role="img">']
    out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{TRACK}" stroke-width="{stroke}"/>')
    off = 0.0
    for label, v, color in vals:
        frac = v / tot if tot else 0
        dash = max(frac * circ - 2, 0.1)
        out.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="none" stroke="{color}" stroke-width="{stroke}" '
                   f'stroke-dasharray="{dash:.1f} {circ:.1f}" stroke-dashoffset="{-off:.1f}" stroke-linecap="butt" '
                   f'transform="rotate(-90 {cx} {cy})"><title>{escape(label)}: {fmt_num(v)}</title></circle>')
        off += frac * circ
    if center:
        out.append(f'<text x="{cx}" y="{cy + 8}" text-anchor="middle" font-size="{size // 11}" font-weight="700" fill="{INK}">{escape(center)}</text>')
    out.append("</svg>")
    return "".join(out)


def week_bars(labels: list[str], values: list[float], target: float | None = None, width: int = 640, height: int = 300) -> str:
    """Barre verticali per settimana, viola pieno se raggiunge l'obiettivo, viola chiaro se sotto; linea tratteggiata dell'obiettivo."""
    if not values:
        return _empty(width, height, "")
    pad_l, pad_r, pad_t, pad_b = 36, 10, 28, 34
    w, h = width - pad_l - pad_r, height - pad_t - pad_b
    vmax = max(max(values), target or 0, 1)
    vmax = vmax * 1.1
    n = len(values)
    slot = w / n
    bw = min(46, slot * 0.62)
    y = lambda v: pad_t + h - v / vmax * h  # noqa: E731
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" font-family="{FONT}" role="img">']
    import math
    step = max(1, math.ceil(vmax / 5))
    gv = 0
    while gv <= vmax:
        out.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(gv):.1f}" y2="{y(gv):.1f}" stroke="#ece9f3"/>'
                   f'<text x="{pad_l - 10}" y="{y(gv) + 4:.1f}" font-size="12" text-anchor="end" fill="{INK2}">{gv}</text>')
        gv += step
    for i, v in enumerate(values):
        x = pad_l + i * slot + (slot - bw) / 2
        ok = target is None or v >= target
        color = VIOLET if ok else VIOLET_LIGHT
        bh = max(v / vmax * h, 0)
        out.append(f'<path d="{_rounded_top(x, y(v), bw, bh, 6)}" fill="{color}"><title>{escape(labels[i])}: {fmt_num(v)}</title></path>')
        out.append(f'<text x="{x + bw / 2:.1f}" y="{y(v) - 8:.1f}" font-size="14" font-weight="700" text-anchor="middle" fill="{INK}">{fmt_num(v)}</text>')
        out.append(f'<text x="{x + bw / 2:.1f}" y="{height - 10}" font-size="12" text-anchor="middle" fill="{INK2}">{escape(labels[i])}</text>')
    if target:
        out.append(f'<line x1="{pad_l}" x2="{width - pad_r}" y1="{y(target):.1f}" y2="{y(target):.1f}" stroke="{MAGENTA}" stroke-width="2" stroke-dasharray="6 5"/>')
    out.append("</svg>")
    return "".join(out)


def _rounded_top(x, y, w, h, r):
    r = min(r, w / 2, h) if h > 0 else 0
    return (f"M{x:.1f},{y + h:.1f} L{x:.1f},{y + r:.1f} Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
            f"L{x + w - r:.1f},{y:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} L{x + w:.1f},{y + h:.1f} Z")


def grouped_bars(categories: list[str], prev: list[float | None], cur: list[float | None], width: int = 640, height: int = 300) -> str:
    """Barre affiancate periodo precedente (viola chiaro) / attuale (viola), ciascuna categoria in scala propria."""
    pad_t, pad_b = 30, 34
    h = height - pad_t - pad_b
    n = len(categories)
    slot = width / max(n, 1)
    bw = min(46, slot * 0.3)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" font-family="{FONT}" role="img">']
    for i, cat in enumerate(categories):
        p, c = prev[i], cur[i]
        m = max(p or 0, c or 0) or 1
        cx = i * slot + slot / 2
        for j, (v, color) in enumerate(((p, VIOLET_LIGHT), (c, VIOLET))):
            if v is None:
                continue
            bh = v / m * h * 0.92
            x = cx - bw - 4 + j * (bw + 8)
            yy = pad_t + h - bh
            out.append(f'<path d="{_rounded_top(x, yy, bw, bh, 6)}" fill="{color}"><title>{escape(cat)}: {fmt_num(v)}</title></path>')
            out.append(f'<text x="{x + bw / 2:.1f}" y="{yy - 7:.1f}" font-size="14" font-weight="700" text-anchor="middle" fill="{INK}">{fmt_num(v)}</text>')
        out.append(f'<text x="{cx:.1f}" y="{height - 10}" font-size="13" text-anchor="middle" fill="{INK2}">{escape(cat)}</text>')
    out.append("</svg>")
    return "".join(out)


def hbars(items: list[tuple[str, float | None]], color: str = VIOLET, width: int = 460, row: int = 44, light_after: int | None = None,
          light_color: str = "#a888f7", value_suffix: str = "") -> str:
    """Barre orizzontali con binario, solo grafico (le etichette sono HTML per poter contenere link)."""
    items = [(k, v) for k, v in items if v is not None]
    if not items:
        return ""
    vmax = max(v for _, v in items) or 1
    height = row * len(items)
    bar_w = width - 70
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" font-family="{FONT}" role="img">']
    for i, (k, v) in enumerate(items):
        y0 = i * row + (row - 24) / 2
        c = color if (light_after is None or i < light_after) else light_color
        out.append(f'<rect x="0" y="{y0:.1f}" width="{bar_w}" height="24" rx="12" fill="{TRACK}"/>')
        out.append(f'<rect x="0" y="{y0:.1f}" width="{max(v / vmax * bar_w, 8):.1f}" height="24" rx="12" fill="{c}"><title>{escape(k)}: {fmt_num(v)}</title></rect>')
        out.append(f'<text x="{bar_w + 12}" y="{y0 + 17:.1f}" font-size="15" font-weight="700" fill="{INK}">{fmt_num(v)}{value_suffix}</text>')
    out.append("</svg>")
    return "".join(out)
