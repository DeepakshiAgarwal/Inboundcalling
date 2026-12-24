"""Centre-wise view: for each month, Stefto, Vertex and CY side by side in one table.

The centre comes from the agent's email domain in USER_ID (feedback: AGENT_ID). Calls nobody answered have no
agent: they cannot belong to a centre and are shown only in the total column.

store["centres"] = {centre: {"facts": {date: {class: {code: n}}}, "svc": {date: {...}}, "wn": {date: {...}}}}"""
import html
import re

import compare
from logic import Model, class_sort_key, month_label

VERSION = 7                     # 2: repeat callers counted across centres; 3: 7-day repeat rate; 4: CSAT trigger %
                                # 5: IDs written with a dot instead of @ (aman.stefto.in); 6: CSAT by category
                                # 7: calls the agent ended (customer hang-ups removed), for the second trigger %
CENTRES = [("stefto", "Stefto"), ("vertex", "Vertex"), ("cy", "CY")]
DOMAINS = {"cy": ("cyfuture.in", "cyfurure.in", "ctfuture.in"), "stefto": ("stefto.in", "stefto.com"),
           "vertex": ("vertex.in",)}


def centre_of(column):
    """Centre from the agent ID's domain: 'name@stefto.in', and also 'name.stefto.in' (some IDs have no @)."""
    agent = f"LOWER(TRIM({column}))"
    dom = f"SPLIT_PART({agent}, '@', 2)"
    whens = " ".join(
        f"WHEN {dom} IN ({', '.join(repr(d) for d in ds)}) OR "
        f"(NOT CONTAINS({agent}, '@') AND ({' OR '.join(f'ENDSWITH({agent}, {chr(39)}.{d}{chr(39)})' for d in ds)})) "
        f"THEN '{c}'" for c, ds in DOMAINS.items())
    return f"CASE {whens} ELSE 'other' END"


def sql_facts(p, lo, hi):
    return f"""SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, {centre_of('USER_ID')} AS C, {p.Q} AS QG,
       TRIM(DISPOSITION_CLASS) AS CLS, TRIM(DISPOSITION_CODE) AS CODE, COUNT(*) AS N
FROM {p.TABLE} WHERE {p.BOTH} AND {p.INBOUND} AND {p.span(lo, hi)} AND NULLIF(TRIM(USER_ID), '') IS NOT NULL
GROUP BY 1, 2, 3, 4, 5 /* centre facts */"""


def sql_metrics(p, lo, hi):
    """Repeat = the call was not the customer's first call that day in that queue, whichever centre took the
    earlier one; summed over centres and unanswered calls this gives the overall repeat count.
    Repeat (7 days) = the same number called that queue in the 7 days before, at any centre.
    Agent ended = answered calls the customer did not hang up (the agent ended or transferred them, or the line
    dropped): only these can reach the CSAT survey, which starts when the agent hands the call over to it."""
    return f"""WITH c AS (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY CALL_TIME::DATE, {p.Q}, PHONE ORDER BY CALL_TIME) AS NTH,
         LAG(CALL_TIME) OVER (PARTITION BY {p.Q}, PHONE ORDER BY CALL_TIME) AS PREV
  FROM {p.TABLE} WHERE {p.BOTH} AND {p.INBOUND}
    AND CALL_TIME >= DATEADD(day, -7, DATE '{lo}') AND CALL_TIME::DATE <= DATE '{hi}')
SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, {centre_of('USER_ID')} AS C, {p.Q} AS QG,
       COUNT(*) AS VOL, COUNT_IF({p.MISSED}) AS MISSED,
       COUNT_IF(DISPOSITION_CODE = 'user.transferred.to.aq') AS TRANSFERRED,
       COUNT_IF(QUEUE_NAME = 'low_pain_queue') AS LOW, COUNT(DISTINCT USER_ID) AS AGENTS,
       AVG(IFF({p.TALK} > 0, {p.HANDLE}, NULL)) AS AHT, COUNT_IF(NTH > 1) AS REP,
       COUNT_IF(PREV >= DATEADD(day, -7, CALL_TIME)) AS REP7,
       COUNT_IF(COALESCE(HANGUP_DETAILS, '') <> 'CUSTOMER_HANGUP_PHONE') AS AGENT_END
FROM c WHERE {p.span(lo, hi)} AND {p.WN_OPEN} AND NULLIF(TRIM(USER_ID), '') IS NOT NULL
GROUP BY 1, 2, 3 /* centre metrics */"""


