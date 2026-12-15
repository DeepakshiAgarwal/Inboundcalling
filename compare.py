"""Month-on-month comparison table: one row per metric, one column per month (March to the current month)."""
import html

from logic import mmss, month_label


NOT_FINISHED = "Not finished"
WHOLE_MONTH = ("Unique callers in the month", "Unique callers % of active customers")   # build up over the month


def fmt(kind, v):
    if v is None:
        return "—"
    if isinstance(v, str):
        return html.escape(v)
    if kind == "aht":
        return mmss(v)
    if kind == "%":
        return f"{v:.1f}%"
    if kind == "1dp":
        return f"{v:.1f}"
    return f"{v:,.0f}"


def change(kind, a, b, better):
    """Latest month vs the one before; red when it moved the wrong way."""
    if a is None or b is None or not b:
        return '<td class="num">—</td>'
    if kind == "%":
        d, text = a - b, f"{a - b:+.1f} pts"
    elif kind == "aht":
        d, text = a - b, f"{int(a - b):+d} s"
    else:
        d, text = a - b, f"{100 * (a - b) / b:+.1f}%"
    colour = "#555" if not d or better is None else ("#2E7D32" if (d > 0) == (better == "up") else "#C62828")
    return f'<td class="num" style="color:{colour};font-weight:600">{text}</td>'


def table(title, months, current, sections):
    """sections = [(band title, [(label, kind, better, {ym: value}), ...]), ...]
    better: "up", "down" or None (no colour)."""
    heads = "".join(f"<th>{month_label(ym)}{' (MTD)' if ym == current else ''}</th>" for ym in months)
    width = len(months) + 2
    body = []
    for band, rows in sections:
        if not rows:
            continue
        body.append(f'<tr><td colspan="{width + 1}" style="background:#1a4b2e;color:#fff;font-weight:500;'
                    f'padding:6px 10px;font-size:13px;">{html.escape(band)}</td></tr>')
        for label, kind, better, values in rows:
            tds = "".join(f'<td class="num{" mtd avgcol" if ym == current else ""}">{fmt(kind, values.get(ym))}</td>'
                          for ym in months)
            last = [values.get(ym) for ym in months[-2:]]
            if label in WHOLE_MONTH and months[-1] == current:      # part month against a full one: no change shown
                last[-1] = None
            body.append(f'<tr class="row-class"><td class="disp disp-class">{html.escape(label)}</td>{tds}'
                        f'{change(kind, last[-1], last[0], better) if len(last) == 2 else ""}</tr>')
    return (f'<h3 style="margin:0 0 8px;font-size:14px;font-weight:600;color:#1F3864;">{html.escape(title)}</h3>'
            f'<table class="dash metrics-dash" style="margin-bottom:28px">'      # no scroll wrapper: it breaks the sticky header
            f'<thead><tr><th>Metric</th>{heads}<th>Change vs previous month</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


QUEUE_ROWS = [  # label, metric name, kind, better
    ("Calls / day", "vol", "n", None), ("Missed call %", "missed", "%", "down"), ("AHT", "aht", "aht", "down"),
    ("Agents logged / day", "agents", "n", None), ("Transferred to AQ %", "transferred", "%", "down"),
    ("CSAT %", "csat", "%", "up"), ("Repeat caller % (same day)", "repeat", "%", "down"),
    ("Repeat caller % (within 7 days)", "repeat7", "%", "down"), ("Low pain %", "low", "%", None)]


def queue_rows(m, queue, months, skip=()):
    rows = []
    live = [ym for ym in months if m.month_metric(queue, "vol", ym)]      # months the queue had calls
    for label, name, kind, better in QUEUE_ROWS:
        if name in skip or (queue == "wn" and name == "low"):
            continue
        rows.append((label, kind, better, {ym: m.month_metric(queue, name, ym) for ym in live}))
    return rows


def overall(m, store):
    """The all-metrics MoM table for the whole service (MoM Comparison tab)."""
    months = [ym for ym in m.months if ym >= "2026-03"]
    current = m.today[:7]
    info = lambda ym, k: (store["months"].get(ym) or {}).get(k)
    calls_day = {}
    for ym in months:
        svc, wn = m.month_metric("svc", "vol", ym), m.month_metric("wn", "vol", ym)
        calls_day[ym] = None if svc is None else svc + (wn or 0)
    active = {ym: info(ym, "active") for ym in months}
    contact = {ym: 100 * 30 * calls_day[ym] / active[ym] if calls_day[ym] and active[ym] else None for ym in months}
    callers = {ym: info(ym, "callers") for ym in months}
    caller_rate = {ym: 100 * callers[ym] / active[ym] if callers[ym] and active[ym] else None for ym in months}
    if caller_rate.get(current) is not None:
        caller_rate[current] = NOT_FINISHED
    sections = [
        ("Service queue (High Pain + Low Pain)", queue_rows(m, "svc", months)),
        ("Wiom Net queue", queue_rows(m, "wn", [ym for ym in months])),
        ("Customer base", [("Active R15 customers", "n", "up", active),
                           ("Paying devices", "n", "up", {ym: info(ym, "paying") for ym in months})]),
        ("Contact rate", [("Inbound calls / day (both queues)", "n", None, calls_day),
                          ("Contact rate: calls per 100 active customers (30-day month)", "1dp", "down", contact),
                          ("Unique callers in the month", "n", None, callers),
                          ("Unique callers % of active customers", "%", "down", caller_rate)]),
    ]
    note = ('<p style="margin:-20px 0 28px;color:#666;font-size:11.5px">Monthly figures use complete days; the current '
            'month is month-to-date. Active R15 customers = devices whose plan ended at most 15 days before the month '
            'end (yesterday for the current month). Contact rate scales calls per day to a 30-day month so part months '
            'compare fairly. Unique callers build up over the month, so their % of active customers and the change are '
            'shown only once the month has ended.</p>')
    return table("All metrics — month on month (March to now)", months, current, sections) + note
