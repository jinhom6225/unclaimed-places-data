"""tools/link_check.py: classify, compare (D-H12), message cap, redirects and main, with no network."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import link_check  # noqa: E402

A = "https://a.example.gov/x"
B = "https://b.example.gov/y"


def entry(kind, host="a.example.gov"):
    return {"kind": kind, "finalHost": host}


class ClassifyTest(unittest.TestCase):
    def test_classify_403_is_blocked(self):
        self.assertEqual(link_check.classify(403), "blocked")

    def test_classify_ranges(self):
        cases = {
            200: "ok", 204: "ok", 301: "redirect", 308: "redirect",
            401: "blocked", 429: "blocked", 404: "missing", 410: "missing",
            500: "error", 503: "error", 0: "error",
        }
        for status, kind in cases.items():
            self.assertEqual(link_check.classify(status), kind, status)

    def test_other_4xx_is_blocked(self):
        # NAIC answers 405 even to GET: a robot refusal, not a dead page.
        for status in (400, 405, 406, 451):
            self.assertEqual(link_check.classify(status), "blocked", status)


class CompareTest(unittest.TestCase):
    def test_compare_same_is_empty(self):
        links = {A: entry("ok"), B: entry("redirect", "b.example.gov")}
        self.assertEqual(link_check.compare(links, dict(links)), [])

    def test_compare_ok_to_missing_reports(self):
        lines = link_check.compare({A: entry("ok")}, {A: entry("missing")})
        self.assertEqual(len(lines), 1)
        self.assertIn("missing", lines[0])
        self.assertIn(A, lines[0])

    def test_compare_new_final_host_reports(self):
        lines = link_check.compare({A: entry("ok", "a.example.gov")}, {A: entry("ok", "other.example.com")})
        self.assertEqual(len(lines), 1)
        self.assertIn("other.example.com", lines[0])

    def test_compare_blocked_baseline_stays_quiet(self):
        self.assertEqual(link_check.compare({A: entry("blocked")}, {A: entry("blocked")}), [])

    def test_missing_repeats_every_week(self):
        self.assertEqual(len(link_check.compare({A: entry("missing")}, {A: entry("missing")})), 1)

    def test_error_repeats_every_week(self):
        self.assertEqual(len(link_check.compare({A: entry("error", "")}, {A: entry("error", "")})), 1)

    def test_kind_change_reports(self):
        lines = link_check.compare({A: entry("ok")}, {A: entry("blocked")})
        self.assertEqual(len(lines), 1)
        self.assertIn("was ok", lines[0])

    def test_new_and_removed_urls_report(self):
        lines = link_check.compare({A: entry("ok")}, {B: entry("ok", "b.example.gov")})
        self.assertEqual(len(lines), 2)
        self.assertTrue(any("new" in l and B in l for l in lines))
        self.assertTrue(any("removed" in l and A in l for l in lines))

    def test_ids_are_shown(self):
        lines = link_check.compare({A: entry("ok")}, {A: entry("missing")}, ids={A: ["st-ca"]})
        self.assertIn("st-ca", lines[0])


class MessageTest(unittest.TestCase):
    def test_message_is_capped_at_3000_chars(self):
        lines = [f"[missing] st-{n} https://example.gov/{'p' * 80}/{n}" for n in range(200)]
        text = link_check.build_message(lines)
        self.assertLessEqual(len(text), 3000)
        self.assertTrue(text.startswith("[Unclaimed] 링크 변화 200건"))
        self.assertIn("외", text.splitlines()[-1])

    def test_short_message_keeps_every_line(self):
        text = link_check.build_message(["one", "two"])
        self.assertEqual(text.splitlines(), ["[Unclaimed] 링크 변화 2건", "one", "two"])


class FetchTest(unittest.TestCase):
    def fake(self, answers):
        calls = []

        def request(method, url):
            calls.append((method, url))
            answer = answers[(method, url)]
            if isinstance(answer, Exception):
                raise answer
            return answer

        return request, calls

    def test_head_ok(self):
        request, calls = self.fake({("HEAD", A): (200, None)})
        self.assertEqual(link_check.fetch_status(A, request=request), (200, "a.example.gov"))
        self.assertEqual(calls, [("HEAD", A)])

    def test_head_405_falls_back_to_get(self):
        request, calls = self.fake({("HEAD", A): (405, None), ("GET", A): (200, None)})
        self.assertEqual(link_check.fetch_status(A, request=request), (200, "a.example.gov"))
        self.assertEqual([m for m, _ in calls], ["HEAD", "GET"])

    def test_redirects_are_followed_to_final_host(self):
        request, _ = self.fake({
            ("HEAD", A): (301, "https://new.example.gov/z"),
            ("HEAD", "https://new.example.gov/z"): (302, "/final"),
            ("HEAD", "https://new.example.gov/final"): (200, None),
        })
        self.assertEqual(link_check.fetch_status(A, request=request), (200, "new.example.gov"))

    def test_redirect_target_with_space_is_percent_encoded(self):
        # mn.gov's bot shield echoes the User-Agent into Location unencoded.
        request, calls = self.fake({
            ("HEAD", A): (302, "http://c.example.com/v/?sst=Mozilla/5.0 (compatible; x/1.0)&k=1"),
            ("HEAD", "http://c.example.com/v/?sst=Mozilla/5.0%20(compatible;%20x/1.0)&k=1"): (200, None),
        })
        self.assertEqual(link_check.fetch_status(A, request=request), (200, "c.example.com"))
        self.assertEqual(len(calls), 2)

    def test_more_than_five_redirects_stops_as_redirect(self):
        answers = {("HEAD", f"https://r.example.gov/{n}"): (302, f"/{n + 1}") for n in range(10)}
        request, calls = self.fake(answers)
        status, host = link_check.fetch_status("https://r.example.gov/0", request=request)
        self.assertEqual(link_check.classify(status), "redirect")
        self.assertEqual(host, "r.example.gov")
        self.assertEqual(len(calls), 6)

    def test_network_error_is_status_zero(self):
        request, _ = self.fake({("HEAD", A): OSError("timed out")})
        self.assertEqual(link_check.fetch_status(A, request=request), (0, ""))

    def test_check_all_retries_an_error_once(self):
        answers = iter([(0, ""), (200, "a.example.gov")])
        results = link_check.check_all([A], fetch=lambda url: next(answers))
        self.assertEqual(results[A], {"kind": "ok", "finalHost": "a.example.gov"})


class MainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        doc = {"places": [
            {"id": "st-ca", "url": A, "sourceUrl": A},
            {"id": "pbgc", "url": B, "sourceUrl": "https://www.usa.gov/unclaimed-money"},
        ]}
        self.places = self.dir / "places.json"
        self.places.write_text(json.dumps(doc), encoding="utf-8")
        self.baseline = self.dir / "state" / "link_baseline.json"
        self.message = self.dir / "links.txt"

    def tearDown(self):
        self.tmp.cleanup()

    def run_main(self, statuses, *extra):
        fetch = lambda url: statuses[url]  # noqa: E731
        argv = ["link_check.py", str(self.places), "--baseline", str(self.baseline),
                "--message-file", str(self.message), *extra]
        with contextlib.redirect_stdout(io.StringIO()):
            return link_check.main(argv, fetch=fetch)

    def test_unique_urls_from_url_and_source_url(self):
        doc = json.loads(self.places.read_text(encoding="utf-8"))
        urls, ids = link_check.collect_urls(doc)
        self.assertEqual(urls, [A, B, "https://www.usa.gov/unclaimed-money"])
        self.assertEqual(ids[A], ["st-ca"])

    def test_first_run_writes_baseline_and_reports_new(self):
        ok = {A: (200, "a.example.gov"), B: (200, "b.example.gov"),
              "https://www.usa.gov/unclaimed-money": (403, "www.usa.gov")}
        self.assertEqual(self.run_main(ok, "--write-baseline"), 0)
        saved = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertEqual(saved["links"][A], {"kind": "ok", "finalHost": "a.example.gov"})
        self.assertEqual(saved["links"]["https://www.usa.gov/unclaimed-money"]["kind"], "blocked")
        self.assertIn("3건", self.message.read_text(encoding="utf-8"))

    def test_no_change_writes_no_message(self):
        ok = {A: (200, "a.example.gov"), B: (200, "b.example.gov"),
              "https://www.usa.gov/unclaimed-money": (200, "www.usa.gov")}
        self.run_main(ok, "--write-baseline")
        self.message.unlink()
        self.assertEqual(self.run_main(ok, "--write-baseline"), 0)
        self.assertFalse(self.message.exists())

    def test_missing_link_exits_zero_with_message(self):
        ok = {A: (200, "a.example.gov"), B: (200, "b.example.gov"),
              "https://www.usa.gov/unclaimed-money": (200, "www.usa.gov")}
        self.run_main(ok, "--write-baseline")
        self.message.unlink()
        broken = dict(ok, **{A: (404, "a.example.gov")})
        self.assertEqual(self.run_main(broken), 0)
        text = self.message.read_text(encoding="utf-8")
        self.assertIn("링크 변화 1건", text)
        self.assertIn("st-ca", text)
        saved = json.loads(self.baseline.read_text(encoding="utf-8"))
        self.assertEqual(saved["links"][A]["kind"], "ok")  # no --write-baseline: unchanged

    def test_bad_places_file_exits_one(self):
        self.places.write_text("{nope", encoding="utf-8")
        self.assertEqual(self.run_main({}), 1)


if __name__ == "__main__":
    unittest.main()
