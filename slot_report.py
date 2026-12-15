"""Hourly slot report for the Service queue (high + low pain), split by centre, posted to Slack.

    python slot_report.py                 today so far, post (needs SLACK_SLOT_WEBHOOK_URL)
    python slot_report.py --dry-run       print the message instead
    python slot_report.py 2026-12-12 --dry-run   a given day

Overall table: Missed = calls with no disposition (they never reached an agent or got no disposition), so it
cannot be split by centre. Centre tables: Agents = distinct agents of that centre who took a call in the slot,
Connected = that centre's calls with a disposition, AHT = talk + wrap-up on calls with talk time,
CSAT = ratings 4-5 out of 1-5 for that centre's agents. Calls before 08:00 count in slot 8, after 21:59 in slot 21.
Aggregates only: no phone numbers or names leave Metabase.
"""
import datetime as dt
import json
import os
import sys
import urllib.request

import centres
import metabase
import pipeline as p

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SLOTS = range(8, 22)
CENTRES = centres.CENTRES                    # [("stefto", "Stefto"), ("vertex", "Vertex"), ("cy", "CY")]
SLOT = "LEAST(GREATEST(HOUR({col}), 8), 21)"


def sql_calls(day):
    c = centres.centre_of("USER_ID")
    return f"""SELECT {SLOT.format(col='CALL_TIME')} AS H, {c} AS C, COUNT(*) AS TOTAL, COUNT_IF({p.MISSED}) AS MISSED,
       COUNT(DISTINCT IFF(NOT {p.MISSED}, LOWER(USER_ID), NULL)) AS AGENTS,
       SUM(IFF(NOT {p.MISSED} AND {p.TALK} > 0, {p.HANDLE}, 0)) AS HSUM,
       COUNT_IF(NOT {p.MISSED} AND {p.TALK} > 0) AS HN
FROM {p.TABLE} WHERE {p.SVC} AND {p.INBOUND} AND {p.span(day, day)} GROUP BY 1, 2 /* slot report */"""


def sql_csat(day):
    return f"""WITH f AS (
  SELECT DISTINCT CALL_ID, FEEDBACK_INPUT, AGENT_ID,
         COALESCE(TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'MM/DD/YY HH12:MI AM'),
                  TRY_TO_TIMESTAMP_NTZ(CALL_DATE_AND_TIME, 'YYYY-MM-DD HH24:MI:SS')) AS TS
  FROM PROD_DB.AMEYO_MAIL.FEEDBACKREPORT WHERE QUEUE_NAME IN ('high_pain_queue', 'low_pain_queue'))
SELECT {SLOT.format(col='TS')} AS H, {centres.centre_of('AGENT_ID')} AS C,
       COUNT_IF(FEEDBACK_INPUT IN ('4', '5')) AS POS, COUNT_IF(FEEDBACK_INPUT IN ('1', '2', '3', '4', '5')) AS TOT
FROM f WHERE TS::DATE = DATE '{day}' GROUP BY 1, 2 /* slot report csat */"""


def sql_loaded(day):
    return f"""SELECT TO_VARCHAR(MAX(CALL_TIME), 'YYYY-MM-DD HH24:MI') AS T
FROM {p.TABLE} WHERE {p.span(day, day)} /* slot report freshness */"""


def freshness(loaded, last_slot):
    """(last slot that has data, note). Metabase runs behind Ameyo, so the newest slot can be part-filled."""
    if not loaded:
        return 0, ""
    t = dt.datetime.strptime(loaded, "%Y-%m-%d %H:%M")
    note = f"Calls loaded till {t:%I:%M %p}"
    if t.hour < last_slot or (t.hour == last_slot and t.minute < 55):
        note += f". Slot {t.hour} is part-filled"
    return min(last_slot, t.hour), note


def collect(calls, csat):
    """{(slot, centre): {...}} plus overall per slot."""
    cell = {}
    for r in calls:
        x = cell.setdefault((int(r["H"]), r["C"]), {"total": 0, "missed": 0, "agents": 0, "hsum": 0.0, "hn": 0,
                                                       "pos": 0, "tot": 0})
        x["total"] += int(r["TOTAL"] or 0); x["missed"] += int(r["MISSED"] or 0)
        x["agents"] += int(r["AGENTS"] or 0); x["hsum"] += float(r["HSUM"] or 0); x["hn"] += int(r["HN"] or 0)
    for r in csat:
        x = cell.setdefault((int(r["H"]), r["C"]), {"total": 0, "missed": 0, "agents": 0, "hsum": 0.0, "hn": 0,
                                                       "pos": 0, "tot": 0})
        x["pos"] += int(r["POS"] or 0); x["tot"] += int(r["TOT"] or 0)
    return cell


