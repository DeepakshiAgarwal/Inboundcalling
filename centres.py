"""Centre tabs (Stefto, Vertex, CY): the overall month view, for the calls each centre's agents handled.

The centre comes from the agent's email domain in USER_ID (feedback: AGENT_ID). Calls nobody answered have no
agent, so they cannot be split by centre and the centre tabs show no Missed % row.

store["centres"] = {centre: {"facts": {date: {class: {code: n}}}, "svc": {date: {...}}, "wn": {date: {...}}}}"""
import html
import re

import compare
from logic import Model, month_label

CENTRES = [("stefto", "Stefto"), ("vertex", "Vertex"), ("cy", "CY")]
DOMAINS = {"cy": ("cyfuture.in", "cyfurure.in", "ctfuture.in"), "stefto": ("stefto.in", "stefto.com"),
           "vertex": ("vertex.in",)}


def centre_of(column):
    dom = f"LOWER(SPLIT_PART({column}, '@', 2))"
    whens = " ".join(f"WHEN {dom} IN ({', '.join(repr(d) for d in ds)}) THEN '{c}'" for c, ds in DOMAINS.items())
    return f"CASE {whens} ELSE 'other' END"


def sql_facts(p, lo, hi):
    return f"""SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, {centre_of('USER_ID')} AS C, {p.Q} AS QG,
       TRIM(DISPOSITION_CLASS) AS CLS, TRIM(DISPOSITION_CODE) AS CODE, COUNT(*) AS N
FROM {p.TABLE} WHERE {p.BOTH} AND {p.INBOUND} AND {p.span(lo, hi)} AND NULLIF(TRIM(USER_ID), '') IS NOT NULL
GROUP BY 1, 2, 3, 4, 5 /* centre facts */"""


def sql_metrics(p, lo, hi):
    return f"""SELECT TO_VARCHAR(CALL_TIME::DATE, 'YYYY-MM-DD') AS D, {centre_of('USER_ID')} AS C, {p.Q} AS QG,
       COUNT(*) AS VOL, COUNT_IF({p.MISSED}) AS MISSED,
       COUNT_IF(DISPOSITION_CODE = 'user.transferred.to.aq') AS TRANSFERRED,
       COUNT_IF(QUEUE_NAME = 'low_pain_queue') AS LOW, COUNT(DISTINCT USER_ID) AS AGENTS,
       AVG(IFF({p.TALK} > 0, {p.HANDLE}, NULL)) AS AHT, COUNT(*) - COUNT(DISTINCT PHONE) AS REP
FROM {p.TABLE} WHERE {p.BOTH} AND {p.WN_OPEN} AND {p.INBOUND} AND {p.span(lo, hi)}
  AND NULLIF(TRIM(USER_ID), '') IS NOT NULL GROUP BY 1, 2, 3 /* centre metrics */"""


def sql_csat(lo, hi):
    return f"""WITH f AS (
  SELECT DISTINCT CALL_ID, QUEUE_NAME, FEEDBACK_INPUT, AGENT_ID,
         COALESCE(TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'MM/DD/YY HH12:MI AM'),
                  TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'YYYY-MM-DD HH24:MI:SS'))::DATE AS DT
  FROM PROD_DB.AMEYO_MAIL.FEEDBACKREPORT
  WHERE QUEUE_NAME IN ('high_pain_queue', 'low_pain_queue', 'Wiom_Net_Queue'))
SELECT TO_VARCHAR(DT, 'YYYY-MM-DD') AS D, {centre_of('AGENT_ID')} AS C,
       IFF(QUEUE_NAME = 'Wiom_Net_Queue', 'wn', 'svc') AS QG,
       COUNT_IF(FEEDBACK_INPUT IN ('4', '5')) AS POSITIVE,
       COUNT_IF(FEEDBACK_INPUT IN ('1', '2', '3', '4', '5')) AS TOTAL
FROM f WHERE DT >= DATE '{lo}' AND DT <= DATE '{hi}' GROUP BY 1, 2, 3 /* centre csat */"""


def from_rows(facts, metrics, csat, facts_from):
    out = {}
    blank = lambda c: out.setdefault(c, {"facts": {}, "svc": {}, "wn": {}})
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
            "repeat": int(r["REP"] or 0), "repeat_den": vol, "csat": None}
    for r in csat:
        rec = blank(r["C"])[r["QG"]].get(r["D"])
        if rec is not None and int(r["TOTAL"] or 0):
            rec["csat"] = 100 * int(r["POSITIVE"]) / int(r["TOTAL"])
    return out


def merge(old, fresh, keep):
    """Keep `old` days before the reloaded range, take `fresh` for the rest."""
    out = {}
    for c in set(old) | set(fresh):
        o, f = old.get(c, {}), fresh.get(c, {})
        out[c] = {k: {d: v for d, v in o.get(k, {}).items() if keep(d)} | f.get(k, {}) for k in ("facts", "svc", "wn")}
    return out


