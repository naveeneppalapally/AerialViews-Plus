"""Owner-only triage preview. Read open issues; never take action on them."""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import sys

from scripts.automation_health_evidence import API, API_PATH, REPO, GitHub, Invalid, Unavailable, positive_id, utc_time

WEB = f"https://github.com/{REPO}/issues"
RULES = {
    "youtube-extraction": r"\b(newpipe(?:extractor)?|extractor|extraction)\b|\byoutube\b.{0,45}\b(stopped working|won.t play|not working|unplayable|403|429)\b",
    "playback-quality": r"\b(playback|buffer(?:ing)?|stutter\w*|picture quality|blurry|resolution|frame rate|hdr|audio sync)\b",
    "projectivy-wallpaper": r"\b(projectivy|wallpaper)\b",
    "catalog": r"\b(catalog(?:ue)?|approved segment|curated playlist)\b",
    "crash": r"\b(crash\w*|anr|force close[ds]?|not responding)\b",
    "device-compatibility": r"\b(incompatible|compatibility|unsupported device|only on|won.t run on|not supported on)\b",
    "installation-update": r"\b(install\w*|apk|update checker|app update|updat(?:e|ing) the app|cannot update)\b",
    "feature-request": r"\b(feature request|please add|could you add|please support|suggestion)\b",
    "question": r"\b(question|how (?:do|can|to)|where (?:can|is)|is it possible)\b|\?\s*$",
}
FIELDS = {
    "TV/device model": r"device(?: model)?|tv model",
    "Android version": r"android(?: tv)? version",
    "app version": r"(?:aerialviews\+? |app )version",
    "steps to reproduce": r"(?:steps to )?reproduce|reproduction steps",
}
HTML_COMMENTS = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
STOP = set("a an the it is on in and for from my does not with app tv youtube broken newpipe issue bug when after fails".split())


def field_value(body, names):
    # Accept the templates' heading + inline or next-line value, not the next heading.
    m = re.search(rf"(?im)^[ \t]*(?:\*\*|#{{1,6}} )?(?:{names})(?::\*\*|\*\*:|:|\*\*|(?=\n))[ \t]*(?:\r?\n[ \t]*)?([^\r\n]*)", body)
    if not m:
        return ""
    value = m[1].strip()
    if (not value or value.startswith(("**", "#", "[", "<"))
            or re.fullmatch(r"(?:n/?a|none|unknown|no response|not sure|[-?]+)", value, re.I)):
        return ""
    return value


