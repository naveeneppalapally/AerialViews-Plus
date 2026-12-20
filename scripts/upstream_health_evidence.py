"""Verify the bounded public weekly artifact without extracting files or accessing private state."""
from io import BytesIO
import re
import zipfile
import zlib

from scripts.automation_health_evidence import Invalid
from scripts.upstream_monitor import BRANCH, FILE_CAP, MAX_COMMITS, REPORT_FILE, UPSTREAM, WEB

JOB = "Verify and retain upstream changes (opt-in)"
COMPARE = "Verify comparison and render sanitized Markdown"
UPLOAD = "Retain the sanitized scheduled comparison report"
ADVANCE = "Advance only the separate private cursor after successful retention"
REPORT_LIMIT = 1024 * 1024
SHA = r"[0-9a-f]{40}"


def scheduled_report_count(raw, run_id, fork_sha):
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
                lines = data.decode("utf-8").splitlines()
    except (OSError, RuntimeError, UnicodeError, zipfile.BadZipFile, zlib.error, EOFError):
        raise Invalid("Scheduled upstream report ZIP or encoding could not be verified.") from None
    if len(lines) < 8 or lines[:4] != [f"<!-- avp-weekly-v1 {run_id} 1 {fork_sha} -->",
                                     "# AerialViews+ upstream review", "", f"Upstream: `{UPSTREAM}:{BRANCH}`"]:
        raise Invalid("Upstream report provenance does not match this scheduled run.")
    link = re.fullmatch(r"Range: \[([0-9a-f]{10}) → ([0-9a-f]{10})\]\(" + re.escape(WEB)
                        + rf"/compare/({SHA})\.\.\.({SHA})\)", lines[4])
    counts = re.fullmatch(r"\*\*Verified GitHub evidence:\*\* ([0-9]{1,3}) newly observed upstream commits, ([0-9]{1,3}) net changed files\.", lines[6])
    if (not link or not counts or lines[5] or link[1] != link[3][:10] or link[2] != link[4][:10]
            or int(counts[1]) > MAX_COMMITS or int(counts[2]) >= FILE_CAP):
        raise Invalid("Upstream report range or counts did not verify.")
    count = int(counts[1])
    if count == 0:
        if link[3] != link[4] or int(counts[2]) or lines[7:] != ["", "No upstream changes. Nothing to review or advance."]:
            raise Invalid("No-change upstream evidence is inconsistent.")
    else:
        # Match only the actual table rows and their verified public commit links.
        pat = re.compile(r"^\| \[([0-9a-f]{10})\]\(" + re.escape(WEB) + rf"/commit/({SHA})\) \| ")
        commits = [m[2] for line in lines if (m := pat.match(line)) and m[1] == m[2][:10]]
        if link[3] == link[4] or len(commits) != count or len(set(commits)) != count or link[4] not in commits or link[3] in commits:
            raise Invalid("Retained upstream report lacks its complete verified commit table.")
    return count
