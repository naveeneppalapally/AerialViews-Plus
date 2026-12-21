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
    "youtube-report": r"\byoutube\b",
    "youtube-extraction": r"\b(newpipe(?:extractor)?|extractor|extraction)\b",
    "playback-quality": r"\b(playback|buffer(?:ing)?|stutter\w*|picture quality|blurry|resolution|frame rate|hdr|audio sync)\b",
    "projectivy-wallpaper": r"\b(projectivy|wallpaper)\b",
    "catalog": r"\b(catalog(?:ue)?|approved segment|curated playlist)\b",
    "crash": r"\b(crash\w*|anr|force close[ds]?|not responding)\b",
    "device-compatibility": r"\b(incompatible|compatibility|unsupported device|only on|won.t run on|not supported on)\b",
    "installation-update": r"\b(install\w*|apk|update checker|app update|updat(?:e|ing) the app|cannot update)\b",
    "feature-request": r"\b(feature request|please add|could you (?:add|support)|please support|suggestion)\b",
    "question": r"\b(question|how (?:does|do|can|to)|what (?:does|is|are|causes)|where (?:can|is)|is it possible)\b|\?(?=\s|$)",
}
FIELDS = {
    "TV/device model": r"device(?: model)?|tv model",
    "Android version": r"android(?: tv)? version",
    "app version": r"(?:aerialviews\+? |app )version",
    "steps to reproduce": r"(?:steps to )?reproduce|reproduction steps",
}
HTML_COMMENTS = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
STOP = set("a an the it is on in and for from my does not with app tv youtube broken newpipe issue bug when after fails".split())


# A question mark describes phrasing, not whether a failure was observed. Ignore
# definition/help/feature-request clauses, but examine independent bug clauses in the same issue.
NON_REPORT = re.compile(
    r"^(?:what (?:does\b.{0,50}\bmean|is (?!caus|wrong\b)|are (?!caus)|causes\b|can cause\b)|(?:how|where) (?:do|can|should) (?:i|we) "
    r"(?:report|enable|configure|find|view|change|collect)\b|how (?:does|do|would)\b.{0,55}\b(?:handle|detect|work|respond to)\b|(?:can|could|would) you (?:add|support|explain)\b|"
    r"(?:can|should|may) (?:i|we) (?:enable|configure|collect|report|disable)\b|(?:please (?:add|support)|feature request)\b|(?:does|can) .{0,30}\bsupport\b)", re.I)
FAILURE = re.compile(
    r"\b(?:403|429|errors?|fail(?:ed|s|ing|ures?)?|crash\w*|anrs?|buffering|stutter\w*|freez\w*|froz\w*|"
    r"black screen|not responding|not installed|not working|stopped (?:working|displaying|playing)|bot challenge|"
    r"sign in to confirm|(?:wallpaper|screen) (?:is |stays )?(?:blank|black)|"
    r"(?:cannot|can't|won't|unable to) (?:(?:i|we|youtube|the) )?(?:extraction )?(?:start|play|load|install|update))\b", re.I)
PLAYBACK_FAILURE = re.compile(
    r"\b(?:stopped (?:displaying|showing|playing) (?:any )?(?:videos?|films?|movies?)|"
    r"(?:videos?|media|films?|movies?) (?:(?:are |is |do |does )?not|(?:are|is|do|does)n't) (?:playing|play|loading|load)|"
    r"(?:stuck on|(?:shows?|see)(?: only)?) (?:a |the )?(?:loading (?:spinner|screen)|rotating circle))\b", re.I)
NEGATED_SYMPTOM = r"(?:black screens?|crash(?:es)?|errors?|buffering|stuttering|freezing|failures?|anrs?)"
NEGATED = re.compile(
    r"\b(?:no(?: (?:more|further|longer))?|without|(?:not|never) (?:had|seen|experienced|seeing|experiencing)) "
    rf"(?:(?:a|any) )?{NEGATED_SYMPTOM}(?: (?:or|and) {NEGATED_SYMPTOM})*\b", re.I)
SETTINGS_ROUTE = re.compile(r"\bsettings\s*(?:>|→|/)\s*[\w -]{1,45}\s*(?:>|→|/)\s*\w", re.I)
WORKAROUND = re.compile(
    r"\b(?:deselected|disabled|turned off|switched (?:off|to)|unselected)\b[^.!?\n]{0,110}"
    r"\b(?:back|again|works?|resumed|restored|returned)\b", re.I)