def inspect(issue):
    body = HTML_COMMENTS.sub("", issue["body"] or "")
    # Headings, template prompts and fenced logs are not observations.
    prose = re.sub(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", " ", body, flags=re.S)
    prose = re.sub(r"(?m)^[ \t]*\*\*[^*\n]{1,100}\*\*|^[ \t]*#{1,6} [^\n]+", " ", prose)
    title = issue["title"]
    content = title + "\n" + prose
    categories = [key for key, pattern in RULES.items() if re.search(pattern, content, re.I)]
    # Keep blank feature/question template headings useful without classifying their boilerplate.
    if "**Describe the feature:**" in body and "feature-request" not in categories:
        categories.append("feature-request")
    if "**Your question:**" in body and "question" not in categories:
        categories.append("question")
    missing = []
    if ("feature-request" not in categories and ("question" not in categories or
            re.search(r"\b(crash\w*|fail\w*|buffering|stuttering|not working|freez\w*)\b", content, re.I))):
        present = {key for key, names in FIELDS.items() if field_value(body, names)}
        if re.search(r"\bandroid(?: tv)?\s*(?:version\s*)?\d{1,2}\b", prose, re.I):
            present.add("Android version")
        if re.search(r"\b(?:app|aerialviews\+?)\s+(?:v(?:ersion)?\s*)?\d+\.\d+", prose, re.I):
            present.add("app version")
        missing = [key for key in FIELDS if key not in present]
    words = set(re.findall(r"[a-z0-9]{2,}", title.lower())) - STOP
    symptom = None
    if "youtube-extraction" in categories:
        for group, pattern in (("HTTP 403", r"\b403\b"), ("HTTP 429", r"\b429\b"),
                               ("challenge", r"\bbot challenge|sign in to confirm"),
                               ("extraction error", r"extract(?:ion|or)[ \w]{0,24}(?:fail|error)|could not extract|parsing exception")):
            if re.search(pattern, content, re.I):
                symptom = group
                break
    return categories or ["needs-manual-review"], missing, words, symptom


def snapshot(rows):
    if not isinstance(rows, list) or len(rows) > 200:
        raise Invalid("invalid snapshot")
    issues = {}
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise Invalid("invalid issue")
        n = row.get("number")
        if not positive_id(n) or n in seen or row.get("repository_url") != API + API_PATH or row.get("state") != "open":
            raise Invalid("inconsistent snapshot")
        seen.add(n)
        if "pull_request" in row:  # Skip PR content, but reject a malformed exclusion marker.
            if not isinstance(row["pull_request"], dict) or row.get("html_url") != f"https://github.com/{REPO}/pull/{n}":
                raise Invalid("invalid PR metadata")
            continue
        if (row.get("html_url") != f"{WEB}/{n}" or not isinstance(row.get("title"), str)
                or not 0 < len(row["title"]) <= 256 or "body" not in row
                or not (row["body"] is None or isinstance(row["body"], str) and len(row["body"]) <= 65536)
                or utc_time(row.get("updated_at")) < utc_time(row.get("created_at"))):
            raise Invalid("invalid issue metadata")
        author = row.get("user")
        if (n == 12 and row["title"] == "Dependency Dashboard" and isinstance(author, dict)
                and author.get("login") == "renovate[bot]" and author.get("type") == "Bot"
                and author.get("id") == 29139614):
            continue  # Administrative tracker; other issues from the bot remain eligible.
        issues[n] = {key: row[key] for key in ("title", "body", "created_at", "updated_at")}
    return issues


def collect(api):
    # Sort by creation, not updates: edits cannot move an issue between pages.
    def read():
        rows, complete = api.pages(API_PATH + "/issues?state=open&sort=created&direction=asc", count=50, cap=4)
        if not complete:
            raise Unavailable("incomplete pagination")
        return snapshot(rows)
    first = read()
    if first != read():
        raise Unavailable("open issues changed during scan")
    return first


def render(issues):
    lines = ["# Issue triage preview", "", f"Complete scan: {len(issues)} open issue(s) for triage. PRs and the verified Renovate dashboard excluded. No changes made.",
             "Suggestions are for human review, never confirmed duplicates or diagnoses.",
             "For bug diagnostics, request only a short sanitized error excerpt if necessary; never raw logs or private URLs.", ""]
    prior, clusters = {}, defaultdict(list)
    for n in sorted(issues):
        tags, missing, words, symptom = inspect(issues[n])
        matches = [other for other, (labels, tokens) in prior.items()
                   if set(tags) & labels and len(words & tokens) >= 3
                   and len(words & tokens) / len(words | tokens) >= 0.7][:3]
        prior[n] = (set(tags) - {"needs-manual-review", "feature-request", "question"}, words)
        lines.append(f"- [#{n}]({WEB}/{n}): {', '.join(tags)}")
        if missing:
            lines.append("  - Missing or unclear: " + ", ".join(missing) + ".")
        if matches:
            lines.append("  - Possible related open reports (compare manually): " + ", ".join(f"#{i}" for i in matches))
        if symptom:
            clusters[symptom].append((utc_time(issues[n]["created_at"]), n))
    for symptom, reports in sorted(clusters.items()):
        batches = []
        for when, n in sorted(reports):
            if not batches or when - batches[-1][0][0] > timedelta(days=7):
                batches.append([])
            batches[-1].append((when, n))
        for batch in batches:
            if len(batch) > 1:
                lines.append(f"- Possible shared extractor incident ({symptom}): " + ", ".join(f"#{i}" for _, i in batch))
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", type=Path, help="offline GitHub-shaped JSON array of open issues")
    source.add_argument("--live", action="store_true", help="read-only fixed repository on api.github.com")
    opts = parser.parse_args(argv)
    try:
        if opts.live:
            issues = collect(GitHub(os.environ.get("GH_TOKEN"), request_limit=10, time_limit=60))
        else:
            with opts.fixture.open("rb") as f:
                data = f.read(2 * 1024**2 + 1)
            if len(data) > 2 * 1024**2:
                raise Invalid("oversized fixture")
            issues = snapshot(json.loads(data))
        result = render(issues)
    except (OSError, ValueError, RecursionError, Unavailable):
        print("Issue triage incomplete: could not verify a stable, bounded open-issue snapshot. No suggestions issued.", file=sys.stderr)
        return 2
    print(result, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
