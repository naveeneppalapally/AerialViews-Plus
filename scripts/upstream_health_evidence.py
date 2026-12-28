"""Verify the bounded public weekly artifact without extracting files or accessing private state."""
from io import BytesIO
import re
import zipfile
import zlib

from scripts.automation_health_evidence import Invalid, REPO
from scripts.upstream_monitor import (
    AREAS, BRANCH, COLLAPSE_AFTER, COMMIT_HEADING, COMMIT_NOTE, DISPOSITIONS, END_MARKER, FILE_CAP, HISTORY_NOTE,
    MATCH_NOTE, MAX_COMMITS, NO_AREA, PATH_NOTE, REPORT_FILE, REVIEW_HEADING, REVIEW_NOTE, TABLE, UPSTREAM, WEB,
    categories_cell, category_tags, complete_footer,
)

JOB = "Verify and retain upstream changes (opt-in)"
COMPARE = "Verify comparison and render sanitized Markdown"
UPLOAD = "Retain the sanitized scheduled comparison report"
ADVANCE = "Advance only the separate private cursor after successful retention"
REPORT_LIMIT = 1024 * 1024
SHA = r"[0-9a-f]{40}"


def changed_table(lines, count, files, base, head):
    """Parse the scheduled renderer's small fixed grammar, not general Markdown."""
    def require(ok):
        if not ok:
            raise Invalid("Retained upstream comparison is incomplete or inconsistent.")

    span = r"`(?! )[A-Za-z0-9.,_ +()/#'!?-]{1,140}`"
    require(len(lines) >= 22 and lines.count(COMMIT_HEADING) == 1)
    section = lines.index(COMMIT_HEADING)
    shared = re.fullmatch(r"(0|[1-9][0-9]{0,2}) changed or renamed path names also exist in the trusted fork checkout\.", lines[7])
    require(shared and int(shared[1]) <= 2 * files
            and lines[8:12] == [PATH_NOTE, "", REVIEW_HEADING, ""]
            and lines[12] in ("**Priority: High.**", "**Priority: Review.**", "**Priority: Low.**")
            and lines[13] == REVIEW_NOTE and section >= 17 and lines[section-1] == ""
            and lines[section-2] in DISPOSITIONS)
    areas = lines[14:section-2]
    if areas != [NO_AREA]:
        remaining = iter(AREAS)  # Renderer emits at most one row per area, in this fixed order.
        for line in areas:
            stem = next((f"- **{n}:** {why} " for n, _, why in remaining if line.startswith(f"- **{n}:** {why} ")), None)
            require(stem)
            sample = re.fullmatch(rf"([1-9][0-9]{{0,2}}) matching path\(s\), e\.g\. {span}(, {span})?\.", line[len(stem):])
            require(sample and int(sample[1]) <= 2 * files and bool(sample[2]) == (int(sample[1]) > 1))
    require(lines[section:section+3] == [COMMIT_HEADING, "", COMMIT_NOTE] and len(lines) > section+3)
    tally = re.fullmatch(r"\*\*Fork triage:\*\* (0|[1-9][0-9]{0,2}) commit result\(s\) already match the tip; (0|[1-9][0-9]{0,2}) need review\.", lines[section+3])
    require(tally and int(tally[1]) + int(tally[2]) == count)
    opening = [MATCH_NOTE, HISTORY_NOTE]
    closing = []
    if count > COLLAPSE_AFTER:
        opening += ["", "<details>", f"<summary>All {count} observed commits</summary>", ""]
        closing = ["", "</details>"]
    opening += ["", *TABLE]
    first = section + 4 + len(opening)
    require(lines[section+4:first] == opening and len(lines) == first+count+len(closing) and lines[first+count:] == closing)

    public_link = r"\[([0-9a-f]{10})\]\(" + re.escape(WEB) + rf"/commit/({SHA})\)"
    fork_link = r" \(\[fork ([0-9a-f]{10})\]\(" + re.escape(f"https://github.com/{REPO}") + rf"/commit/({SHA})\)\)"
    evidence = (r"(Resulting files match fork tip|In fork history; current files differ|No exact match; review|Merge/empty: review full commit)"
                rf"(?:{fork_link})?(?:: {span}(?:, {span}){{0,2}}(?:, \+[1-9][0-9]* more)?)?")
    commits, matches = set(), 0
    for row in lines[first:first+count]:
        cells = row.split(" | ")
        require(len(cells) == 4 and cells[0].startswith("| ") and cells[3].endswith(" |"))
        link = re.fullmatch(public_link, cells[0][2:])
        require(link and link[1] == link[2][:10] and link[2] not in commits and re.fullmatch(span, cells[1]))
        commits.add(link[2])
        comparison = cells[3][:-2]
        finding = re.fullmatch(evidence, comparison)
        require(finding and (not finding[2] or finding[2] == finding[3][:10])
                and (finding[1] != "In fork history; current files differ" or finding[2])
                and (finding[1] != "No exact match; review" or not finding[2])
                and (not finding[1].startswith("Merge/empty:") or "`" not in comparison)
                and (not comparison.endswith(" more") or comparison.count("`") == 6))
        tags = category_tags(cells[1][1:-1])
        # Only the producer's raw-path check can append Dependencies. Displayed paths
        # may be truncated, omitted or sanitized (e.g. gradle/libs.versions.toml~).
        choices = {categories_cell(tags)}
        if "Dependencies" not in tags:
            choices.add(categories_cell((*tags, "Dependencies")))
        require(cells[2] in choices)
        matches += finding[1] == "Resulting files match fork tip"
    require(matches == int(tally[1]) and base != head and base not in commits and head in commits)


