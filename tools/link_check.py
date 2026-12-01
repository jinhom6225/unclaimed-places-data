"""Weekly link check for places.json (plan Task 1.3, D-H12).

Every unique url and sourceUrl gets a HEAD request (10 s); 405/501 falls back
to GET without reading the body. Redirects are followed up to 5 times and
the final host is recorded. A failed request is retried once. Only status
codes and hosts are looked at, never page content.

Kinds: ok (2xx) · redirect (3xx left after 5 hops) · blocked (401, 403, 429
and any other 4xx such as NAIC's 405) · missing (404, 410) · error (5xx,
network, timeout).

What is reported (one line each):
  - missing / error: every run until fixed, even when the baseline agrees
  - anything else: only when its kind or final host differs from the
    baseline, or the URL is new or gone

Usage:
  python3 -I tools/link_check.py places.json [--baseline state/link_baseline.json]
      [--message-file PATH] [--write-baseline]
Exit 0 after a check (with or without changes), 1 when places.json cannot
be read. The Telegram text ("[Unclaimed] 링크 변화 N건" + lines, at most
MAX_MESSAGE_CHARS characters) is written to --message-file only when there
is something to report; the workflow sends nothing when the file is absent.
--write-baseline stores this run's kinds and hosts as the new baseline.
"""

from __future__ import annotations

import argparse
import http.client
import json
import ssl
import sys
from pathlib import Path
from typing import Callable
from urllib.parse import quote, urljoin, urlsplit

# The plan's generic name, in the usual "compatible" bot form: com.ohio.gov
# answers a bare "unclaimed-places-link-check/1.0" with 404 but this form
# with 200 (checked 2026-12-02).
USER_AGENT = "Mozilla/5.0 (compatible; unclaimed-places-link-check/1.0)"
TIMEOUT_SECONDS = 10
MAX_REDIRECTS = 5
MAX_MESSAGE_CHARS = 3000
DEFAULT_BASELINE = Path("state/link_baseline.json")
REPEATING_KINDS = ("missing", "error")

Request = Callable[[str, str], "tuple[int, str | None]"]
Fetch = Callable[[str], "tuple[int, str]"]