# Labels describe reported symptoms, not diagnoses. Use only fixed text in the report.
SYMPTOMS = {
    "HTTP 403; cause unknown": r"(?<![#\w])403\b",
    "HTTP 429 / rate limit": r"(?<![#\w])429\b|rate[- ]limit",
    "bot challenge": r"\bbot challenge|sign in to confirm",
    "expired stream URL": r"\b(?:stream (?:url|link) (?:has |is )?expired|expired stream (?:url|link))\b",
    "extractor/parsing error": r"extract(?:ion|or)[ \w]{0,24}(?:fail|error)|could not extract|pars(?:e|ing) (?:exception|error)",
    "reported YouTube API change": r"\b(?:youtube api (?:change|broke)|api (?:change|regression))",
    "media download failure": r"(?:media|stream|video) download (?:fail|error)|failed to download (?:media|stream|video)",
    "individual video restriction": r"\b(?:private video|region[- ](?:locked|restricted)|age[- ]restricted|video (?:is |was )?(?:private|removed))\b",
    "connectivity failure": r"\b(?:network (?:unreachable|unavailable|error)|no (?:internet|connection)|connection (?:timed out|refused))\b",
}
CONTEXTS = {
    "simulation": r"\b(?:simulat(?:ed|ion)|test fixtures?|mocked)\b",
    "CI/cloud infrastructure": r"\b(?:CI(?: runner)?|GitHub Actions|cloud emulator|datacenter runner)\b",
    "residential monitoring": r"\b(?:residential (?:monitor\w*|probe)|home network monitor\w*)\b",
}
UNCERTAIN_SOURCE = re.compile(r"^\s*(?:is|are|was|did|does|would|could|might|how|why)\b|"
                              r"\b(?:not (?:a |an |from |on |in )|maybe |might be |could be |unlike )", re.I)
SUSPECTED_EGRESS = re.compile(r"\b(?:egress ip|(?:cloud|datacenter) ip) (?:block\w*|restrict\w*)\b", re.I)


def observed_text(content):
    clauses = re.split(r"[\n;.!?]+|\b(?:but|because|however|yet)\b", content, flags=re.I)
    return "\n".join(NEGATED.sub(" ", clause) for clause in clauses if not NON_REPORT.match(clause.strip()))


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
    content = (title + "\n" + prose).replace("’", "'")
    topics = NEGATED.sub(" ", content)
    categories = [key for key, pattern in RULES.items() if re.search(pattern, topics, re.I)]
    # Keep blank feature/question template headings useful without classifying their boilerplate.
    if "**Describe the feature:**" in body and "feature-request" not in categories:
        categories.append("feature-request")
    if "**Your question:**" in body and "question" not in categories:
        categories.append("question")
    reported = observed_text(content)
    playback_failure = bool(PLAYBACK_FAILURE.search(reported))
    if playback_failure and "playback-quality" not in categories:
        categories.append("playback-quality")
    if "question" in categories and (playback_failure or FAILURE.search(reported)):
        categories.remove("question")
    youtube_topic = "youtube-report" in categories or "youtube-extraction" in categories
    symptoms = [label for label, pattern in SYMPTOMS.items()
                if youtube_topic and re.search(pattern, reported, re.I)]
    # A question or aside about CI/monitoring is not the source of a reported failure.
    source_evidence = "\n".join(clause for clause in reported.splitlines()
                                if not UNCERTAIN_SOURCE.search(clause) and (FAILURE.search(clause) or
                                    any(re.search(SYMPTOMS[label], clause, re.I) for label in symptoms)))
    contexts = [label for label, pattern in CONTEXTS.items() if re.search(pattern, source_evidence, re.I)]
    context = " + ".join(contexts) if contexts else "issue report"
    if symptoms and SUSPECTED_EGRESS.search(reported):
        categories.append("reported possible egress restriction (unverified)")
    missing = []
    if symptoms or FAILURE.search(reported) or not {"question", "feature-request"}.intersection(categories):
        present = {key for key, names in FIELDS.items() if field_value(body, names)}
        if re.search(r"\bandroid(?: tv)?\s*(?:v(?:ersion)?\s*)?\d{1,2}\b", content, re.I):
            present.add("Android version")
        if re.search(r"\b(?:app|aerialviews\+?)\s+(?:v(?:ersion)?\s*)?\d+\.\d+|"
                     r"\bupdat(?:ed|ing) from v?\d+(?:\.\d+){2} to v?\d+(?:\.\d+){2}", content, re.I):
            present.add("app version")
        if re.search(r"\b(?:chromecast with google tv|dune hd (?:premier|pro|homatics)|(?:nvidia )?shield (?:tv|pro)|fire tv (?:stick|cube))\b", content, re.I):
            present.add("TV/device model")
        if (re.search(r"(?m)^[ \t]*1[.)] \S[^\n]*\n[ \t]*2[.)] \S", prose)
                or SETTINGS_ROUTE.search(prose) or playback_failure and WORKAROUND.search(prose)):
            present.add("steps to reproduce")
        missing = [key for key in FIELDS if key not in present]
    words = set(re.findall(r"[a-z0-9]{2,}", title.lower())) - STOP
    return categories or ["needs-manual-review"], missing, words, symptoms, context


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
        count = row.get("comments")
        issues[n]["comments"] = count if type(count) is int and count >= 0 else None
    return issues


