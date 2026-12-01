"""Missed-Call Callbacks tab: for every customer whose inbound call was missed, what happened in the next 24 hours.

A missed customer = one phone number with at least one missed inbound call that day (Service or Wiom Net queue,
same "missed" rule as the rest of the dashboard: no disposition class). Clock starts at their first missed call.
  called back   any outbound call (any campaign) to that number within 24 hours
  reached       one of those callbacks was CONNECTED
  self          the customer called in again and was answered within 24 hours
Outcome, one per customer: reached by callback / called back, not reached / got through on own call / not contacted.

store["missed_cb"] = {date: {queue: {missed, missed_calls, called_back, reached, self_only, none, self_first,
                                     gap_minutes, gaps: {bucket: n}, camps: {campaign: n}}}}
Only counts leave Snowflake; phone numbers are matched inside the query."""
import datetime as dt
import json

from logic import mean, month_label, prev_month

START = "2026-07-01"
QUEUES = {"svc": "Service queue", "wn": "Wiom Net queue"}
GAPS = [("a", "Within 15 min"), ("b", "15-60 min"), ("c", "1-4 hours"), ("d", "4-24 hours")]
OUTCOMES = [("reached", "Reached by callback", "#2E7D32"), ("not_reached", "Called back, not reached", "#FB8C00"),
            ("self_only", "Got through on own call", "#1E88E5"), ("none", "Not contacted", "#C62828")]
KEYS = ("missed", "missed_calls", "called_back", "reached", "self_only", "none", "self_first", "gap_minutes")


def sql(p, lo, hi):
    """p = the pipeline module (table name and the dashboard's filters)."""
    return f"""WITH m AS (
  SELECT CALL_TIME::DATE AS D, IFF({p.SVC}, 'svc', 'wn') AS QG, RIGHT(PHONE, 10) AS PH,
         MIN(CALL_TIME) AS T0, COUNT(*) AS MISSES
  FROM {p.TABLE} WHERE {p.BOTH} AND {p.INBOUND} AND {p.MISSED} AND {p.WN_OPEN}
    AND CALL_TIME::DATE >= DATE '{lo}' AND CALL_TIME::DATE <= DATE '{hi}' GROUP BY 1, 2, 3),
o AS (
  SELECT RIGHT(PHONE, 10) AS PH, CALL_TIME AS T, CAMPAIGN_NAME AS CAMP, SYSTEM_DISPOSITION AS SD FROM {p.TABLE}
  WHERE CALL_TYPE ILIKE 'outbound%' AND CALL_TIME >= DATE '{lo}' AND CALL_TIME::DATE <= DATEADD(day, 1, DATE '{hi}')),
i AS (
  SELECT RIGHT(PHONE, 10) AS PH, CALL_TIME AS T FROM {p.TABLE}
  WHERE {p.BOTH} AND {p.INBOUND} AND NOT {p.MISSED}
    AND CALL_TIME >= DATE '{lo}' AND CALL_TIME::DATE <= DATEADD(day, 1, DATE '{hi}')),
x AS (
  SELECT m.D, m.QG, m.PH, m.T0, m.MISSES, MIN(o.T) AS CB_T, MAX(IFF(o.SD = 'CONNECTED', 1, 0)) AS REACHED,
         MIN_BY(o.CAMP, o.T) AS CAMP
  FROM m LEFT JOIN o ON o.PH = m.PH AND o.T > m.T0 AND o.T <= DATEADD(hour, 24, m.T0) GROUP BY 1, 2, 3, 4, 5),
y AS (
  SELECT x.*, MIN(i.T) AS SELF_T
  FROM x LEFT JOIN i ON i.PH = x.PH AND i.T > x.T0 AND i.T <= DATEADD(hour, 24, x.T0) GROUP BY ALL)
SELECT TO_VARCHAR(D, 'YYYY-MM-DD') AS D, QG, CAMP, REACHED,
       IFF(SELF_T IS NULL, 0, 1) AS SELF, IFF(SELF_T IS NOT NULL AND (CB_T IS NULL OR SELF_T < CB_T), 1, 0) AS SELF_FIRST,
       CASE WHEN CB_T IS NULL THEN NULL WHEN DATEDIFF(minute, T0, CB_T) <= 15 THEN 'a'
            WHEN DATEDIFF(minute, T0, CB_T) <= 60 THEN 'b' WHEN DATEDIFF(minute, T0, CB_T) <= 240 THEN 'c' ELSE 'd' END AS GAP,
       COUNT(*) AS N, SUM(MISSES) AS MISSES, SUM(DATEDIFF(minute, T0, CB_T)) AS MINS
FROM y GROUP BY 1, 2, 3, 4, 5, 6, 7 /* missed callbacks */"""