# ── page ────────────────────────────────────────────────────────────────────
def sub_store(store, centre):
    data = (store.get("centres") or {}).get(centre) or {}
    facts = {d: {} for d in store["facts"]} | data.get("facts", {})
    return {**store, "facts": facts, "svc": data.get("svc", {}), "wn": data.get("wn", {}),
            "base": {"ym": store["base"]["ym"], "avg": {}, "svc": {}, "wn": {}, "total": 0}}


def strip_drill(page):
    """No raw-record drill-through on centre tables (it would list every centre's calls)."""
    page = re.sub(r' data-(?:cls|code|scope|date|ym)="[^"]*"', "", page)
    return page.replace(' title="Double-click for raw data"', "")


def answered_share(store, centre, ym, queue="svc"):
    days = [d for d in store["facts"] if d[:7] == ym and d != store["today"]]
    every = store.get("centres") or {}
    total = sum((every[c].get(queue) or {}).get(d, {}).get("vol", 0) for c in every for d in days)
    mine = sum((every.get(centre, {}).get(queue) or {}).get(d, {}).get("vol", 0) for d in days)
    return 100 * mine / total if total else None


def section(store, centre, label, render_mod):
    m = Model(sub_store(store, centre))
    months = [ym for ym in m.months if ym >= "2026-03" and any(m.metric("svc", "vol", [d]) or m.metric("wn", "vol", [d])
                                                              for d in m.days_of(ym, True))]
    if not months:
        return f'<section id="tab-{centre}" class="tab-panel"><p style="color:#888;padding:24px 0">No calls for {label} yet.</p></section>'
    current = store["today"][:7]
    has_wn = any(v.get("vol") for v in m.s["wn"].values())
    share = {ym: answered_share(store, centre, ym) for ym in months}
    sections = [(f"{label} — Service queue", [("Share of answered Service calls", "%", None, share)]
                 + compare.queue_rows(m, "svc", months, skip=("missed",)))]
    if has_wn:
        sections.append((f"{label} — Wiom Net queue", compare.queue_rows(m, "wn", months, skip=("missed",))))
    mom = compare.table(f"{label} — month on month", months, current, sections)

    every = [n for _, n in render_mod.METRICS if n != "missed"]
    blocks = []
    for ym in reversed(months):
        heads = [f"{month_label(ym)} Avg (MTD)", f"{month_label(render_mod.prev_month(ym))} Avg"]
        win = render_mod.PREV_WINDOWS.get(ym)
        heads += ([win[0]] if win else []) + [render_mod.day_label(d) for d in m.days_of(ym, True)[::-1]]
        parts = [render_mod.metrics_table(m, ym, f"{label} — Service queue (calls its agents answered)", "svc", every, heads)]
        if has_wn:
            parts.append(render_mod.metrics_table(m, ym, f"{label} — Wiom Net queue", "wn", every[:-1], heads))
        parts.append(render_mod.category_table(m, ym, heads))
        blocks.append(f'<div class="centre-month" data-centre="{centre}" data-month="{ym}" style="display:none">'
                      + render_mod.GAP.join(parts) + "</div>")
    options = "".join(f'<option value="{ym}">{month_label(ym)}</option>' for ym in reversed(months))
    return strip_drill(
        f'<section id="tab-{centre}" class="tab-panel">{mom}'
        f'<div class="curr-date-filter"><label style="font-weight:600;margin-right:8px">&#128197; Month view:</label>'
        f'<select class="centre-pick" data-centre="{centre}" onchange="showCentreMonth(\'{centre}\')" '
        f'style="padding:6px 14px;border-radius:6px;border:1.5px solid #e91e8c;font-size:14px;cursor:pointer;background:#fff;color:#222">'
        f'{options}</select><span style="color:#666;font-size:11.5px">Calls answered by {html.escape(label)} agents. '
        f'Unanswered calls have no agent, so they are not split by centre.</span></div>'
        + "".join(blocks) + "</section>")


SCRIPT = """<script>
function showCentreMonth(c) {
  var ym = document.querySelector('.centre-pick[data-centre="' + c + '"]').value;
  document.querySelectorAll('.centre-month[data-centre="' + c + '"]').forEach(function (el) {
    el.style.display = el.dataset.month === ym ? '' : 'none'; });
}
</script>"""


def sections(store, render_mod):
    return "".join(section(store, c, label, render_mod) for c, label in CENTRES) + SCRIPT


def header_stats(store):
    """Per-tab header numbers for the centre tabs (current month)."""
    out = {"totals": {}, "aht": {}, "codes": {}}
    for c, _ in CENTRES:
        m = Model(sub_store(store, c))
        ym = store["today"][:7]
        days = m.days_of(ym, True)
        tab = "tab-" + c
        out["totals"][tab] = sum((m.s["svc"].get(d) or {}).get("vol", 0) + (m.s["wn"].get(d) or {}).get("vol", 0) for d in days)
        out["aht"][tab] = compare.fmt("aht", m.month_metric("svc", "aht", ym))
        out["codes"][tab] = sum(1 for k in m.month_rows(ym) if k[1])
    return out
