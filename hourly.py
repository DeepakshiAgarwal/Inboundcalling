"""Hourly call flow on the month tabs: calls per hour, and each hour's share of the day's calls.

store["hours"] = {date: {"svc"|"wn": {hour: {centre: calls}}}}; centre "" = the call never reached an agent.
Same calls as the Call Volume rows (Service: all hours, Wiom Net: 09:00-21:59)."""
from centres import CENTRES, centre_of
from logic import HOURS, month_label, prev_month

START = "2026-03-01"
TOP = '<b style="color:#D81B60">'
OTHER = 99                      # the few calls before 8 AM or after 10 PM share one row
QUEUES = [("svc", "Service queue (High Pain + Low Pain)"), ("wn", "Wiom Net queue")]


def sql(p, lo, hi):
    return f"""SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, HOUR(CALL_TIME) AS H, {p.Q} AS QG,
       IFF(NULLIF(TRIM(USER_ID), '') IS NULL, '', {centre_of('USER_ID')}) AS C, COUNT(*) AS N
FROM {p.TABLE} WHERE {p.BOTH} AND {p.WN_OPEN} AND {p.INBOUND} AND {p.span(lo, hi)}
GROUP BY 1, 2, 3, 4 /* hourly flow */"""


def from_rows(rows):
    out = {}
    for r in rows:
        hour = out.setdefault(r["D"], {}).setdefault(r["QG"], {}).setdefault(str(int(r["H"])), {})
        hour[r["C"] or ""] = hour.get(r["C"] or "", 0) + int(r["N"])
    return out


# ── page ────────────────────────────────────────────────────────────────────
def per_hour(store, queue, days, centre=None):
    """{hour: average calls per day}; centre None = every call, "" = never reached an agent."""
    out = {}
    for d in days:
        for h, by in store.get("hours", {}).get(d, {}).get(queue, {}).items():
            h = int(h) if int(h) in HOURS[:-1] else OTHER
            out[h] = out.get(h, 0) + (sum(by.values()) if centre is None else by.get(centre, 0))
    return {h: n / len(days) for h, n in out.items()} if days else {}


def hour_label(h):
    if h == OTHER:
        return "Before 8 AM / after 10 PM"
    show = lambda x: f"{x % 12 or 12} {'AM' if x % 24 < 12 else 'PM'}"
    return f"{show(h)} – {show(h + 1)}"


def num(v, small):
    return f"{v:,.1f}" if small else f"{v:,.0f}"        # only a few calls an hour: one decimal


def band(title, width):
    return (f'<tr><td colspan="{width}" style="background:#1a4b2e;color:#fff;font-weight:500;padding:6px 10px;'
            f'font-size:13px;">{title}</td></tr>')


def heading(text, note):
    return (f'<h3 style="margin:8px 0 8px;font-size:14px;font-weight:600;color:#1F3864;">{text}</h3>'
            f'<p style="color:#666;font-size:11.5px;margin:0 0 8px">{note}</p>')


def month_table(m, ym):
    """Overall month tab: hours down, month averages and days across; calls with their % of that day's calls."""
    store = m.s
    if not store.get("hours"):
        return ""
    days = m.days_of(ym)
    prev = [d for d in m.days_of(prev_month(ym)) if d >= START]
    shown = m.days_of(ym, True)[::-1]
    short = lambda d: f"{d[8:]}-{month_label(d[:7])[:3]}"
    heads = [f"{month_label(ym)} Avg (MTD)", f"{month_label(prev_month(ym))} Avg"]
    heads += [short(d) + (" (so far)" if d == store["today"] else "") for d in shown]
    body = []
    for queue, title in QUEUES:
        cols = [("num mtd avgcol", per_hour(store, queue, days), True), ("num prev avgcol", per_hour(store, queue, prev), True)]
        cols += [("num", per_hour(store, queue, [d]), d != store["today"]) for d in shown]      # today: no % yet
        hours = sorted({h for _, c, _ in cols for h in c})
        if not hours or not any(c for _, c, _ in cols[2:]):
            continue
        body.append(band(title, len(heads) + 1))
        for h in hours + [None]:
            tds = ""
            for i, (css, c, done) in enumerate(cols):
                whole = sum(c.values())
                v = whole if h is None else c.get(h, 0)
                text = num(v, queue == "wn") if i < 2 else f"{v:,.0f}"
                later = not done and h is not None and (h > store["now_hour"] or (h == OTHER and not v))
                if not whole or later:
                    tds += f'<td class="{css}">—</td>'
                    continue
                top = h is not None and v == max(c.values()) and done
                text = f"{TOP}{text}</b>" if top else text
                tds += f'<td class="{css}">{text}' + (f'<br><small>{100 * v / whole:.1f}%</small>' if done else "") + "</td>"
            label = "Total" if h is None else hour_label(h)
            body.append(f'<tr class="row-class"><td class="disp disp-class">{label}</td>{tds}</tr>')
    if not body:
        return ""
    return (heading(f"Hourly call flow — {month_label(ym)}", "Calls received in each hour, with that hour’s % of the day’s "
                    "calls below it. Includes missed calls. Pink = busiest hour. Today shows calls only, as the day is not finished.")
            + f'<table class="dash metrics-dash"><thead><tr><th>Hour</th>{"".join(f"<th>{h}</th>" for h in heads)}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def centre_table(store, ym, days):
    """Centre-wise month tab: calls per day in each hour by centre, and the hour's % of that centre's calls."""
    if not store.get("hours") or not days:
        return ""
    who = CENTRES + [("", "Not answered"), (None, "All")]
    heads = "".join(f"<th>{label}<br><small>calls / day</small></th><th>{label}<br><small>% of its day</small></th>"
                    for _, label in who)
    body = []
    for queue, title in QUEUES:
        cols = [per_hour(store, queue, days, c) for c, _ in who]
        if not cols[-1]:
            continue
        body.append(band(title, 2 * len(who) + 1))
        for h in sorted(cols[-1]) + [None]:
            tds = ""
            for i, c in enumerate(cols):
                css = "num mtd avgcol" if i == len(cols) - 1 else "num"
                whole = sum(c.values())
                v = whole if h is None else c.get(h, 0)
                bold = whole and h is not None and v == max(c.values())
                for text in (num(v, queue == "wn" or who[i][0] == ""), f"{100 * v / whole:.1f}%") if whole else ("—", "—"):
                    tds += f'<td class="{css}">{f"{TOP}{text}</b>" if bold else text}</td>'
            label = "Total" if h is None else hour_label(h)
            body.append(f'<tr class="row-class"><td class="disp disp-class">{label}</td>{tds}</tr>')
    return (heading(f"Hourly call flow — {month_label(ym)}", "Average calls per day in each hour, for the centre of the agent "
                    "who took the call. % of its day = that hour’s calls ÷ the centre’s calls for the whole day. Pink = busiest "
                    "hour. Not answered = the call never reached an agent.")
            + f'<table class="dash metrics-dash" style="margin-bottom:24px"><thead><tr><th>Hour</th>{heads}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')