def discussion(api, number, count):
    # Read bounded metadata only, never display or act on comment bodies. A maintainer
    # reply is a cue to read the thread, not proof of a diagnosis or resolution.
    if not (type(count) is int and 0 <= count < 20) or api.remaining <= 4:
        return None
    if not count:
        return []
    path = f"{API_PATH}/issues/{number}"
    try:
        rows, complete = api.pages(path + "/comments", count=20, cap=1)
    except (Invalid, Unavailable):
        return None
    if not complete or len(rows) != count:
        return None
    seen, maintainers = set(), []
    for row in rows:
        cid = row.get("id")
        if (not positive_id(cid) or cid in seen or row.get("issue_url") != API + path
                or row.get("html_url") != f"{WEB}/{number}#issuecomment-{cid}"
                or not isinstance(row.get("author_association"), str)):
            return None
        seen.add(cid)
        if row["author_association"] in ("OWNER", "MEMBER", "COLLABORATOR"):
            maintainers.append(cid)
    return maintainers[-1:]


def collect(api):
    # Sort by creation, not updates: edits cannot move an issue between pages.
    def read():
        rows, complete = api.pages(API_PATH + "/issues?state=open&sort=created&direction=asc", count=50, cap=4)
        if not complete:
            raise Unavailable("incomplete pagination")
        return snapshot(rows)
    first = read()
    notes = {n: discussion(api, n, r["comments"]) for n, r in first.items() if r["comments"] != 0}
    if first != read():
        raise Unavailable("open issues changed during scan")
    for n, note in notes.items():
        first[n]["maintainer_notes"] = note
    return first


def render(issues, *, fixture=False):
    lines = ["# Issue triage preview", "", f"Complete scan: {len(issues)} open issue(s) for triage. PRs and the verified Renovate dashboard excluded. No changes made.",
             "Source: offline fixture; not a live incident." if fixture else "Source: GitHub issue reports, not monitoring results.",
             "Suggestions are for human review, never confirmed duplicates or diagnoses.",
             "For bug diagnostics, request only a short sanitized error excerpt if necessary; never raw logs or private URLs.", ""]
    prior, clusters = {}, defaultdict(list)
    for n in sorted(issues):
        tags, missing, words, symptoms, context = inspect(issues[n])
        matches = [other for other, (labels, tokens, source) in prior.items()
                   if context == source and set(tags) & labels and len(words & tokens) >= 3
                   and len(words & tokens) / len(words | tokens) >= 0.7][:3]
        prior[n] = (set(tags) - {"needs-manual-review", "feature-request", "question"}, words, context)
        lines.append(f"- [#{n}]({WEB}/{n}): {', '.join(tags)}")
        notes = issues[n].get("maintainer_notes", [] if issues[n].get("comments") == 0 else None)
        if notes is None:
            lines.append("  - Discussion incomplete: review manually before requesting diagnostics.")
        elif notes:
            lines.append(f"  - Existing [maintainer response]({WEB}/{n}#issuecomment-{notes[0]}): review before requesting diagnostics.")
        elif missing:
            lines.append("  - Missing or unclear: " + ", ".join(missing) + ".")
        if matches:
            lines.append("  - Possible related open reports (compare manually): " + ", ".join(f"#{i}" for i in matches))
        if symptoms:
            lines.append(f"  - Reported symptoms ({context}): " + ", ".join(symptoms) + ".")
        for symptom in symptoms:
            clusters[context, symptom].append((utc_time(issues[n]["created_at"]), n))
    for (context, symptom), reports in sorted(clusters.items()):
        batches = []
        for when, n in sorted(reports):
            if not batches or when - batches[-1][-1][0] > timedelta(days=7):
                batches.append([])
            batches[-1].append((when, n))
        for batch in batches:
            if len(batch) > 1:
                lines.append(f"- Possibly related reports ({context}; {symptom}): " + ", ".join(f"#{i}" for _, i in batch))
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
        result = render(issues, fixture=not opts.live)
    except (OSError, ValueError, RecursionError, Unavailable):
        print("Issue triage incomplete: could not verify a stable, bounded open-issue snapshot. No suggestions issued.", file=sys.stderr)
        return 2
    print(result, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