def classify(status: int) -> str:
    if 200 <= status < 300:
        return "ok"
    if 300 <= status < 400:
        return "redirect"
    if status in (404, 410):
        return "missing"
    if 400 <= status < 500:
        return "blocked"
    return "error"


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def http_request(method: str, url: str) -> tuple[int, str | None]:
    """One request, no redirect following; returns (status, Location)."""
    parts = urlsplit(url)
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, parts.port, timeout=TIMEOUT_SECONDS, context=ssl.create_default_context()
        )
    elif parts.scheme == "http":
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=TIMEOUT_SECONDS)
    else:
        raise ValueError(f"unsupported scheme {parts.scheme!r}")
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    try:
        conn.request(method, path, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        response = conn.getresponse()
        return response.status, response.getheader("Location")
    finally:
        conn.close()  # the body is never read


# Characters left as they are when a redirect target is re-encoded: URL
# delimiters, sub-delimiters and "%" (already-encoded text stays the same).
_URL_SAFE = ":/?#[]@!$&'()*+,;=%~"


def next_url(current: str, location: str) -> str:
    """The absolute redirect target with spaces and other unsafe bytes
    percent-encoded (some bot shields echo the User-Agent into Location)."""
    return quote(urljoin(current, location.strip()), safe=_URL_SAFE)


def fetch_status(url: str, request: Request = http_request) -> tuple[int, str]:
    """(final status, final host); (0, "") on a network error."""
    current = url
    try:
        for hops in range(MAX_REDIRECTS + 1):
            status, location = request("HEAD", current)
            if status in (405, 501):
                status, location = request("GET", current)
            if 300 <= status < 400 and location and hops < MAX_REDIRECTS:
                current = next_url(current, location)
                continue
            return status, host_of(current)
    except (OSError, http.client.HTTPException, ValueError):
        return 0, ""
    return status, host_of(current)  # pragma: no cover - loop always returns


def check_all(urls: list[str], fetch: Fetch = fetch_status) -> dict[str, dict[str, str]]:
    results = {}
    for url in urls:
        status, host = fetch(url)
        if classify(status) == "error":
            status, host = fetch(url)  # one retry
        results[url] = {"kind": classify(status), "finalHost": host}
    return results


def collect_urls(doc: dict) -> tuple[list[str], dict[str, list[str]]]:
    """Unique url/sourceUrl values in file order, and the place ids using each."""
    urls: list[str] = []
    ids: dict[str, list[str]] = {}
    for place in doc["places"]:
        for key in ("url", "sourceUrl"):
            url = place[key]
            if url not in ids:
                urls.append(url)
                ids[url] = []
            if place["id"] not in ids[url]:
                ids[url].append(place["id"])
    return urls, ids


def _line(kind: str, url: str, ids: dict[str, list[str]], note: str) -> str:
    who = ",".join(ids.get(url, [])) or "-"
    return f"[{kind}] {who} {url} ({note})"


def compare(
    baseline: dict[str, dict[str, str]],
    results: dict[str, dict[str, str]],
    ids: dict[str, list[str]] | None = None,
) -> list[str]:
    ids = ids or {}
    lines = []
    for url, now in results.items():
        before = baseline.get(url)
        kind, host = now["kind"], now["finalHost"]
        if before is None:
            lines.append(_line(kind, url, ids, f"new, host {host or '-'}"))
        elif kind in REPEATING_KINDS:
            lines.append(_line(kind, url, ids, f"was {before['kind']}"))
        elif before["kind"] != kind:
            lines.append(_line(kind, url, ids, f"was {before['kind']}"))
        elif before["finalHost"] != host:
            lines.append(_line(kind, url, ids, f"host {before['finalHost'] or '-'} -> {host or '-'}"))
    for url in baseline:
        if url not in results:
            lines.append(_line("removed", url, ids, "no longer in places.json"))
    return lines


def build_message(lines: list[str]) -> str:
    """Header plus whole lines, cut to MAX_MESSAGE_CHARS with a "…외 N건" tail."""
    header = f"[Unclaimed] 링크 변화 {len(lines)}건"
    out = [header]
    used = len(header)
    for index, line in enumerate(lines):
        rest = len(lines) - index
        tail = f"…외 {rest}건"
        reserve = 0 if rest == 1 else len(tail) + 1
        if used + 1 + len(line) + reserve > MAX_MESSAGE_CHARS:
            out.append(tail)
            break
        out.append(line)
        used += 1 + len(line)
    return "\n".join(out)


def read_baseline(path: Path) -> dict[str, dict[str, str]]:
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data.get("links", {})


def write_baseline(path: Path, results: dict[str, dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"schemaVersion": 1, "links": dict(sorted(results.items()))}
    path.write_text(json.dumps(body, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str], fetch: Fetch = fetch_status) -> int:
    parser = argparse.ArgumentParser(prog="link_check.py", description="Check places.json links")
    parser.add_argument("places", type=Path)
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--message-file", type=Path, default=None)
    parser.add_argument("--write-baseline", action="store_true")
    args = parser.parse_args(argv[1:])
    try:
        doc = json.loads(args.places.read_text(encoding="utf-8"))
        urls, ids = collect_urls(doc)
        baseline = read_baseline(args.baseline)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: cannot read input ({exc})")
        return 1
    results = check_all(urls, fetch=fetch)
    lines = compare(baseline, results, ids)
    counts: dict[str, int] = {}
    for entry in results.values():
        counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
    print(f"checked {len(results)} links: " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    for line in lines:
        print(line)
    if lines and args.message_file is not None:
        args.message_file.write_text(build_message(lines), encoding="utf-8")
    if not lines:
        print("no changes")
    if args.write_baseline:
        write_baseline(args.baseline, results)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