def sql_csat(lo, hi, wn_hours=(9, 21)):
    """CSAT and survey triggers by the centre of the agent. Every FEEDBACKREPORT row is a call the agent sent to
    the CSAT survey (CSAT-Campaign), rated or not, so TRIGGERED = calls sent to the survey. Its CALL_ID is the
    survey leg's id, not the inbound call's (CRT_OBJECT_ID links the two, see sql_cat_csat)."""
    return f"""WITH f AS (
  SELECT DISTINCT CALL_ID, QUEUE_NAME, FEEDBACK_INPUT, AGENT_ID,
         COALESCE(TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'MM/DD/YY HH12:MI AM'),
                  TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'YYYY-MM-DD HH24:MI:SS')) AS TS
  FROM PROD_DB.AMEYO_MAIL.FEEDBACKREPORT
  WHERE QUEUE_NAME IN ('high_pain_queue', 'low_pain_queue', 'Wiom_Net_Queue'))
SELECT TO_VARCHAR(TS::DATE, 'YYYY-MM-DD') AS D, {centre_of('AGENT_ID')} AS C,
       IFF(QUEUE_NAME = 'Wiom_Net_Queue', 'wn', 'svc') AS QG,
       COUNT_IF(FEEDBACK_INPUT IN ('4', '5')) AS POSITIVE,
       COUNT_IF(FEEDBACK_INPUT IN ('1', '2', '3', '4', '5')) AS TOTAL,
       COUNT_IF(QUEUE_NAME <> 'Wiom_Net_Queue' OR HOUR(TS) BETWEEN {wn_hours[0]} AND {wn_hours[-1]}) AS TRIGGERED
FROM f WHERE TS::DATE >= DATE '{lo}' AND TS::DATE <= DATE '{hi}' GROUP BY 1, 2, 3 /* centre csat */"""


def sql_cat_csat(p, lo, hi):
    """Ratings by the category of the call they belong to. CRT_OBJECT_ID ties a rating to its inbound call
    (surveys before mid-March 2026 have none, so those ratings are left out)."""
    return f"""WITH f AS (
  SELECT DISTINCT CALL_ID, CRT_OBJECT_ID AS CRT, FEEDBACK_INPUT FROM PROD_DB.AMEYO_MAIL.FEEDBACKREPORT
  WHERE CRT_OBJECT_ID IS NOT NULL AND FEEDBACK_INPUT IN ('1', '2', '3', '4', '5'))
SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, {centre_of('USER_ID')} AS C, {p.Q} AS QG,
       TRIM(DISPOSITION_CLASS) AS CLS, COUNT_IF(FEEDBACK_INPUT IN ('4', '5')) AS POSITIVE, COUNT(*) AS TOTAL
FROM {p.TABLE} JOIN f ON f.CRT = CRT_OBJECT_ID
WHERE {p.BOTH} AND {p.INBOUND} AND {p.span(lo, hi)} AND NULLIF(TRIM(USER_ID), '') IS NOT NULL
GROUP BY 1, 2, 3, 4 /* centre category csat */"""


