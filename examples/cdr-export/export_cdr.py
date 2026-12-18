"""Export Webex Calling CDR Feed snapshots to JSON Lines."""

import argparse
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import ssl
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


HOSTS = {
    "us": "analytics-calling.webexapis.com",
    "eu": "analytics-calling-eu.webexapis.com",
    "in": "analytics-calling-in.webexapis.com",
    "au": "analytics-calling-au.webexapis.com",
}
FEED_PATH = "/v1/cdr_feed"
WINDOW = timedelta(hours=12)
ATTEMPTS = 4
MAX_RETRY_AFTER = 300
TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,3})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)
LINK_PARAM_PATTERN = r'\s*;\s*([^;\s=,]+)(?:\s*=\s*("(?:\\.|[^"\\])*"|[^,;\s"]+))?'
LINK_PARAM = re.compile(LINK_PARAM_PATTERN)
LINK_ENTRY = re.compile(r"\s*<([^<>]*)>((?:" + LINK_PARAM_PATTERN + r")*)\s*(?:,|$)")


class ExportError(Exception):
    """An error whose message can be displayed without revealing response data."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Pacer:
    def __init__(self, monotonic, sleep):
        self.monotonic = monotonic
        self.sleep = sleep
        self.last = {}

    def wait(self, paginated):
        spacing = 6.1 if paginated else 61.0
        previous = self.last.get(paginated)
        if previous is not None:
            remainder = previous + spacing - self.monotonic()
            if remainder > 0:
                self.sleep(remainder)
        self.last[paginated] = self.monotonic()


def timestamp(value):
    if not TIMESTAMP.fullmatch(value):
        raise argparse.ArgumentTypeError("use ISO 8601 with a timezone and up to three decimal places")
    try:
        format_string = "%Y-%m-%dT%H:%M:%S"
        if "." in value:
            format_string += ".%f"
        return datetime.strptime(value, format_string + "%z").astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("invalid timestamp") from None


def wire_timestamp(value):
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def location_names(value):
    names = [name.strip() for name in value.split(",")]
    if len(names) > 10 or not all(names):
        raise argparse.ArgumentTypeError("supply one to ten nonempty, comma-separated location names")
    return ",".join(names)


def following_page(headers, current, host):
    target = None
    for header in headers:
        position = 0
        while position < len(header):
            if not header[position:].strip():
                break
            entry = LINK_ENTRY.match(header, position)
            if entry is None:
                raise ExportError("The API returned an invalid Link header.")
            position = entry.end()
            for parameter in LINK_PARAM.finditer(entry.group(2)):
                name, value = parameter.groups()
                if name.lower() != "rel" or not value:
                    continue
                if "next" in value.strip('"').lower().split():
                    if target is not None:
                        raise ExportError("The API returned more than one next-page link.")
                    target = entry.group(1)
    if target is None:
        return None
    if not target or any(ord(char) <= 32 or ord(char) >= 127 for char in target):
        raise ExportError("The API returned an invalid next-page URL.")
    try:
        parts = urlsplit(urljoin(current, target))
    except ValueError:
        raise ExportError("The API returned an invalid next-page URL.") from None
    if (
        parts.scheme != "https"
        or parts.netloc.lower() not in (host, host + ":443")
        or parts.path != FEED_PATH
        or "#" in target
    ):
        raise ExportError("The API next-page URL is outside the selected regional CDR Feed.")
    return urlunsplit(("https", host, FEED_PATH, parts.query, ""))


def retry_after(value):
    if not value:
        return 0
    try:
        if value.strip().isascii() and value.strip().isdecimal():
            return int(value.strip())
        date = parsedate_to_datetime(value)
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return max(0, (date - datetime.now(timezone.utc)).total_seconds())
    except (OverflowError, TypeError, ValueError):
        return 0


def request_page(opener, url, token, paginated, pacer):
    for attempt in range(ATTEMPTS):
        pacer.wait(paginated)
        request = Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        try:
            with opener.open(request, timeout=60) as response:
                content = response.read()
                links = response.headers.get_all("Link", [])
            break
        except HTTPError as error:
            code = error.code
            delay = retry_after(error.headers.get("Retry-After")) if error.headers else 0
            error.close()
            if 300 <= code < 400:
                raise ExportError("The CDR Feed returned a redirect. Check the selected region.") from None
            if code == 401:
                raise ExportError("Webex rejected the access token (HTTP 401).") from None
            if code == 403:
                raise ExportError("Webex denied CDR Feed access (HTTP 403). Check the scope and role.") from None
            if code == 451:
                raise ExportError("Webex returned HTTP 451. Verify your organization's Calling data region.") from None
            if code not in (429, 500, 502, 503, 504) or attempt == ATTEMPTS - 1:
                raise ExportError(f"CDR Feed request failed (HTTP {code}).") from None
            if delay > MAX_RETRY_AFTER:
                raise ExportError("Webex asked for a retry in more than five minutes. Try again later.") from None
        except (OSError, HTTPException) as error:
            cause = error.reason if isinstance(error, URLError) else error
            if isinstance(cause, ssl.SSLError):
                raise ExportError("The secure connection to the regional CDR Feed failed.") from None
            if attempt == ATTEMPTS - 1:
                raise ExportError("The connection to the CDR Feed failed after retries.") from None
            delay = 0
        pacer.sleep(max(delay, 2 ** (attempt + 1)))

    try:
        payload = json.loads(content, parse_constant=reject_json_constant)
    except (ValueError, RecursionError):
        raise ExportError("The CDR Feed returned invalid JSON.") from None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not all(isinstance(record, dict) for record in items):
        raise ExportError("The CDR Feed response did not contain an items array of CDR objects.")
    return items, links


def reject_json_constant(_value):
    raise ValueError("Non-standard JSON numeric constant")


def records(opener, host, token, start, end, locations, pacer):
    position = start
    while position < end:
        window_end = position + min(WINDOW, end - position)
        params = {"startTime": wire_timestamp(position), "endTime": wire_timestamp(window_end)}
        if locations is not None:
            params["locations"] = locations
        url = urlunsplit(("https", host, FEED_PATH, urlencode(params), ""))
        visited = set()
        while url is not None:
            if url in visited:
                raise ExportError("The CDR Feed repeated a next-page URL.")
            paginated = bool(visited)
            visited.add(url)
            items, links = request_page(opener, url, token, paginated, pacer)
            yield from items
            url = following_page(links, url, host)
        position = window_end


def export(output, source):
    partial = output.with_name(output.name + ".partial")
    if os.path.lexists(output) or os.path.lexists(partial):
        raise ExportError("The output or its .partial file already exists. Choose a new output path.")
    fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    count = 0
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        for record in source:
            stream.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
            count += 1
        stream.flush()
        os.fsync(stream.fileno())

    # Windows rename refuses an existing destination. POSIX needs a hard link
    # for atomic publication with the same no-overwrite guarantee.
    if os.name == "nt":
        os.rename(partial, output)
    else:
        os.link(partial, output)
        try:
            partial.unlink()
        except OSError:
            print("Export complete. A redundant .partial file could not be removed.", file=sys.stderr)
    return count


def main(argv=None, *, opener=None, sleep=time.sleep, monotonic=time.monotonic, now=None):
    parser = argparse.ArgumentParser(description="Export a historical Webex Calling CDR Feed snapshot.")
    parser.add_argument("--region", choices=HOSTS, required=True, help="Calling data region of your organization")
    parser.add_argument("--start", type=timestamp, required=True, help="ISO 8601 start with timezone")
    parser.add_argument("--end", type=timestamp, required=True, help="ISO 8601 end with timezone")
    parser.add_argument("--locations", type=location_names, help="up to ten comma-separated Control Hub location names")
    parser.add_argument("--output", type=Path, required=True, help="new JSONL output path in an existing directory")
    args = parser.parse_args(argv)

    now = datetime.now(timezone.utc) if now is None else now
    if not args.start < args.end:
        parser.error("--start must be before --end")
    if args.start < now - timedelta(days=30):
        parser.error("--start must be within the last 30 days")
    if args.end > now - timedelta(minutes=5):
        parser.error("--end must be at least five minutes before the current time")
    token = os.environ.get("APP_ACCESS", "").strip()
    if not token or any(ord(char) <= 32 or ord(char) >= 127 for char in token):
        parser.error("set APP_ACCESS to your authorized Webex access token")

    try:
        opener = build_opener(NoRedirect()) if opener is None else opener
        source = records(opener, HOSTS[args.region], token, args.start, args.end, args.locations, Pacer(monotonic, sleep))
        count = export(args.output, source)
    except ExportError as error:
        print(f"Export failed. {error}", file=sys.stderr)
        return 1
    except FileExistsError:
        print("Export failed. The output or its .partial file already exists.", file=sys.stderr)
        return 1
    except OSError:
        print("Export failed. Check the output directory, permissions and available space.", file=sys.stderr)
        return 1
    except (ValueError, RecursionError):
        print("Export failed. A CDR or local argument could not be processed.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Export interrupted. Check the output directory for a .partial file.", file=sys.stderr)
        return 130
    print(f"Exported {count} records.")
    return 0


if __name__ == "__main__":
    sys.exit(main())