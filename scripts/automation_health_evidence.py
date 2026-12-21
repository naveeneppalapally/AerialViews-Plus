"""Bounded read-only GitHub and evidence adapters for AerialViews+ automation."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
import ssl
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
import zlib

from scripts.verify_connected_test_results import DEFAULT_FORBIDDEN_CLASSES, DEFAULT_REQUIRED_CLASSES

REPO = "naveeneppalapally/AerialViews-Plus"
REPO_ID = 1177138810
API_PATH = f"/repos/{REPO}"
API = "https://api.github.com"
GET_LIMIT = 2 * 1024**2
ARTIFACT_LIMIT = 16 * 1024**2
XML_LIMIT = 2 * 1024**2
SOAK = "com.neilturner.aerialviews.ui.screensaver.PlaybackSoakTest"


class Unavailable(RuntimeError):
    """Evidence retrieval could not be established; do not turn this into a confirmed failure."""


class Missing(ValueError):
    """A requested public result is missing, distinct from an API outage."""


class Invalid(ValueError):
    """The retrieved evidence fails a fixed schema or trust check."""


def positive_id(value):
    return type(value) is int and 0 < value < 2**53


def utc_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value):
        raise Invalid("Invalid UTC timestamp")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Invalid("Invalid UTC timestamp") from None


def _bounded(response, limit):
    declared = response.headers.get("Content-Length")
    if declared is not None and (not declared.isdecimal() or int(declared) > limit):
        raise Unavailable("Response exceeds the byte limit")
    result = response.read(limit + 1)
    if len(result) > limit:
        raise Unavailable("Response exceeds the byte limit")
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    """Fixed repository, authenticated API GETs, no mutating method or ambient proxy."""

    def __init__(self, token=None, *, opener=None, sleep=time.sleep, clock=time.monotonic,
                 request_limit=125, time_limit=165):
        self.token = token
        self.open = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        ).open
        self.sleep = sleep
        self.rate_limited = False
        self.clock = clock
        self.deadline = clock() + time_limit
        self.remaining = request_limit

    def _fetch(self, url, *, limit, authenticated, missing=False, allow_location=False):
        headers = {"User-Agent": "AerialViews-Automation-Audit", "Accept": "application/vnd.github+json"}
        if authenticated:
            headers["X-GitHub-Api-Version"] = "2022-11-28"
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
        if self.rate_limited:
            raise Unavailable("GitHub rate limit")
        for attempt in range(2):
            seconds = self.deadline - self.clock()
            if self.remaining <= 0 or seconds < 1:
                raise Unavailable("GitHub monitoring budget exhausted")
            self.remaining -= 1
            try:
                with self.open(urllib.request.Request(url, headers=headers, method="GET"), timeout=min(seconds, 8)) as response:
                    return _bounded(response, limit)
            except urllib.error.HTTPError as error:
                code = error.code
                retry_after = error.headers.get("Retry-After", "")
                exhausted = error.headers.get("X-RateLimit-Remaining") == "0"
                if allow_location and code in {301, 302, 303, 307, 308}:
                    where = error.headers.get("Location", "")
                    error.close()
                    return where
                error.close()
                if code == 404 and missing:
                    raise Missing("Expected evidence is unavailable") from None
                if exhausted or code in {403, 429} and retry_after:
                    self.rate_limited = True
                    raise Unavailable("GitHub rate limit") from None
                if code == 429:
                    self.rate_limited = True
                    raise Unavailable("GitHub rate limit") from None
                if attempt == 0 and code in {500, 502, 503, 504}:
                    self.sleep(0.75)
                    continue
                raise Unavailable(f"GitHub response HTTP {code}") from None
            except (OSError, ValueError) as error:
                if isinstance(error, (Missing, Invalid)):
                    raise
                if attempt == 0:
                    self.sleep(0.75)
                    continue
                raise Unavailable("GitHub or artifact storage could not be reached") from None
        raise Unavailable("GitHub could not be reached")

    @staticmethod
    def _api(path):
        if not path.startswith(API_PATH + "/") or not re.fullmatch(r"[A-Za-z0-9/_.?=&%+-]+", path):
            raise ValueError("Unapproved repository API path")
        p = urllib.parse.urlsplit(path)
        if p.scheme or p.netloc or ".." in p.path.split("/"):
            raise ValueError("Unapproved repository API path")
        return API + path

    def json(self, path, *, missing=False):
        raw = self._fetch(self._api(path), limit=GET_LIMIT, authenticated=True, missing=missing)
        try:
            return json.loads(raw)
        except (UnicodeError, ValueError):
            raise Unavailable("Unexpected GitHub JSON response") from None

    def pages(self, path, field=None, *, count=50, cap=3, stop=None):
        """Bounded pages. Never follow an untrusted Link URL."""
        rows = []
        total = None
        consistent = True
        for page in range(1, cap + 1):
            sep = "&" if "?" in path else "?"
            try:
                data = self.json(f"{path}{sep}per_page={count}&page={page}")
            except Unavailable:
                if rows:
                    return rows, False
                raise
            if field is not None:
                rows_page = data.get(field) if isinstance(data, dict) else None
                reported = data.get("total_count") if isinstance(data, dict) else None
                # Actions object envelopes require a nonnegative integer total on *each*
                # page. Keep usable rows (e.g. a confirmed failure), never infer absence or
                # recovery from a short malformed page. Plain issue arrays have no count.
                if type(reported) is not int or reported < 0:
                    consistent = False
                else:
                    consistent &= total is None or total == reported
                    total = reported
            else:
                rows_page = data
            if not isinstance(rows_page, list) or len(rows_page) > count or not all(isinstance(x, dict) for x in rows_page):
                raise Unavailable("Unexpected GitHub page shape")
            rows.extend(rows_page)
            if consistent and total == len(rows):
                return rows, True
            if len(rows_page) < count:
                return rows, consistent and total is None
            if stop and stop(rows_page):
                return rows, consistent and (total is None or len(rows) <= total)
        return rows, False

    def download(self, path, limit):
        result = self._fetch(self._api(path), limit=limit, authenticated=True, missing=True, allow_location=True)
        if isinstance(result, bytes):
            return result
        try:
            url = urllib.parse.urlsplit(result)
            host = url.hostname or ""
            safe_storage = (host.endswith(".blob.core.windows.net")
                            or host == "pipelines.actions.githubusercontent.com"
                            or host.endswith(".actions.githubusercontent.com"))
            if len(result) > 8192 or url.scheme != "https" or url.port not in (None, 443) or url.username or url.password or not safe_storage:
                raise Unavailable("Unexpected artifact storage location")
        except ValueError:
            raise Unavailable("Invalid artifact storage location") from None
        # Signed storage URL only; do not send the GitHub token or follow another redirect.
        return self._fetch(result, limit=limit, authenticated=False, missing=True)


@dataclass(frozen=True)
class Evidence:
    summary: str
    executed: int | None = None
    failures: int = 0
    skipped: int = 0


def stats_evidence(document, now):
    if not isinstance(document, dict) or document.get("encoding") != "base64":
        raise Invalid("Invalid stats file envelope")
    encoded = document.get("content")
    if not isinstance(encoded, str) or len(encoded) > 128 * 1024:
        raise Invalid("Invalid stats file envelope")
    try:
        stats = json.loads(base64.b64decode("".join(encoded.splitlines()), validate=True))
    except (UnicodeError, ValueError):
        raise Invalid("Stats file is not valid JSON") from None
    if not isinstance(stats, dict) or type(stats.get("schemaVersion")) is not int or stats["schemaVersion"] != 1:
        raise Invalid("Unsupported stats schema")
    by_release = stats.get("byRelease")
    total = stats.get("apkDownloads")
    if (
        not isinstance(by_release, dict) or not 1 <= len(by_release) <= 1000
        or any(not 1 <= len(k) <= 128 or type(v) is not int or not 0 <= v < 2**53 for k, v in by_release.items())
        or type(total) is not int or not 0 <= total < 2**53 or sum(by_release.values()) != total
        or stats.get("excludesDrafts") is not True or stats.get("excludesPrereleases") is not True
        or stats.get("message") != str(total)
    ):
        raise Invalid("Stats counts or release filters are invalid")
    changed = utc_time(stats.get("updatedAt"))
    if changed > now + timedelta(minutes=10):
        raise Invalid("Stats update timestamp is in the future")
    return total, changed


def tv_evidence(raw, *, soak=False):
    if len(raw) > ARTIFACT_LIMIT:
        raise Unavailable("TV diagnostic ZIP is too large for safe inspection")
    found = set()
    seen = set()
    total = executed = failed = skipped = size = 0
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            if len(archive.infolist()) > 2000:
                raise Invalid("Too many entries in TV diagnostic ZIP")
            for member in archive.infolist():
                name = member.filename
                if not re.search(r"(?:^|/)androidTest-results/connected/.+\.xml$", name):
                    continue
                path = PurePosixPath(name)
                size += member.file_size
                if (name in seen or path.is_absolute() or ".." in path.parts or "\\" in name or "\0" in name
                    or stat.S_ISLNK(member.external_attr >> 16) or member.flag_bits & 1
                    or size > XML_LIMIT or len(seen) >= 24
                    or member.file_size > 250 * max(1, member.compress_size)):
                    raise Invalid("Unsafe or oversized TV JUnit evidence")
                seen.add(name)
                xml = archive.read(member)
                # Reject both declarations and UTF-16/32 to fail closed before parsing entity syntax.
                if b"\0" in xml or re.search(br"<!\s*(?:doctype|entity)\b", xml, re.I):
                    raise Invalid("Unapproved XML declaration")
                root = ET.fromstring(xml)
                suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite")) if root.tag == "testsuites" else []
                if not suites:
                    raise Invalid("JUnit XML contains no suites")
                for suite in suites:
                    tests = list(suite.findall("testcase"))
                    actual_failed = sum(t.find("failure") is not None for t in tests)
                    actual_error = sum(t.find("error") is not None for t in tests)
                    actual_skip = sum(t.find("skipped") is not None for t in tests)
                    for field, value in (("tests", len(tests)), ("failures", actual_failed),
                                         ("errors", actual_error), ("skipped", actual_skip)):
                        declared = suite.get(field)
                        if declared is not None and (not declared.isdecimal() or int(declared) != value):
                            raise Invalid("JUnit counts disagree with recorded test cases")
                    total += len(tests)
                    failed += actual_failed + actual_error
                    skipped += actual_skip
                    if total > 6000:
                        raise Invalid("Too many JUnit test cases")
                    for test in tests:
                        if test.find("skipped") is None:
                            executed += 1
                            found.add(test.get("classname", ""))
    except (ET.ParseError, zipfile.BadZipFile, RuntimeError, NotImplementedError, UnicodeError, OverflowError, EOFError, zlib.error) as error:
        if isinstance(error, (Invalid, Unavailable)):
            raise
        raise Invalid("Unreadable TV JUnit evidence") from None
    if not seen:
        raise Missing("Connected-test XML is missing from the TV artifact")
    if not total:
        raise Invalid("No emulator tests executed (empty discovery)")
    if not executed:
        return Evidence(f"0 executed, {failed} failed, {skipped} skipped", 0, failed, skipped)
    required = {SOAK} if soak else set(DEFAULT_REQUIRED_CLASSES)
    forbidden = ({*DEFAULT_FORBIDDEN_CLASSES} - {SOAK}) if soak else set(DEFAULT_FORBIDDEN_CLASSES)
    if required - found or found & forbidden:
        raise Invalid("Required deterministic playback tests did not execute, or excluded tests ran")
    return Evidence(f"{executed} executed, {failed} failed, {skipped} skipped", executed, failed, skipped)


def failure_cause(log, *, window=None):
    """High-confidence advisory only. Never echo the supplied log."""
    if window:
        # GitHub logs have fractional seconds but step times have only whole
        # seconds. Exclude both boundary seconds shared with adjacent steps.
        start, end = window
        selected = []
        for line in log.splitlines():
            stamp = re.match(rb"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s", line)
            if stamp and start < utc_time(stamp[1].decode("ascii") + "Z") < end:
                selected.append(line)
        log = b"\n".join(selected)
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", log.decode("utf-8", "replace")).lower()
    if re.search(r"assertion(?:error|failed)|tests? failed|compilation error|\bcatalog\b[^\n]{0,48}(?:invalid|failed)|signature verification|invalid attestation", text):
        return "code_test_or_integrity"
    # Gradle sometimes prints the repository URL and the nested transport error on
    # consecutive indented lines. Require bounded association with a trusted repository.
    trusted = re.compile(r"https?://(?:repo\.maven\.apache\.org|repo1\.maven\.org|plugins\.gradle\.org|dl\.google\.com)(?=[/:])")
    lines = [re.sub(r"^\d{4}-\d\d-\d\dt[0-9:.]+z\s?", "", line) for line in text.splitlines()]
    for index, line in enumerate(lines):
        hit = trusted.search(line)
        if not hit:
            continue
        detail = line[hit.start():]
        for continuation in lines[index+1:index+4]:
            if not re.match(r"^\s*(?:>\s*|received status code|could not |connect(?:ion)? timed out|temporary failure|\([^()]*\))", continuation):
                break
            detail += " " + continuation.strip()
        detail = detail[:640]
        if re.search(r"(?:status code|http(?: error)?)\s*:?\s*429\b|too many requests", detail):
            return "dependency_rate_limit"
        if re.search(r"connect(?:ion)? timed out|temporary failure in name resolution|unknownhostexception", detail):
            return "dependency_connection"
    if re.search(r"emulator (?:failed to boot|boot timed out)|the hosted runner encountered an error", text):
        return "runner_startup"
    return "unknown_failure"