def from_rows(facts, metrics, csat, facts_from, cat_csat=(), roll_up=lambda c: c):
    out = {}
    blank = lambda c: out.setdefault(c, {"facts": {}, "svc": {}, "wn": {}, "cat_csat": {}})
    by_centre = {}
    for r in facts:
        by_centre.setdefault(r["C"], []).append(r)
    for c, rows in by_centre.items():
        blank(c)["facts"] = facts_from(rows)
    for r in metrics:
        vol = int(r["VOL"] or 0)
        blank(r["C"])[r["QG"]][r["D"]] = {
            "vol": vol, "missed": int(r["MISSED"] or 0), "transferred": int(r["TRANSFERRED"] or 0),
            "low": int(r["LOW"] or 0), "agents": int(r["AGENTS"] or 0), "aht": float(r["AHT"] or 0),
            "repeat": int(r["REP"] or 0), "repeat_den": vol, "csat": None,
            **({"repeat7": int(r["REP7"])} if r.get("REP7") is not None else {}),
            **({"agent_end": int(r["AGENT_END"])} if r.get("AGENT_END") is not None else {})}
    # survey triggers: a day the survey file has rows for gives 0 to centres with none that day
    surveyed = {(r["QG"], r["D"]) for r in csat if r.get("TRIGGERED") is not None}
    for c in out.values():
        for q in ("svc", "wn"):
            for d, rec in c[q].items():
                if (q, d) in surveyed:
                    rec["trig"] = 0
    for r in csat:
        rec = blank(r["C"])[r["QG"]].get(r["D"])
        if rec is not None and int(r["TOTAL"] or 0):
            rec["csat"] = 100 * int(r["POSITIVE"]) / int(r["TOTAL"])
        if rec is not None and r.get("TRIGGERED") is not None:
            rec["trig"] = int(r["TRIGGERED"])
    for r in cat_csat:                      # same category rules as facts_from
        cls = roll_up(r["CLS"] or "")
        if r["QG"] == "svc" and cls in ("", "Wiom Net"):
            continue
        n = blank(r["C"])["cat_csat"].setdefault(r["D"], {}).setdefault(cls or "Missed", [0, 0])
        n[0] += int(r["POSITIVE"])
        n[1] += int(r["TOTAL"])
    return out


def merge(old, fresh, keep):
    """Keep `old` days before the reloaded range, take `fresh` for the rest."""
    out = {}
    for c in set(old) | set(fresh):
        o, f = old.get(c, {}), fresh.get(c, {})
        out[c] = {k: {d: v for d, v in o.get(k, {}).items() if keep(d)} | f.get(k, {}) for k in ("facts", "svc", "wn", "cat_csat")}
    return out


# ── page ────────────────────────────────────────────────────────────────────
def sub_store(store, centre):
    data = (store.get("centres") or {}).get(centre) or {}
    facts = {d: {} for d in store["facts"]} | data.get("facts", {})
    return {**store, "facts": facts, "svc": data.get("svc", {}), "wn": data.get("wn", {}),
            "base": {"ym": store["base"]["ym"], "avg": {}, "svc": {}, "wn": {}, "total": 0}}


def answered_share(store, centre, ym, queue="svc"):
    days = [d for d in store["facts"] if d[:7] == ym and d != store["today"]]
    every = store.get("centres") or {}
    total = sum((every[c].get(queue) or {}).get(d, {}).get("vol", 0) for c in every for d in days)
    mine = sum((every.get(centre, {}).get(queue) or {}).get(d, {}).get("vol", 0) for d in days)
    return 100 * mine / total if total else None


# ── Centre-wise view: one tab per month, the three centres side by side ─────
ROWS = [  # label, metric, kind, better ("up"/"down"/None)
    ("Calls / day", "vol", "n", None),
    ("AHT", "aht", "aht", "down"), ("Agents logged / day", "agents", "n", None),
    ("Calls per agent / day", "per_agent", "1dp", None), ("Transferred to AQ %", "transferred", "%", "down"),
    ("CSAT %", "csat", "%", "up"), ("CSAT trigger % (answered calls sent to the survey)", "trig", "%", "up"),
    ("CSAT trigger % of calls the agent ended (customer hang-ups removed)", "trig_ae", "%", "up"),
    ("Repeat caller %", "repeat", "%", "down"), ("Low pain %", "low", "%", None)]


def trig_all(store, queue, days, name="trig"):
    """CSAT trigger % over every answered call (all centres, incl. agents with no known centre);
    name "trig_ae": over the answered calls the agent ended instead."""
    every = (store.get("centres") or {}).values()
    recs = [(c.get(queue) or {}).get(d) or {} for c in every for d in days]
    den = "vol" if name == "trig" else "agent_end"
    recs = [r for r in recs if "trig" in r and den in r]
    total = sum(r[den] or 0 for r in recs)
    return 100 * sum(r["trig"] for r in recs) / total if total else None