def from_rows(rows):
    out = {}
    for r in rows:
        n = int(r["N"])
        q = out.setdefault(r["D"], {}).setdefault(r["QG"], {**{k: 0 for k in KEYS}, "gaps": {}, "camps": {}})
        q["missed"] += n
        q["missed_calls"] += int(r["MISSES"] or 0)
        q["self_first"] += n * int(r["SELF_FIRST"])
        if r["CAMP"]:                                  # called back
            q["called_back"] += n
            q["reached"] += n * int(r["REACHED"] or 0)
            q["gap_minutes"] += int(r["MINS"] or 0)
            q["gaps"][r["GAP"]] = q["gaps"].get(r["GAP"], 0) + n
            q["camps"][r["CAMP"]] = q["camps"].get(r["CAMP"], 0) + n
        elif int(r["SELF"]):
            q["self_only"] += n
        else:
            q["none"] += n
    return out


# ── numbers ─────────────────────────────────────────────────────────────────
class MissedCallbacks:
    def __init__(self, store):
        self.data, self.today = store.get("missed_cb") or {}, store["today"]
        self.days = sorted(self.data)
        self.months = sorted({d[:7] for d in self.days})
        # a day's 24-hour window is still open today and the day before
        self.closed = (dt.date.fromisoformat(self.today) - dt.timedelta(days=1)).isoformat()

    def days_of(self, ym, closed_only=True):
        return [d for d in self.days if d[:7] == ym and (not closed_only or d < self.closed)]

    def total(self, days, queue, key):
        qs = QUEUES if queue == "all" else [queue]
        return sum(self.data[d].get(q, {}).get(key, 0) for d in days for q in qs)

    def gap(self, days, queue, bucket):
        qs = QUEUES if queue == "all" else [queue]
        return sum(self.data[d].get(q, {}).get("gaps", {}).get(bucket, 0) for d in days for q in qs)

    def camps(self, days, queue="all"):
        qs = QUEUES if queue == "all" else [queue]
        out = {}
        for d in days:
            for q in qs:
                for c, n in self.data[d].get(q, {}).get("camps", {}).items():
                    out[c] = out.get(c, 0) + n
        return out

    def metric(self, name, days, queue="all"):
        if not days:
            return None
        t = lambda k: self.total(days, queue, k)
        missed = t("missed")
        if name == "missed":
            return missed / len(days)
        if name == "missed_calls":
            return t("missed_calls") / len(days)
        if not missed:
            return None
        if name == "not_reached":
            return 100 * (t("called_back") - t("reached")) / missed
        if name in ("called_back", "reached", "self_only", "none", "self_first"):
            return 100 * t(name) / missed
        if name == "within_1h":
            return 100 * (self.gap(days, queue, "a") + self.gap(days, queue, "b")) / missed
        if name == "avg_gap":
            cb = t("called_back")
            return t("gap_minutes") / cb if cb else None
        raise KeyError(name)


# ── HTML ────────────────────────────────────────────────────────────────────
ROWS = [("Missed customers / day", "missed", "n"), ("Missed calls / day", "missed_calls", "n"),
        ("Called back within 24h %", "called_back", "%"), ("Called back within 1 hour %", "within_1h", "%"),
        ("Reached by callback %", "reached", "%"), ("Called back, not reached %", "not_reached", "%"),
        ("Got through on own call (no callback) %", "self_only", "%"), ("Not contacted %", "none", "%"),
        ("Called again before any callback %", "self_first", "%"), ("Avg time to first callback", "avg_gap", "min")]


def show(kind, v):
    if v is None:
        return "—"
    if kind == "%":
        return f"{v:.1f}%"
    if kind == "min":
        return f"{v // 60:.0f}h {v % 60:02.0f}m" if v >= 60 else f"{v:.0f} min"
    return f"{v:.0f}" if v >= 10 or v == int(v) else f"{v:.1f}"


