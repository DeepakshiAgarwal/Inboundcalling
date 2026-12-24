"""python tests/test_dashboard.py   (no Metabase needed: queries are answered from the snapshot)"""
import datetime as dt
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import callback  # noqa: E402
import centres  # noqa: E402
import pipeline as p  # noqa: E402
p.optional = lambda *a: None          # sql/ files are only run live
from logic import Model, spike_pct  # noqa: E402
from render import render  # noqa: E402

SNAP = json.loads((ROOT / "data" / "snapshot.json").read_text(encoding="utf-8"))
NOW = dt.datetime(2026, 11, 25, 9, 15, tzinfo=p.IST)


def fake_query(sql, params=None):
    """Answers each pipeline query with the rows Snowflake would return for the snapshot."""
    import re
    if "/* callback" in sql or "/* missed callbacks" in sql or "/* centre" in sql or "/* monthly callers" in sql \
            or "/* hourly flow" in sql:
        return []
    lo, hi = re.findall(r"CALL_TIME::DATE [<>]= DATE '([\d-]+)'", sql)[-2:]
    days = [d for d in SNAP["facts"] if lo <= d <= hi]
    if "AS REP" in sql:
        return [{"D": d, "QG": q, "DEN": SNAP[q][d]["repeat_den"], "REP": SNAP[q][d]["repeat"]}
                for q in ("svc", "wn") for d in days]
    if "AS MISSED" in sql:
        return [{"D": d, "QG": q, **{k.upper(): SNAP[q][d].get(k) for k in
                 ("vol", "missed", "transferred", "low", "agents", "aht")}} for q in ("svc", "wn") for d in days]
    if "COUNT(DISTINCT USER_NAME)" in sql:
        return [{"D": d, "H": h, "N": n} for d, hs in SNAP["wn_mw"].items() for h, n in hs.items()]
    if "HOUR(CALL_TIME)" in sql:
        rows = []
        for d, hs in SNAP["hourly"].items():
            for h, cs in hs.items():
                for c, codes in cs.items():
                    for k, n in codes.items():
                        missed = c == "Missed"
                        rows.append({"D": d, "H": h, "QG": "svc", "CLS": None if missed else c,
                                     "CODE": None if missed else k, "N": n})
        for d, hs in SNAP["wn_hourly"].items():
            for h, cs in hs.items():
                rows += [{"D": d, "H": h, "QG": "wn", "CLS": None if c == "Missed" else c, "CODE": "x", "N": n}
                         for c, n in cs.items()]
        return rows
    rows = [{"D": d, "QG": "svc", "CLS": None, "CODE": None, "N": 7} for d in days]     # must be ignored
    for d in days:
        for c, codes in SNAP["facts"][d].items():
            for k, n in codes.items():
                missed = c == "Missed"
                rows.append({"D": d, "QG": "wn" if missed or c == "Wiom Net" else "svc", "CLS": None if missed else c, "CODE": k, "N": n})
    return rows