def months_with_calls(store):
    m = Model(store)
    return [ym for ym in m.months if ym >= "2026-03"]


def value(m, queue, name, ym):
    if name == "per_agent":
        vol, agents = m.month_metric(queue, "vol", ym), m.month_metric(queue, "agents", ym)
        return vol / agents if vol and agents else None
    return m.month_metric(queue, name, ym)


def mark(values, better):
    """Index of the best and worst centre for a row (only when at least two centres have a value)."""
    got = [(v, i) for i, v in enumerate(values) if v is not None]
    if better is None or len(got) < 2 or len({v for v, _ in got}) < 2:
        return None, None
    hi, lo = max(got)[1], min(got)[1]
    return (hi, lo) if better == "up" else (lo, hi)


def comparison_table(store, ym, total_m, models):
    labels = [label for _, label in CENTRES]
    heads = "".join(f"<th>{l}</th>" for l in labels) + "<th>All centres + unanswered</th>"
    width = len(labels) + 2
    band = lambda t: (f'<tr><td colspan="{width}" style="background:#1a4b2e;color:#fff;font-weight:500;padding:6px 10px;'
                      f'font-size:13px;">{t}</td></tr>')
    body = []
    for queue, title in (("svc", "Service queue (High Pain + Low Pain)"), ("wn", "Wiom Net queue")):
        if not total_m.month_metric(queue, "vol", ym):
            continue
        body.append(band(title))
        share = [answered_share(store, c, ym, queue) for c, _ in CENTRES]
        rows = [("Share of answered calls", "%", None, share, 100.0 if any(share) else None)]
        for label, name, kind, better in ROWS:
            if queue == "wn" and name == "low":
                continue
            vals = [value(cm, queue, name, ym) if cm.month_metric(queue, "vol", ym) else None for cm in models]
            total = (trig_all(store, queue, total_m.days_of(ym), name) if name in ("trig", "trig_ae")
                     else value(total_m, queue, name, ym))
            rows.append((label, kind, better, vals, total))
        for label, kind, better, vals, total in rows:
            best, worst = mark(vals, better)
            tds = ""
            for i, v in enumerate(vals):
                style = (' style="background:#E8F5E9;color:#2E7D32;font-weight:700"' if i == best else
                         ' style="background:#FFEBEE;color:#C62828;font-weight:700"' if i == worst else "")
                tds += f'<td class="num"{style}>{compare.fmt(kind, v)}</td>'
            tds += f'<td class="num mtd avgcol">{compare.fmt(kind, total)}</td>'
            body.append(f'<tr class="row-class"><td class="disp disp-class">{html.escape(label)}</td>{tds}</tr>')
    return (f'<table class="dash metrics-dash" style="margin-bottom:24px"><thead><tr><th>Metric</th>{heads}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


MIN_RATINGS = 20                # fewer ratings than this: the score is shown in grey


def cat_score(store, centre, cls, days):
    """(ratings 4-5, all ratings) of one centre and category over the days."""
    by_day = ((store.get("centres") or {}).get(centre) or {}).get("cat_csat") or {}
    got = [by_day.get(d, {}).get(cls, (0, 0)) for d in days]
    return sum(g[0] for g in got), sum(g[1] for g in got)


def csat_cell(pos, total):
    if not total:
        return '<td class="num">—</td>'
    grey = ' style="color:#999"' if total < MIN_RATINGS else ' style="font-weight:700"'
    return f'<td class="num"{grey} title="{total:,} rating{"s" if total != 1 else ""}">{100 * pos / total:.1f}%</td>'


def category_table(store, ym, total_m, models):
    """Average calls per day by category for each centre (answered calls, both queues); CSAT on category rows."""
    days = total_m.days_of(ym)
    if not days:
        return ""
    tot = {}
    for cm in models:
        for key, ser in cm.series.items():
            tot[key] = tot.get(key, 0) + sum(ser.get(d, 0) for d in days)
    keys = [k for k, n in tot.items() if n]
    classes = sorted({k[0] for k in keys}, key=class_sort_key)
    labels = [label for _, label in CENTRES]
    heads = "".join(f"<th>{l}<br><small>calls / day</small></th><th>{l}<br><small>share</small></th>"
                    f"<th>{l}<br><small>CSAT</small></th>" for l in labels)
    body = []
    for cls in classes:
        codes = sorted((k for k in keys if k[0] == cls and k[1]), key=lambda k: -tot[k])
        for key in [(cls, "")] + codes:
            avgs = [cm.avg(key, days) for cm in models]
            whole = sum(avgs)
            csat = ['<td class="num"></td>' if key[1] else csat_cell(*cat_score(store, c, cls, days)) for c, _ in CENTRES]
            cells = "".join(f'<td class="num">{a:.1f}</td><td class="num">{(100 * a / whole if whole else 0):.0f}%</td>{s}'
                            for a, s in zip(avgs, csat))
            slug = re.sub(r"[^A-Za-z0-9]", "_", cls)
            if key[1]:
                body.append(f'<tr class="row-code code-of-{slug}"><td class="disp disp-code">{html.escape(key[1])}</td>{cells}</tr>')
            elif codes:
                body.append(f'<tr class="row-class"><td class="disp disp-class" data-toggle="{slug}"><span class="toggle-icon">'
                            f'&#9660;</span> {html.escape(cls)}</td>{cells}</tr>')
            else:
                body.append(f'<tr class="row-class"><td class="disp disp-class">{html.escape(cls)}</td>{cells}</tr>')
    return (f'<h3 style="margin:8px 0 8px;font-size:14px;font-weight:600;color:#1F3864;">Answered calls by category — '
            f'{month_label(ym)}</h3><p style="color:#666;font-size:11.5px;margin:0 0 8px">CSAT = ratings 4–5 ÷ all ratings '
            f'of the month for that category (category level only). Grey = fewer than {MIN_RATINGS} ratings; hover for the '
            f'count.</p><table class="dash"><thead><tr><th>Category</th>{heads}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table>')


def panels(store, hourly_table=lambda store, ym, days: ""):
    """(buttons html, sections html) for the Centre-wise view."""
    total_m = Model(store)
    models = [Model(sub_store(store, c)) for c, _ in CENTRES]
    months = months_with_calls(store)[::-1]
    buttons, sections = [], []
    for ym in months:
        tab = f"tab-cw-{ym}"
        mtd = " (MTD)" if ym == store["today"][:7] else ""
        days = len(total_m.days_of(ym))
        note = (f'<p style="color:#666;font-size:11.5px;margin:0 0 12px">{month_label(ym)}{mtd}: monthly averages of '
                f'{days} complete day{"s" if days != 1 else ""}. Each call counts for the centre of the agent who took it; '
                'green = best of the three centres, red = worst. Calls that never reached an agent have no centre, so '
                'they are counted only in the last column. CSAT trigger % = answered calls the agent sent to the CSAT '
                'survey (rated or not) ÷ answered calls; in the last column it covers answered calls only. The second '
                'trigger % divides by the answered calls the agent ended instead, leaving out calls the customer hung '
                'up: the survey starts only when the agent hands the call over to it.</p>')
        body = (comparison_table(store, ym, total_m, models)
                + hourly_table(store, ym, total_m.days_of(ym)) + category_table(store, ym, total_m, models)
                if days else '<p style="color:#888;padding:24px 0">No complete day yet this month.</p>')
        buttons.append(f'<button class="tab-btn" data-group="centre" data-target="{tab}">{month_label(ym)}</button>')
        sections.append(f'<section id="{tab}" class="tab-panel"><h3 style="margin:0 0 6px;font-size:16px;color:#333">'
                        f'Centre comparison — {month_label(ym)}{mtd}</h3>{note}{body}</section>')
    return "".join(buttons), "".join(sections)