def month_block(mc, ym):
    cur, prev = mc.days_of(ym), mc.days_of(prev_month(ym))
    days = mc.days_of(ym, closed_only=False)[::-1]
    label = lambda d: dt.date.fromisoformat(d).strftime("%d-%b") + ("<br><small>open</small>" if d >= mc.closed else "")
    heads = [f"{month_label(ym)} (closed days)", f"{month_label(prev_month(ym))}", *map(label, days)]
    th = "".join(f"<th>{h}</th>" for h in heads)
    width = len(heads) + 1

    def band(text):
        return (f'<tr><td colspan="{width}" style="background:#1a4b2e;color:#fff;font-weight:500;padding:6px 10px;'
                f'font-size:13px;">{text}</td></tr>')

    body = []
    for queue, title in [("all", "All missed customers"), *QUEUES.items()]:
        body.append(band(title))
        for text, name, kind in ROWS:
            tds = f'<td class="num mtd avgcol">{show(kind, mc.metric(name, cur, queue))}</td>'
            tds += f'<td class="num prev avgcol">{show(kind, mc.metric(name, prev, queue))}</td>'
            tds += "".join(f'<td class="num">{show(kind, mc.metric(name, [d], queue))}</td>' for d in days)
            body.append(f'<tr class="row-class"><td class="disp disp-class">{text}</td>{tds}</tr>')
    metrics = f'<table class="dash metrics-dash"><thead><tr><th>Metrics</th>{th}</tr></thead><tbody>{"".join(body)}</tbody></table>'

    def counts_table(title, rows):
        trs = []
        for name, fn in rows:
            tds = f'<td class="num mtd avgcol">{(sum(fn(d) for d in cur) / len(cur) if cur else 0):.1f}</td>'
            tds += f'<td class="num prev avgcol">{(sum(fn(d) for d in prev) / len(prev) if prev else 0):.1f}</td>'
            tds += "".join(f'<td class="num">{fn(d)}</td>' for d in days)
            trs.append(f'<tr class="row-code"><td class="disp disp-code">{name}</td>{tds}</tr>')
        return (f'<table class="dash" style="margin-top:16px"><thead><tr><th>{title}</th>{th}</tr></thead>'
                f'<tbody>{"".join(trs)}</tbody></table>')

    camps = sorted(mc.camps(mc.days_of(ym, False)).items(), key=lambda x: -x[1])
    who = counts_table("Who called back (customers / day)",
                       [(c, (lambda c: lambda d: mc.camps([d]).get(c, 0))(c)) for c, _ in camps]) if camps else ""
    gaps = counts_table("Time to first callback (customers / day)",
                        [(text, (lambda b: lambda d: mc.gap([d], "all", b))(b)) for b, text in GAPS])
    return f'<div class="mcb-month" data-ym="{ym}" style="display:none">{metrics}{who}{gaps}</div>'