class Tests(unittest.TestCase):
    maxDiff = None

    def test_refresh_reproduces_snapshot_page(self):
        for full in (False, True):
            s = p.refresh(SNAP, now=NOW, full=full, query=fake_query)
            self.assertEqual(s["facts"], SNAP["facts"])
            self.assertEqual(s["wn_hourly"], SNAP["wn_hourly"])
            # June "low" counts are fractional in the snapshot (recovered from rounded percentages)
            s["svc"] = {d: {**v, "low": SNAP["svc"][d]["low"]} for d, v in s["svc"].items()}
            s["as_of"] = SNAP["as_of"]
            a, b = render(SNAP).split("\n"), render(s).split("\n")
            diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y and "PAYLOAD" not in x]
            self.assertEqual(diff, [])

    def test_new_day_rolls_over(self):
        s = p.refresh(SNAP, now=NOW + dt.timedelta(days=1), query=lambda q, params=None: [])
        m = Model(s)
        self.assertEqual(m.today, "2026-11-26")
        self.assertEqual(m.total("2026-11-26"), 0)
        self.assertIn("Today (26 Nov 2026)", render(s))

    def test_new_month_gets_a_tab(self):
        s = p.refresh(SNAP, now=NOW + dt.timedelta(days=7), query=lambda q, params=None: [])
        self.assertIn('data-target="tab-2026-12">Dec 2026', render(s))

    def test_callback_tab(self):
        daily = [{"D": d, "DIALS": 100, "CUSTOMERS": 40, "CONNECTED": c, "REACHED": c, "NO_ANSWER": 70, "HANGUP": 5,
                  "AGENTS": 3, "AHT": 120.9} for d, c in (("2026-10-30", 10), ("2026-11-23", 20), ("2026-11-24", 30),
                                                          ("2026-11-25", 1))]
        hours = [{"D": r["D"], "H": 9, "N": 100, "C": r["CONNECTED"]} for r in daily]
        cats = [{"D": r["D"], "CLS": "Refund", "CODE": "Service Issue", "N": r["CONNECTED"]} for r in daily]
        data = callback.from_rows(daily, hours, cats, p.roll_up)
        cb = callback.Callback({"callback": data, "today": "2026-11-25"})
        nov = cb.days_of("2026-11")
        self.assertEqual(nov, ["2026-11-23", "2026-11-24"])                 # today is left out of averages
        self.assertEqual(cb.metric("connected", nov), 25)
        self.assertEqual(cb.metric("connect_pct", nov), 25.0)
        self.assertEqual(cb.metric("attempts", nov), 2.5)
        self.assertEqual(data["2026-11-24"]["hours"], {"9": [100, 30]})
        page = render({**SNAP, "callback": data})
        self.assertIn('data-target="tab-callback">Callback Calls', page)
        self.assertIn("(+150%)", page)                                      # Nov 25/day vs Oct 10/day
        self.assertIn("No callback data yet", render(SNAP))

    def test_missed_callback_tab(self):
        import missed_callback as mc
        rows = [  # D, QG, CAMP, REACHED, SELF, SELF_FIRST, GAP, N, MISSES, MINS
            ("2026-11-20", "svc", "wiom_talktime_threshold_outbound", 1, 0, 0, "a", 6, 7, 60),
            ("2026-11-20", "svc", "Service-L2", 0, 1, 1, "c", 2, 2, 300),
            ("2026-11-20", "svc", None, 0, 1, 1, None, 1, 1, None),
            ("2026-11-20", "wn", None, 0, 0, 0, None, 3, 4, None),
            ("2026-11-24", "wn", None, 0, 0, 0, None, 5, 5, None)]          # still open on 25 Nov
        keys = ("D", "QG", "CAMP", "REACHED", "SELF", "SELF_FIRST", "GAP", "N", "MISSES", "MINS")
        data = mc.from_rows([dict(zip(keys, r)) for r in rows])
        m = mc.MissedCallbacks({"missed_cb": data, "today": "2026-11-25"})
        days = m.days_of("2026-11")
        self.assertEqual(days, ["2026-11-20"])
        self.assertEqual(m.metric("missed", days), 12)
        self.assertEqual(m.metric("called_back", days), 100 * 8 / 12)
        self.assertEqual(m.metric("reached", days), 50.0)
        self.assertEqual(m.metric("within_1h", days), 50.0)
        self.assertEqual(m.metric("none", days, "wn"), 100.0)
        self.assertEqual(m.metric("avg_gap", days), 45.0)
        self.assertEqual(m.camps(days), {"wiom_talktime_threshold_outbound": 6, "Service-L2": 2})
        page = render({**SNAP, "missed_cb": data})
        self.assertIn('data-target="tab-missedcb">Missed-Call Callbacks', page)
        self.assertIn("No missed-call callback data yet", render(SNAP))
        dec = {**data, "2026-12-01": data["2026-11-24"]}
        page = render({**SNAP, "today": "2026-12-01", "missed_cb": dec})
        self.assertIn('<option value="2026-11" selected>', page)          # December has no complete day yet

    def test_centre_tabs_and_mom_table(self):
        facts = [{"D": "2026-11-24", "C": "cy", "QG": "svc", "CLS": "Refund", "CODE": "Service Issue", "N": 30},
                 {"D": "2026-11-24", "C": "vertex", "QG": "svc", "CLS": "Refund", "CODE": "Service Issue", "N": 10},
                 {"D": "2026-11-24", "C": "stefto", "QG": "wn", "CLS": "Wiom Net", "CODE": "OTP not received", "N": 4}]
        metrics = [{"D": "2026-11-24", "C": c, "QG": q, "VOL": v, "MISSED": 0, "TRANSFERRED": 1, "LOW": v // 2,
                    "AGENTS": 3, "AHT": 250.7, "REP": 2, "AGENT_END": e}
                   for c, q, v, e in (("cy", "svc", 30, 15), ("vertex", "svc", 10, 10), ("stefto", "wn", 4, 2))]
        csat = [{"D": "2026-11-24", "C": "cy", "QG": "svc", "POSITIVE": 8, "TOTAL": 10, "TRIGGERED": 12},
                {"D": "2026-11-24", "C": "vertex", "QG": "svc", "POSITIVE": 0, "TOTAL": 0, "TRIGGERED": 9}]
        cat = [{"D": "2026-11-24", "C": "cy", "QG": "svc", "CLS": "Refund", "POSITIVE": 18, "TOTAL": 24},
               {"D": "2026-11-24", "C": "vertex", "QG": "svc", "CLS": "Refund", "POSITIVE": 1, "TOTAL": 3},
               {"D": "2026-11-24", "C": "cy", "QG": "svc", "CLS": None, "POSITIVE": 5, "TOTAL": 5}]    # no disposition
        data = centres.from_rows(facts, metrics, csat, p.facts_from, cat, p.roll_up)
        self.assertEqual(data["cy"]["cat_csat"], {"2026-11-24": {"Refund": [18, 24]}})
        self.assertEqual(data["cy"]["svc"]["2026-11-24"]["csat"], 80.0)
        store = {**SNAP, "centres": data, "months": {**SNAP["months"], "2026-11": {**SNAP["months"]["2026-11"], "callers": 22000}}}
        self.assertEqual(centres.answered_share(store, "cy", "2026-11"), 75.0)
        page = render(store)
        self.assertIn('onclick="setView(\'centre\')">Centre-wise', page)
        self.assertIn('data-group="centre" data-target="tab-cw-2026-11">Nov 2026', page)
        self.assertIn('data-group="overall" data-target="tab-2026-11">Nov 2026', page)
        nov = page.split('id="tab-cw-2026-11"')[1].split('</section>')[0]
        self.assertNotIn('data-scope', nov)                                                   # no drill-through
        for _, label in centres.CENTRES:
            self.assertIn(f"<th>{label}</th>", nov)
        self.assertNotIn("Never reached an agent", nov)
        self.assertNotIn("Missed call %", nov)
        self.assertIn('style="font-weight:700" title="24 ratings">75.0%', nov)                # CSAT on the category row
        self.assertIn('style="color:#999" title="3 ratings">33.3%', nov)                      # few ratings: grey
        self.assertEqual(nov.count(" ratings\""), 2)                                          # not on sub-categories
        self.assertIn("ENDSWITH(LOWER(TRIM(USER_ID)), '.stefto.in')", centres.centre_of("USER_ID"))   # aman.stefto.in
        self.assertIn("75.0%", nov)                                                           # CY share of answered
        trig = nov.split("CSAT trigger % (answered")[1].split("</tr>")[0]
        self.assertIn("40.0%", trig)                                                          # CY 12 of 30
        self.assertIn("90.0%", trig)                                                          # Vertex 9 of 10
        self.assertIn("52.5%", trig)                                                          # all answered: 21 of 40
        self.assertIn("AS TRIGGERED", centres.sql_csat("2026-11-01", "2026-11-02"))
        ae = nov.split("CSAT trigger % of calls the agent ended")[1].split("</tr>")[0]
        self.assertIn("80.0%", ae)                                                            # CY 12 of 15
        self.assertIn("90.0%", ae)                                                            # Vertex 9 of 10
        self.assertIn("84.0%", ae)                                                            # all: 21 of 25
        self.assertIn("AS AGENT_END", centres.sql_metrics(p, "2026-11-01", "2026-11-02"))
        self.assertNotIn("trig", data["stefto"]["wn"]["2026-11-24"])                           # no survey rows that day
        self.assertIn("All metrics — month on month (March to now)", page)
        rate = page.split('disp-class">Unique callers % of active customers</td>')[1].split("</tr>")[0]
        self.assertIn('<td class="num mtd avgcol">Not finished</td><td class="num">—</td>', rate)    # running month
        done = render({**store, "today": "2026-12-02"})
        rate = done.split('disp-class">Unique callers % of active customers</td>')[1].split("</tr>")[0]
        self.assertIn(f"{100 * 22000 / store['months']['2026-11']['active']:.1f}%", rate)     # shown once it has ended
        kept = centres.merge({"cy": {"facts": {"2026-11-01": {}}, "svc": {}, "wn": {}}}, data, lambda d: d < "2026-11-20")
        self.assertIn("2026-11-01", kept["cy"]["facts"])
        self.assertIn("2026-11-24", kept["cy"]["facts"])

    def test_hourly_call_flow(self):
        import hourly
        rows = [(d, h, "svc", c, n) for d in SNAP["facts"] if "2026-11" <= d < "2026-11-25"
                for h, c, n in ((8, "cy", 10), (8, "", 5), (18, "stefto", 30), (18, "cy", 5))]
        rows += [("2026-11-25", 8, "svc", "cy", 7), ("2026-11-24", 21, "wn", "stefto", 3)]
        data = hourly.from_rows([dict(zip(("D", "H", "QG", "C", "N"), r)) for r in rows])
        self.assertEqual(data["2026-11-24"]["svc"]["8"], {"cy": 10, "": 5})
        page = render({**SNAP, "hours": data})
        row = lambda tab, label: page.split(f'id="{tab}"')[1].split("</section>")[0].split(
            "Hourly call flow")[1].split(f">{label}</td>")[1].split("</tr>")[0]
        eight, total = row("tab-2026-11", "8 AM – 9 AM"), row("tab-2026-11", "Total")
        self.assertIn('avgcol">15<br><small>30.0%</small>', eight)                # 15 of 50 calls a day
        self.assertIn('<td class="num">7</td>', eight)                            # today: calls only
        self.assertIn("50<br><small>100.0%</small>", total)
        self.assertIn(hourly.TOP + "35</b><br><small>70.0%</small>", row("tab-2026-11", "6 PM – 7 PM"))
        eight = row("tab-cw-2026-11", "8 AM – 9 AM")                              # Stefto 0, Vertex none, CY 10 of 15
        self.assertIn('<td class="num">0</td><td class="num">0.0%</td><td class="num">—</td><td class="num">—</td>'
                      '<td class="num"><b style="color:#D81B60">10</b></td><td class="num"><b style="color:#D81B60">66.7%</b></td>', eight)
        self.assertEqual(hourly.hour_label(11), "11 AM – 12 PM")
        self.assertNotIn("Hourly call flow", render(SNAP))                        # nothing without data

    def test_repeat_within_7_days(self):
        import logic
        store = {**SNAP, "svc": {"2026-11-20": {"vol": 100, "repeat_den": 100, "repeat": 10, "repeat7": 30},
                                 "2026-11-21": {"vol": 50, "repeat_den": 50, "repeat": 5, "repeat7": 15},
                                 "2026-11-22": {"vol": 50, "repeat_den": 50, "repeat": 5}}}       # older day without it
        m = logic.Model(store)
        self.assertEqual(m.metric("svc", "repeat7", ["2026-11-20", "2026-11-21", "2026-11-22"]), 30.0)
        self.assertIsNone(m.metric("svc", "repeat7", ["2026-11-22"]))
        self.assertIn("WITH c AS", p.sql_repeat("2026-11-20", "2026-11-25"))
        self.assertIn("DATEADD(day, -7, DATE '2026-11-20')", p.sql_repeat("2026-11-20", "2026-11-25"))
        page = render(SNAP)
        self.assertIn("Repeat caller % (within 7 days)", page.split('id="tab-mom"')[1].split("</section>")[0])
        self.assertNotIn("7 days)", page.split('id="tab-2026-11"')[1].split("</section>")[0])   # month tabs unchanged

    def test_fetch_retries_dropped_connections_only(self):
        import io
        import urllib.error
        import metabase
        from unittest import mock

        ok = mock.MagicMock()
        ok.__enter__.return_value = io.BytesIO(b"[]")
        with mock.patch("urllib.request.urlopen", side_effect=[ConnectionResetError(), ConnectionResetError(), ok]), \
                mock.patch("time.sleep"):
            self.assertEqual(metabase.fetch("req", 1), [])
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()) as m, self.assertRaises(RuntimeError):
            metabase.fetch("req", 1)
        self.assertEqual(m.call_count, 1)                   # a slow query is never sent twice
        denied = urllib.error.HTTPError("u", 401, "no", {}, io.BytesIO())
        self.addCleanup(denied.close)
        with mock.patch("urllib.request.urlopen", side_effect=denied) as m, self.assertRaises(RuntimeError):
            metabase.fetch("req", 1)
        self.assertEqual(m.call_count, 1)

    def test_spike_thresholds(self):
        for v, ref, hit in ((115, 100, True), (114, 100, False), (25, 20, True), (24, 20, False),
                            (10, 5, True), (9, 5, False), (5, 0, False)):
            self.assertEqual(spike_pct(v, ref) is not None, hit, (v, ref))

    def test_raw_sql_matches_original(self):
        sql, params = p.raw_sql("Change Request", "Wifi Name / Password", "day", "2026-11-24", "2026-11")
        self.assertEqual(
            sql.replace("{{cls}}", "'Change Request'").replace("{{code}}", "'Wifi Name / Password'"),
            "SELECT CALL_ID, CALL_TIME, QUEUE_NAME, PHONE, USER_NAME, DISPOSITION_CLASS, DISPOSITION_CODE, "
            "CUSTOMER_TALK_TIME, HANGUP_DETAILS, CALL_NOTES FROM PROD_DB.PUBLIC.AMEYO_CALL_DETAILS_REPORT WHERE "
            "QUEUE_NAME IN ('high_pain_queue','low_pain_queue') AND CALL_TYPE = 'inbound.call.dial' AND "
            "CALL_TIME::DATE = DATE '2026-11-24' AND DISPOSITION_CLASS = 'Change Request' AND "
            "DISPOSITION_CODE = 'Wifi Name / Password' ORDER BY CALL_TIME DESC")
        sql, _ = p.raw_sql("Sales Queue", "", "prev", "", "2026-12")
        self.assertIn("CALL_TIME::DATE < DATE '2027-01-01'", sql)

    def test_raw_rejects_bad_input(self):
        for args in (("x", "", "day", "2026-11-24' OR 1=1", ""), ("x", "", "mtd", "", "2026-13"), ("x", "", "all", "", "")):
            with self.assertRaises(ValueError):
                p.raw_sql(*args)
        sql, params = p.raw_sql("a' OR '1'='1", "", "day", "2026-11-24", "")
        self.assertNotIn("OR '1'", sql)
        self.assertEqual(params["cls"], "a' OR '1'='1")


if __name__ == "__main__":
    unittest.main()
