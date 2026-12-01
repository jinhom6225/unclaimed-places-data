"""Validate places.json for the Unclaimed tab of Class Action Deadline Alerts.

Usage:  python3 -I tools/validate.py places.json [--today YYYY-MM-DD]
Exit 0 when the file passes (prints "places: states=51 federal=N"), 1 when it
has errors (one "error: <id>: <reason>" line each), 2 on usage errors.
Standard library only.

The rules mirror the app's parsePlaces (plan Task 1.1 / 2.2). The app rejects
the whole document when any record is wrong (D-H10), so this script is just
as strict and a bad file never reaches Pages.

"today" defaults to the Seoul calendar date: lastVerified is written as the
Seoul date of the check, and the Seoul date is never behind the UTC date the
Actions runner uses.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

MAX_FILE_BYTES = 256 * 1024
SCHEMA_VERSION = 1
SEOUL = _dt.timezone(_dt.timedelta(hours=9))
# generatedAt may run ahead of "today" by at most this much (app kMaxGeneratedAtSkew).
MAX_GENERATED_AT_SKEW = _dt.timedelta(days=1)

# 50 states + DC, ordered by name. Same codes, names and order as the app's
# kUsStates (lib/domain/unclaimed/us_states.dart).
US_STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}
US_STATE_CODES = tuple(US_STATES)

SCOPES = ("state", "federal")
STATUSES = ("ok", "moved", "down")
PLACE_KEYS = frozenset(
    {"id", "scope", "state", "order", "title", "who", "need", "url", "sourceUrl", "lastVerified", "status"}
)
TEXT_LIMITS = {"title": 60, "who": 120, "need": 160}

ID_RE = re.compile(r"[a-z0-9-]{1,40}\Z")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")
GENERATED_AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")

# Same link rule as benefit-calendar-data (the app's safeHttpsHost), with no
# host allow-list: https, a bare ASCII host name, not an IP, <= 2048 chars.
MAX_URL_LENGTH = 2048
URL_AUTHORITY_RE = re.compile(r"https://([A-Za-z0-9.-]+)(?=[/?#]|\Z)")
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+\Z")
IPV4_LAST_LABEL_RE = re.compile(r"(?:[0-9]+|0x[0-9a-f]*)\Z")
UNSAFE_URL_CHARS_RE = re.compile(r"[\x00-\x20\x7f\\]")

# The app's bannedWord (lib/data/validation/banned_words.dart after Task 2.2):
# "official" only before "site(s)"/"website(s)" (optionally "settlement ..."),
# plus free money, get paid, cash, owed to you, guarantee, find your money,
# scan, search your name.
_SEP = r"[ \t\n ]+"
BANNED_RE = re.compile(
    rf"\bofficial\b(?!{_SEP}(?:settlement{_SEP})?(?:site|website)s?\b)"
    rf"|\bfree{_SEP}money\b"
    rf"|\bget(?:s|ting)?{_SEP}paid\b"
    r"|\bcash\b"
    rf"|\bowed{_SEP}to{_SEP}you\b"
    r"|\bguarantee(?:d|s)?\b"
    rf"|\bfind{_SEP}your{_SEP}money\b"
    r"|\bscan\b"
    rf"|\bsearch{_SEP}your{_SEP}name\b",
    re.IGNORECASE,
)


# Same cleaning as the app's cleanText (lib/data/parsing, _controls/_breaks):
# drop invisible and format characters, turn tab/CR/LF into spaces. Checks
# run on the cleaned text so CI rejects exactly what the app rejects.
_CONTROLS = re.compile(
    "[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F-\u009F\u00AD\u034F"
    "\u061C\u180E\u200B\u200E\u200F\u2028\u2029\u202A-\u202E\u2060-\u2064"
    "\u2066-\u2069\uFEFF\uFFF9-\uFFFB\U000E0000-\U000E007F\ud800-\udfff]"
)
_BREAKS = re.compile("[\t\n\r]")


def clean_text(text: str) -> str:
    return _BREAKS.sub(" ", _CONTROLS.sub("", text))


def banned_word(text: str) -> str | None:
    match = BANNED_RE.search(text)
    return match.group(0) if match else None


def seoul_today(now: _dt.datetime | None = None) -> _dt.date:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return now.astimezone(SEOUL).date()


def parse_date(value: object) -> _dt.date | None:
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return _dt.date.fromisoformat(value)
    except ValueError:
        return None


def safe_https_host(url: str) -> str | None:
    """The lowercased host of a plain https link, or None."""
    if len(url) > MAX_URL_LENGTH:
        return None
    match = URL_AUTHORITY_RE.match(url)
    if match is None:
        return None
    host = match.group(1).lower()
    if not HOST_RE.match(host):
        return None
    if IPV4_LAST_LABEL_RE.match(host.rsplit(".", 1)[-1]):
        return None
    return host


def url_problem(key: str, url: object) -> str | None:
    if not isinstance(url, str) or not url:
        return f"{key} must be a non-empty string"
    if not url.startswith("https://"):
        return f"{key} not https: {url!r}"
    if not url.isascii() or UNSAFE_URL_CHARS_RE.search(url):
        return f"{key} has unsafe characters: {url!r}"
    if safe_https_host(url) is None:
        return f"{key} has no plain host or is too long: {url[:80]!r}"
    return None


def text_problems(key: str, value: object) -> list[str]:
    if not isinstance(value, str) or not clean_text(value).strip():
        return [f"{key} must be a non-empty string"]
    text = clean_text(value)
    problems = []
    limit = TEXT_LIMITS[key]
    if len(text) > limit:
        problems.append(f"{key} longer than {limit} chars ({len(text)})")
    word = banned_word(text)
    if word is not None:
        problems.append(f"{key} has banned wording {word!r}")
    return problems


def place_problems(place: dict, today: _dt.date) -> list[str]:
    problems = []
    missing = PLACE_KEYS - set(place)
    extra = set(place) - PLACE_KEYS
    if missing:
        problems.append(f"missing keys {sorted(missing)}")
    if extra:
        problems.append(f"unknown keys {sorted(extra)}")
    pid = place.get("id")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        problems.append("id must match [a-z0-9-]{1,40}")
    scope = place.get("scope")
    if scope not in SCOPES:
        problems.append(f"scope must be one of {SCOPES}")
    elif scope == "state" and place.get("state") not in US_STATES:
        problems.append(f"unknown state {place.get('state')!r}")
    elif scope == "federal" and place.get("state") is not None:
        problems.append("federal place must have state null")
    order = place.get("order")
    if isinstance(order, bool) or not isinstance(order, int) or order < 0:
        problems.append("order must be an integer >= 0")
    for key in TEXT_LIMITS:
        problems.extend(text_problems(key, place.get(key)))
    for key in ("url", "sourceUrl"):
        problem = url_problem(key, place.get(key))
        if problem is not None:
            problems.append(problem)
    verified = parse_date(place.get("lastVerified"))
    if verified is None:
        problems.append("lastVerified must be YYYY-MM-DD")
    elif verified > today:
        problems.append(f"lastVerified {verified} is in the future")
    if place.get("status") not in STATUSES:
        problems.append(f"status must be one of {STATUSES}")
    return problems


def root_problems(doc: dict, today: _dt.date) -> list[str]:
    problems = []
    extra = set(doc) - {"schemaVersion", "generatedAt", "places"}
    if extra:
        problems.append(f"unknown keys {sorted(extra)}")
    if type(doc.get("schemaVersion")) is not int or doc.get("schemaVersion") != SCHEMA_VERSION:
        problems.append(f"schemaVersion must be {SCHEMA_VERSION}")
    generated = doc.get("generatedAt")
    if not isinstance(generated, str) or not GENERATED_AT_RE.match(generated):
        problems.append("generatedAt must be YYYY-MM-DDTHH:MM:SSZ")
    else:
        try:
            stamp = _dt.datetime.fromisoformat(generated.replace("Z", "+00:00"))
        except ValueError:
            problems.append("generatedAt is not a real time")
        else:
            end_of_today = _dt.datetime.combine(today + _dt.timedelta(days=1), _dt.time(), SEOUL)
            if stamp > end_of_today + MAX_GENERATED_AT_SKEW:
                problems.append(f"generatedAt {generated} is in the future")
    return problems


def set_problems(places: list) -> list[str]:
    problems = []
    ids = [p.get("id") for p in places if isinstance(p, dict)]
    for dup in sorted({i for i in ids if isinstance(i, str) and ids.count(i) > 1}):
        problems.append(f"duplicate id {dup}")
    states = [p.get("state") for p in places if isinstance(p, dict) and p.get("scope") == "state"]
    for code in US_STATE_CODES:
        count = states.count(code)
        if count == 0:
            problems.append(f"missing state {code}")
        elif count > 1:
            problems.append(f"duplicate state {code}")
    orders = [p.get("order") for p in places if isinstance(p, dict) and p.get("scope") == "federal"]
    for dup in sorted({o for o in orders if isinstance(o, int) and orders.count(o) > 1}):
        problems.append(f"duplicate federal order {dup}")
    return problems


def validate(doc: object, today: _dt.date) -> list[str]:
    """Every problem as "<id>: <reason>" ("root" for document-wide ones)."""
    if not isinstance(doc, dict):
        return ["root: document must be an object"]
    errors = [f"root: {p}" for p in root_problems(doc, today)]
    places = doc.get("places")
    if not isinstance(places, list) or not places:
        return errors + ["root: places must be a non-empty list"]
    for index, place in enumerate(places):
        if not isinstance(place, dict):
            errors.append(f"places[{index}]: must be an object")
            continue
        pid = place.get("id")
        where = pid if isinstance(pid, str) and pid else f"places[{index}]"
        errors.extend(f"{where}: {p}" for p in place_problems(place, today))
    errors.extend(f"root: {p}" for p in set_problems(places))
    return errors


def load(path: Path) -> tuple[object, list[str]]:
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        return None, [f"file: {len(raw)} bytes is over the {MAX_FILE_BYTES} byte limit"]
    try:
        return json.loads(raw.decode("utf-8")), []
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return None, [f"file: not valid UTF-8 JSON ({exc})"]


def summary(doc: dict) -> str:
    places = doc["places"]
    states = sum(1 for p in places if p["scope"] == "state")
    federal = sum(1 for p in places if p["scope"] == "federal")
    return f"places: states={states} federal={federal}"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="validate.py", description="Validate places.json")
    parser.add_argument("path", type=Path)
    parser.add_argument("--today", type=_dt.date.fromisoformat, default=None)
    try:
        args = parser.parse_args(argv[1:])
    except SystemExit:
        return 2
    if not args.path.is_file():
        print(f"file not found: {args.path}", file=sys.stderr)
        return 2
    doc, errors = load(args.path)
    if not errors:
        errors = validate(doc, args.today or seoul_today())
    for error in errors:
        print(f"error: {error}")
    if errors:
        return 1
    print(summary(doc))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