def section(store):
    mc = MissedCallbacks(store)
    if not mc.days:
        return ('<section id="tab-missedcb" class="tab-panel"><p style="color:#888;padding:24px 0">No missed-call '
                'callback data yet. It appears after the next refresh.</p></section>')
    months = mc.months[::-1]
    stats, chart = {}, {}
    for ym in months:
        cur, days = mc.days_of(ym), mc.days_of(ym, False)
        m = lambda name, q="all": mc.metric(name, cur, q)
        cards = [("Missed customers / day", show("n", m("missed"))),
                     ("Called back within 24h", show("%", m("called_back"))),
                     ("Reached by callback", show("%", m("reached"))),
                     ("Called back within 1 hour", show("%", m("within_1h"))),
                     ("Not contacted", show("%", m("none"))),
                     ("Service called back", show("%", m("called_back", "svc"))),
                     ("Wiom Net called back", show("%", m("called_back", "wn")))]
        stats[ym] = {"cards": cards, "label": month_label(ym), "called_back": show("%", m("called_back")),
                     "customers": mc.total(days, "all", "missed")}
        series = {k: [] for k, _, _ in OUTCOMES}
        for d in days:
            t = lambda k: mc.total([d], "all", k)
            series["reached"].append(t("reached"))
            series["not_reached"].append(t("called_back") - t("reached"))
            series["self_only"].append(t("self_only"))
            series["none"].append(t("none"))
        chart[ym] = {"labels": [dt.date.fromisoformat(d).strftime("%d-%b") for d in days], "series": series,
                     "pct": [round(mc.metric("called_back", [d]) or 0, 1) for d in days]}
    start = next((ym for ym in months if mc.days_of(ym)), months[0])        # newest month with a complete day
    options = "".join(f'<option value="{ym}"{" selected" if ym == start else ""}>{month_label(ym)}</option>'
                      for ym in months)
    outcomes = json.dumps([[k, text, color] for k, text, color in OUTCOMES])
    return f'''<section id="tab-missedcb" class="tab-panel">
<div class="curr-date-filter">
  <label for="mcbMonth" style="font-weight:600;margin-right:8px">&#128260; Month:</label>
  <select id="mcbMonth" onchange="renderMissedCb()" style="padding:6px 14px;border-radius:6px;border:1.5px solid #e91e8c;font-size:14px;cursor:pointer;background:#fff;color:#222">{options}</select>
  <span style="color:#666;font-size:11.5px">Customers whose inbound call was missed (Service + Wiom Net), and what happened in the next 24 hours.
  Callback = any outbound call to that number. Averages use closed days only; today and yesterday are still open.</span>
</div>
<div id="mcb-banner" class="curr-banner"></div>
<div class="chart-wrap" style="position:relative;height:340px;width:100%;overflow:hidden;margin-bottom:24px;"><canvas id="mcbChart"></canvas></div>
{"".join(month_block(mc, ym) for ym in months)}
<script>
var MCB_STATS = {json.dumps(stats)};
var MCB_CHART = {json.dumps(chart)};
var MCB_OUTCOMES = {outcomes};
var _mcbChart = null;
function renderMissedCb() {{
  var ym = document.getElementById('mcbMonth').value, c = MCB_CHART[ym];
  document.querySelectorAll('.mcb-month').forEach(function (el) {{ el.style.display = el.dataset.ym === ym ? '' : 'none'; }});
  document.getElementById('stat-total-label').textContent = 'Missed Customers (' + MCB_STATS[ym].label + ')';
  document.getElementById('stat-total').textContent = MCB_STATS[ym].customers.toLocaleString('en-IN');
  document.getElementById('stat-miss-label').textContent = 'Called Back within 24h';
  document.getElementById('stat-miss').textContent = MCB_STATS[ym].called_back;
  document.getElementById('mcb-banner').innerHTML = MCB_STATS[ym].cards.map(function (k) {{
    return '<div class="stat-card"><div class="k">' + k[0] + '</div><div class="v">' + k[1] + '</div></div>'; }}).join('');
  if (_mcbChart) _mcbChart.destroy();
  var sets = MCB_OUTCOMES.map(function (o) {{
    return {{ type: 'bar', label: o[1], data: c.series[o[0]], backgroundColor: o[2], stack: 's', order: 2 }}; }});
  sets.push({{ type: 'line', label: 'Called back %', data: c.pct, yAxisID: 'pct', borderColor: '#E91E8C',
    backgroundColor: '#E91E8C', borderWidth: 2, pointRadius: 3, tension: 0.3, order: 1 }});
  _mcbChart = new Chart(document.getElementById('mcbChart').getContext('2d'), {{
    data: {{ labels: c.labels, datasets: sets }},
    options: {{ responsive: true, maintainAspectRatio: false, interaction: {{ mode: 'index', intersect: false }},
      plugins: {{ title: {{ display: true, text: 'Missed customers per day and what happened next', font: {{ size: 14, weight: 'bold' }} }},
        legend: {{ position: 'top', labels: {{ boxWidth: 14, font: {{ size: 12 }} }} }} }},
      scales: {{ x: {{ stacked: true, grid: {{ display: false }} }},
        y: {{ stacked: true, beginAtZero: true, title: {{ display: true, text: 'Missed customers' }} }},
        pct: {{ position: 'right', min: 0, max: 100, grid: {{ drawOnChartArea: false }},
          ticks: {{ callback: function (v) {{ return v + '%'; }} }}, title: {{ display: true, text: 'Called back' }} }} }} }}
  }});
}}
</script></section>'''