def mmss(sec):
    sec = round(sec)
    return f"{sec // 60}:{sec % 60:02d}"


def table(header, rows, widths):
    fmt = lambda r: "  ".join(str(v).rjust(w) for v, w in zip(r, widths))
    line = "-" * len(fmt(header))
    return "\n".join([fmt(header), line] + [fmt(r) for r in rows[:-1]] + [line, fmt(rows[-1])])


def build_message(day, cell, last_slot, note=""):
    slots = [h for h in SLOTS if h <= last_slot]
    keys = {c for _, c in cell}
    if not slots or not any((h, c) in cell for h in slots for c in keys):
        raise SystemExit(f"No Service calls for {day} yet; nothing posted")
    blocks = []

    # overall
    rows, T = [], [0, 0]
    for h in slots:
        tot = sum(cell.get((h, c), {}).get("total", 0) for c in keys)
        miss = sum(cell.get((h, c), {}).get("missed", 0) for c in keys)
        T[0] += tot; T[1] += miss
        rows.append([h, miss, tot - miss, tot, f"{100 * miss / tot:.2f}%" if tot else "-"])
    rows.append(["Total", T[1], T[0] - T[1], T[0], f"{100 * T[1] / T[0]:.2f}%" if T[0] else "-"])
    blocks.append(("Service queue (high + low pain)",
                   table(["Slot", "Missed", "Connected", "Total", "Missed%"], rows, [5, 6, 9, 5, 7])))

    # one table per centre
    for code, name in CENTRES:
        rows, T = [], {"conn": 0, "hsum": 0.0, "hn": 0, "pos": 0, "tot": 0}
        for h in slots:
            x = cell.get((h, code)) or {}
            conn = x.get("total", 0) - x.get("missed", 0)
            for k, v in (("conn", conn), ("hsum", x.get("hsum", 0)), ("hn", x.get("hn", 0)),
                         ("pos", x.get("pos", 0)), ("tot", x.get("tot", 0))):
                T[k] += v
            rows.append([h, x.get("agents", 0), conn, mmss(x["hsum"] / x["hn"]) if x.get("hn") else "-",
                         f"{100 * x['pos'] / x['tot']:.0f}%" if x.get("tot") else "-"])
        rows.append(["Total", "", T["conn"], mmss(T["hsum"] / T["hn"]) if T["hn"] else "-",
                     f"{100 * T['pos'] / T['tot']:.0f}%" if T["tot"] else "-"])
        blocks.append((f"{name} only",
                       table(["Slot", "Agents", "Connected", "AHT", "Csat"], rows, [5, 6, 9, 5, 4])))

    date_txt = dt.date.fromisoformat(day).strftime("%d %b %Y")
    upto = f"slots 8-{slots[-1]}" if len(slots) > 1 else "slot 8"
    text = f"*Hourly slot report: {date_txt}* ({upto})\n"
    text += f"_{note}_\n" if note else ""
    text += "\n".join(f"*{title}*\n```{body}```" for title, body in blocks)
    return text


def post(text, url):
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        r.read()


def main(argv):
    dry = "--dry-run" in argv
    args = [a for a in argv if not a.startswith("--")]
    now = dt.datetime.now(IST)
    if args:
        day, last_slot = args[0], 21
    else:
        day, last_slot = now.date().isoformat(), min(now.hour - 1, 21)   # last complete hour
    if last_slot < 8:
        raise SystemExit("Before 09:00 IST: no complete slot yet; nothing posted")
    rows, note = metabase.query(sql_loaded(day)), ""
    if not args:
        last_slot, note = freshness(rows[0]["T"] if rows else None, last_slot)
        if last_slot < 8:
            raise SystemExit(f"No calls loaded for {day} yet; nothing posted")
    cell = collect(metabase.query(sql_calls(day)), metabase.query(sql_csat(day)))
    text = build_message(day, cell, last_slot, note)
    url = os.environ.get("SLACK_SLOT_WEBHOOK_URL", "").strip()
    if dry or not url:
        print(text if dry else "SLACK_SLOT_WEBHOOK_URL not set; nothing posted")
        return
    post(text, url)
    print(f"Posted slot report for {day} up to slot {last_slot}")


if __name__ == "__main__":
    main(sys.argv[1:])
