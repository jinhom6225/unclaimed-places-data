"""tools/validate.py: each places.json rule has a failing case."""

from __future__ import annotations

import contextlib
import copy
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import validate  # noqa: E402

TODAY = dt.date(2026, 12, 2)

STATE_CODES = (
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
    "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY"
).split()


def place(pid, scope="state", state=None, order=0, **overrides):
    record = {
        "id": pid,
        "scope": scope,
        "state": state,
        "order": order,
        "title": "Unclaimed property",
        "who": "Anyone who lived or worked in the state.",
        "need": "Your name and past addresses. Check on the official site.",
        "url": "https://example.gov/unclaimed",
        "sourceUrl": "https://www.usa.gov/unclaimed-money",
        "lastVerified": "2026-12-01",
        "status": "ok",
    }
    record.update(overrides)
    return record


def minimal_doc():
    places = [place(f"st-{code.lower()}", state=code) for code in STATE_CODES]
    places.append(place("missingmoney", scope="federal", order=0))
    places.append(place("pbgc-pensions", scope="federal", order=1))
    return {"schemaVersion": 1, "generatedAt": "2026-12-01T01:00:00Z", "places": places}


def find(doc, pid):
    return next(p for p in doc["places"] if p["id"] == pid)


class ValidateTest(unittest.TestCase):
    def errors(self, doc):
        return validate.validate(doc, TODAY)

    def assertFails(self, doc, fragment):
        errors = self.errors(doc)
        self.assertTrue(any(fragment in e for e in errors), f"{fragment!r} not in {errors}")

    def test_state_codes_match_the_app_list(self):
        self.assertEqual(sorted(validate.US_STATE_CODES), sorted(STATE_CODES))
        self.assertEqual(len(validate.US_STATES), 51)
        self.assertEqual(validate.US_STATES["DC"], "District of Columbia")
        names = list(validate.US_STATES.values())
        self.assertEqual(names, sorted(names))

    def test_valid_minimal_document_passes(self):
        self.assertEqual(self.errors(minimal_doc()), [])

    def test_missing_state_is_an_error(self):
        d = minimal_doc()
        d["places"] = [p for p in d["places"] if p["state"] != "DC"]
        self.assertFails(d, "missing state DC")

    def test_duplicate_state_is_an_error(self):
        d = minimal_doc()
        d["places"].append(place("st-ca-2", state="CA"))
        self.assertFails(d, "duplicate state CA")

    def test_unknown_state_is_an_error(self):
        d = minimal_doc()
        d["places"].append(place("st-zz", state="ZZ"))
        self.assertFails(d, "unknown state")

    # The app cleans text (drops invisible/format characters, turns \t \r \n
    # into spaces) before it checks it; CI must reject what the app rejects.
    def test_banned_word_hidden_by_soft_hyphen_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["who"] = "Free ca\u00adsh for everyone"
        self.assertFails(d, "banned wording")

    def test_invisible_only_text_is_empty(self):
        d = minimal_doc()
        find(d, "st-ca")["need"] = "\u200b"
        self.assertFails(d, "need must be a non-empty string")

    def test_banned_phrase_split_by_line_break_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["who"] = "Not free\r\nmoney"
        self.assertFails(d, "banned wording")

    def test_float_schema_version_is_an_error(self):
        d = minimal_doc()
        d["schemaVersion"] = 1.0
        self.assertFails(d, "schemaVersion must be")

    def test_http_url_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["url"] = "http://sco.ca.gov/"
        self.assertFails(d, "url not https")

    def test_bad_source_url_is_an_error(self):
        for bad in ("http://example.gov/", "https://10.0.0.1/", "https://user@example.gov/", "https://"):
            d = minimal_doc()
            find(d, "st-ca")["sourceUrl"] = bad
            self.assertFails(d, "sourceUrl")

    def test_ip_host_and_long_url_are_errors(self):
        d = minimal_doc()
        find(d, "st-ca")["url"] = "https://192.168.1.1/x"
        self.assertFails(d, "url")
        d = minimal_doc()
        find(d, "st-ca")["url"] = "https://example.gov/" + "a" * 2048
        self.assertFails(d, "url")

    def test_federal_with_state_code_is_an_error(self):
        d = minimal_doc()
        find(d, "missingmoney")["state"] = "CA"
        self.assertFails(d, "federal place must have state null")

    def test_state_place_without_code_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["state"] = None
        self.assertFails(d, "unknown state")

    def test_unknown_scope_is_an_error(self):
        d = minimal_doc()
        find(d, "missingmoney")["scope"] = "national"
        self.assertFails(d, "scope")

    def test_unknown_status_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["status"] = "broken"
        self.assertFails(d, "status")

    def test_moved_and_down_are_allowed(self):
        d = minimal_doc()
        find(d, "st-ca")["status"] = "moved"
        find(d, "st-ny")["status"] = "down"
        self.assertEqual(self.errors(d), [])

    def test_banned_words_are_errors(self):
        d = minimal_doc()
        find(d, "st-ca")["who"] = "Scan your name"
        self.assertFails(d, "st-ca: who has banned wording")
        d = minimal_doc()
        find(d, "st-ny")["title"] = "Official refunds"
        self.assertFails(d, "st-ny: title has banned wording")
        for text in ("Find your money", "free money", "$120 owed to you", "Search your name", "Get cash"):
            d = minimal_doc()
            find(d, "st-tx")["need"] = text
            self.assertFails(d, "st-tx: need has banned wording")

    def test_official_site_is_allowed(self):
        for text in (
            "Check on the official site.",
            "Links go to official sites.",
            "Use the official website.",
            "Searching and claiming is free on official sites.",
        ):
            d = minimal_doc()
            find(d, "st-ca")["need"] = text
            self.assertEqual(self.errors(d), [], text)

    def test_future_last_verified_is_an_error(self):
        d = minimal_doc()
        find(d, "st-ca")["lastVerified"] = "2026-12-03"
        self.assertFails(d, "lastVerified")
        d = minimal_doc()
        find(d, "st-ca")["lastVerified"] = "2026-13-01"
        self.assertFails(d, "lastVerified")

    def test_duplicate_and_bad_ids_are_errors(self):
        d = minimal_doc()
        find(d, "pbgc-pensions")["id"] = "missingmoney"
        self.assertFails(d, "duplicate id")
        for bad in ("Has-Caps", "has space", "x" * 41, ""):
            d = minimal_doc()
            find(d, "missingmoney")["id"] = bad
            self.assertFails(d, "id must match")

    def test_federal_order_must_be_unique_non_negative_int(self):
        d = minimal_doc()
        find(d, "pbgc-pensions")["order"] = 0
        self.assertFails(d, "duplicate federal order 0")
        for bad in (-1, 1.5, "1", True):
            d = minimal_doc()
            find(d, "pbgc-pensions")["order"] = bad
            self.assertFails(d, "order")

    def test_text_limits(self):
        for key, limit in (("title", 60), ("who", 120), ("need", 160)):
            d = minimal_doc()
            find(d, "st-ca")[key] = "a" * (limit + 1)
            self.assertFails(d, f"{key} longer than {limit}")
            d = minimal_doc()
            find(d, "st-ca")[key] = "  "
            self.assertFails(d, f"{key} must be")

    def test_missing_and_unknown_keys(self):
        d = minimal_doc()
        del find(d, "st-ca")["need"]
        self.assertFails(d, "missing keys")
        d = minimal_doc()
        find(d, "st-ca")["extra"] = 1
        self.assertFails(d, "unknown keys")

    def test_root_rules(self):
        d = minimal_doc()
        d["schemaVersion"] = 2
        self.assertFails(d, "schemaVersion")
        d = minimal_doc()
        d["generatedAt"] = "2026-12-01"
        self.assertFails(d, "generatedAt")
        d = minimal_doc()
        d["generatedAt"] = "2026-12-05T00:00:00Z"
        self.assertFails(d, "generatedAt")
        d = minimal_doc()
        d["places"] = {}
        self.assertFails(d, "places")
        self.assertFails([], "root")


class MainTest(unittest.TestCase):
    def run_main(self, doc):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "places.json"
            path.write_text(json.dumps(doc), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = validate.main(["validate.py", str(path), "--today", "2026-12-02"])
        return code, out.getvalue()

    def test_main_passes_with_summary(self):
        code, out = self.run_main(minimal_doc())
        self.assertEqual(code, 0)
        self.assertIn("places: states=51 federal=2", out)

    def test_main_fails_with_error_lines(self):
        d = minimal_doc()
        d["places"] = [p for p in d["places"] if p["state"] != "DC"]
        code, out = self.run_main(d)
        self.assertEqual(code, 1)
        self.assertIn("error: root: missing state DC", out)

    def test_main_rejects_non_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "places.json"
            path.write_text("{not json", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = validate.main(["validate.py", str(path)])
        self.assertEqual(code, 1)
        self.assertIn("error: file:", out.getvalue())


if __name__ == "__main__":
    unittest.main()