def scheduled_range(raw, run_id, fork_sha):
    """This is the scheduled producer's report, not a PR body, an issue or arbitrary Markdown."""
    try:
        with zipfile.ZipFile(BytesIO(raw)) as z:
            entries = z.infolist()
            if (len(entries) != 1 or entries[0].filename != REPORT_FILE
                    or not 0 < entries[0].file_size <= REPORT_LIMIT
                    or entries[0].compress_type not in (zipfile.ZIP_DEFLATED, zipfile.ZIP_STORED)):
                raise Invalid("Scheduled artifact does not contain exactly the bounded Markdown report.")
            with z.open(entries[0]) as f:
                data = f.read(REPORT_LIMIT + 1)
                if len(data) != entries[0].file_size:
                    raise Invalid("Unexpected upstream report size.")
                body, marker, suffix = data.rpartition(END_MARKER)
                if not marker or not body.endswith(b"\n") or marker + suffix != complete_footer(body):
                    raise Invalid("Scheduled upstream report lacks its complete producer receipt.")
                lines = body[:-1].decode("utf-8").split("\n")
    except (OSError, RuntimeError, UnicodeError, zipfile.BadZipFile, zlib.error, EOFError):
        raise Invalid("Scheduled upstream report ZIP or encoding could not be verified.") from None
    if len(lines) < 8 or lines[:4] != [f"<!-- avp-weekly-v1 {run_id} 1 {fork_sha} -->",
                                     "# AerialViews+ upstream review", "", f"Upstream: `{UPSTREAM}:{BRANCH}`"]:
        raise Invalid("Upstream report provenance does not match this scheduled run.")
    link = re.fullmatch(r"Range: \[([0-9a-f]{10}) → ([0-9a-f]{10})\]\(" + re.escape(WEB)
                        + rf"/compare/({SHA})\.\.\.({SHA})\)", lines[4])
    counts = re.fullmatch(r"\*\*Verified GitHub evidence:\*\* (0|[1-9][0-9]{0,2}) newly observed upstream commits, (0|[1-9][0-9]{0,2}) net changed files\.", lines[6])
    if (not link or not counts or lines[5] or link[1] != link[3][:10] or link[2] != link[4][:10]
            or int(counts[1]) > MAX_COMMITS or int(counts[2]) >= FILE_CAP):
        raise Invalid("Upstream report range or counts did not verify.")
    count = int(counts[1])
    if count == 0:
        if link[3] != link[4] or int(counts[2]) or lines[7:] != ["", "No upstream changes. Nothing to review or advance."]:
            raise Invalid("No-change upstream evidence is inconsistent.")
    else:
        changed_table(lines, count, int(counts[2]), link[3], link[4])
    return link[3], link[4], count


def scheduled_report_count(raw, run_id, fork_sha):
    return scheduled_range(raw, run_id, fork_sha)[2]
