"""Review a detected Renovate extractor update, without altering a dependency or contacting YouTube."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.request import build_opener, Request

from scripts.automation_health_evidence import NoRedirect, _bounded, positive_id, utc_time

ROOT = Path(__file__).resolve().parents[1]
REPO = "TeamNewPipe/NewPipeExtractor"
API = f"https://api.github.com/repos/{REPO}"
GROUP = "com.github.TeamNewPipe"
MODULE = "NewPipeExtractor"
REPO_ID = 83583832
VER = re.compile(r"v(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){2}")
SHA = re.compile("[0-9a-f]{40}")
DIGEST = re.compile("[0-9a-f]{64}")
EXPECTED = {
    "formats": "parsed:1:[1080, 2160]:0:140:true:dash:1080", "hls-only": "parsed:0:[]:0:0:true",
    "progressive": "parsed:1:[]:0:0:false", "video-only": "parsed:0:[1080]:0:0:false",
    "audio-only": "parsed:0:[]:0:140:false", "hdr": "parsed:0:[2160]:1:0:false",
    "unsupported": "parsed:0:[]:0:0:false", "empty": "parsed:0:[]:0:0:false",
    "missing-id": "error:YOUTUBE_API_CHANGE", "malformed": "error:YOUTUBE_API_CHANGE",
    "private": "error:VIDEO_PRIVATE", "deleted": "error:VIDEO_DELETED", "region": "error:REGIONAL_RESTRICTION",
    "age": "error:AGE_RESTRICTION", "bot": "error:BOT_CHALLENGE", "dns": "error:DNS_FAILURE",
    "tls": "error:NETWORK_OUTAGE", "connect": "error:NETWORK_OUTAGE", "timeout": "error:TIMEOUT",
    "media-403": "HTTP_403", "media-429": "HTTP_429", "media-410": "EXPIRED_STREAM_URL",
}


def check(value, error):
    if not value:
        raise ValueError(error)


def fingerprint(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def pinned():
    return tomllib.loads((ROOT / "gradle/libs.versions.toml").read_text())["versions"]["newpipe"]


def get(url):
    # Anonymous reads, no external redirects, no service other than GitHub/JitPack.
    opener = build_opener(NoRedirect())
    with opener.open(Request(url, headers={"User-Agent": "AVP-extractor-review"}), timeout=20) as response:
        check(response.status == 200, "expected complete response")
        return json.loads(_bounded(response, 1024 * 1024))


def artifact(metadata, tag):
    c = metadata["component"]
    check((c["group"], c["module"], c["version"]) == (GROUP, MODULE, tag), "wrong registry identity")
    rows = [v for v in metadata["variants"] if v["name"] == "runtimeElements"]
    check(len(rows) == 1 and len(rows[0]["files"]) == 1, "ambiguous runtime artifact")
    v = rows[0]
    f = v["files"][0]
    name = f"{MODULE}-{tag}.jar"
    check(f["name"] == f["url"] == name and DIGEST.fullmatch(f["sha256"]) and positive_id(f["size"]),
          "invalid runtime artifact")
    check(v["attributes"]["org.gradle.usage"] == "java-runtime", "wrong runtime variant")
    java = int(v["attributes"]["org.gradle.jvm.version"])
    check(java > 0, "missing JVM target")
    deps = {}
    for dep in v["dependencies"]:
        coord = dep["group"] + ":" + dep["module"]
        value = dep["version"]["requires"]
        check(coord not in deps and isinstance(value, str) and value, "ambiguous dependency")
        deps[coord] = value
    return dict(name=name, bytes=f["size"], sha256=f["sha256"], target_jvm=java, dependencies=deps)


def release(row, fetch, now):
    tag = row["tag_name"]
    check(VER.fullmatch(tag) and row["draft"] is False and row["prerelease"] is False, "not a stable release")
    rid = row["id"]
    check(positive_id(rid) and row["url"] == f"{API}/releases/{rid}"
          and row["html_url"] == f"https://github.com/{REPO}/releases/tag/{tag}"
          and utc_time(row["published_at"]) <= now, "unverified release identity/publication")
    ref = fetch(f"{API}/git/ref/tags/{tag}")
    check(ref["ref"] == f"refs/tags/{tag}", "wrong tag ref")
    obj = ref["object"]
    tag_object = obj["sha"]
    for depth in range(4):
        sha, kind = obj["sha"], obj["type"]
        check(SHA.fullmatch(sha) and kind in ("tag", "commit") and obj["url"] == f"{API}/git/{kind}s/{sha}",
              "invalid tag object")
        if kind == "commit":
            break
        tagged = fetch(obj["url"])
        check(tagged["sha"] == sha and (depth or tagged["tag"] == tag), "contradictory tag object")
        obj = tagged["object"]
    else:
        raise ValueError("tag chain too deep")
    module = f"https://jitpack.io/com/github/TeamNewPipe/{MODULE}/{tag}/{MODULE}-{tag}.module"
    return dict(tag=tag, release_id=rid, url=row["html_url"], published=row["published_at"],
                tag_object=tag_object, commit=sha, registry=module, jar=artifact(fetch(module), tag))


def release_rows(fetch, now):
    # A maintainer can designate an older /latest; compare the complete official release listing.
    seen, stable, partial = set(), {}, False
    for page in range(1, 9):
        rows = fetch(f"{API}/releases?per_page=50&page={page}")
        check(isinstance(rows, list) and len(rows) <= 50, "invalid release page")
        if not rows:
            check(stable, "no stable releases")
            return stable
        check(not partial, "partial page followed by more releases")
        partial = len(rows) < 50
        for row in rows:
            tag, n = row["tag_name"], row["id"]
            check(positive_id(n) and n not in seen and row["url"] == f"{API}/releases/{n}"
                  and type(row["draft"]) is bool and type(row["prerelease"]) is bool, "ambiguous release")
            seen.add(n)
            if row["draft"] or row["prerelease"]:
                continue
            check(isinstance(tag,str) and row["html_url"] == f"https://github.com/{REPO}/releases/tag/{tag}"
                  and utc_time(row["published_at"]) <= now, "inconsistent release metadata")
            if re.search(r"(?<![a-z])(?:alpha|beta|rc|dev|preview|nightly)(?![a-z])", tag+" "+(row.get("name") or ""), re.I):
                continue
            check(VER.fullmatch(tag) or tag in ("v0.8","v0.9"), "unrecognized stable tag")
            key = tuple(map(int,tag[1:].split(".")))
            key += (0,)*(3-len(key))
            check(key not in stable, "duplicate version")
            stable[key] = row
    raise ValueError("release page cap reached")


def inventory(fetch=get, now=None):
    now = now or datetime.now(timezone.utc)
    repo = fetch(API)
    check(repo["id"] == REPO_ID and repo["full_name"] == REPO and repo["private"] is False, "wrong repository")
    tag = pinned()
    check(VER.fullmatch(tag), "invalid production pin")
    rows = release_rows(fetch, now)
    base = release(rows[tuple(map(int,tag[1:].split(".")))], fetch, now)
    latest = release(rows[max(rows)], fetch, now)
    check(base["tag"] == tag and tuple(map(int, latest["tag"][1:].split("."))) >= tuple(map(int, tag[1:].split("."))),
          "candidate older than production or incorrect baseline")
    check((base["tag"] != latest["tag"]) == (base["release_id"] != latest["release_id"])
          and (base["tag"] != latest["tag"] or base == latest), "conflicting release observations")
    return dict(schema=1, observed=now.strftime("%Y-%m-%dT%H:%M:%SZ"), repository_id=REPO_ID,
                baseline=base, candidate=latest)


def verify_inventory(inv, now):
    check(inv["schema"] == 1 and inv["repository_id"] == REPO_ID and inv["baseline"]["tag"] == pinned(),
          "inventory not for this repository/pin")
    age = now - utc_time(inv["observed"])
    check(timedelta() <= age <= timedelta(hours=24), "inventory stale or future")
    for lane in ("baseline", "candidate"):
        r = inv[lane]
        t = r["tag"]
        jar = r["jar"]
        check(positive_id(jar["target_jvm"]) and isinstance(jar["dependencies"],dict)
              and all(isinstance(k,str) and re.fullmatch(r"[a-zA-Z0-9_.-]+:[a-zA-Z0-9_.-]+",k)
                      and isinstance(v,str) and 0 < len(v) < 120 for k,v in jar["dependencies"].items()),
              "invalid declared dependencies or JVM")
        check(VER.fullmatch(t) and positive_id(r["release_id"]) and SHA.fullmatch(r["commit"])
              and SHA.fullmatch(r["tag_object"]) and utc_time(r["published"]) <= utc_time(inv["observed"])
              and r["url"] == f"https://github.com/{REPO}/releases/tag/{t}"
              and r["registry"] == f"https://jitpack.io/com/github/TeamNewPipe/{MODULE}/{t}/{MODULE}-{t}.module"
              and r["jar"]["name"] == f"{MODULE}-{t}.jar" and positive_id(r["jar"]["bytes"])
              and DIGEST.fullmatch(r["jar"]["sha256"]), "invalid release metadata")
    b,c = inv["baseline"],inv["candidate"]
    if b["tag"] == c["tag"]:
        check(b == c, "conflicting rows for one release")
    else:
        check(tuple(map(int,c["tag"][1:].split("."))) > tuple(map(int,b["tag"][1:].split(".")))
              and b["release_id"] != c["release_id"] and b["jar"]["sha256"] != c["jar"]["sha256"], "conflicting candidate")


def parse_results(output, digest):
    lines = [line.split("\t") for line in output.splitlines()]
    check(all(len(line) == 2 for line in lines), "malformed fixture output")
    rows = dict(lines)
    check(len(lines) == len(rows) and rows.pop("loaded", None) == digest and rows.keys() == EXPECTED.keys(),
          "loaded artifact or fixture cases did not match")
    return rows


def check_libs(libs, r):
    files = list(libs.glob("NewPipeExtractor*.jar"))
    check(len(files) == 1 and files[0].name == r["jar"]["name"] and not files[0].is_symlink()
          and files[0].stat().st_size == r["jar"]["bytes"] and fingerprint(files[0]) == r["jar"]["sha256"],
          "runtime JAR differs from published artifact")


def restricted(jdk, libs, base_core, classes, command, *, compile=False):
    # Only the JDK, Linux libraries, fixture, approved runtime JARs and scratch directory are visible.
    tool = shutil.which("bwrap")
    check(tool, "Linux bubblewrap required; refusing unsandboxed execution")
    args = [tool, "--unshare-all", "--die-with-parent", "--new-session", "--clearenv", "--ro-bind", "/usr", "/usr"]
    for lib in ("/lib", "/lib64"):
        if Path(lib).is_dir():
            args += ["--ro-bind", lib, lib]
    args += ["--ro-bind", str(jdk.resolve()), "/jdk", "--ro-bind", str(libs.resolve()), "/jars", "--ro-bind",
             str(base_core.resolve()), "/fork-core.jar", "--ro-bind", str(ROOT / "scripts/tests/ExtractorComparison.java"),
             "/ExtractorComparison.java", "--bind" if compile else "--ro-bind", str(classes), "/classes",
             "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--chdir", "/tmp", *command]
    result = subprocess.run(args, capture_output=True, timeout=60, text=True)
    check(result.returncode == 0, "isolated compile or fixture execution unsuccessful; not a passing test")
    return result.stdout


def compare(inv, base, candidate, jdk, *, now=None):
    verify_inventory(inv, now or datetime.now(timezone.utc))
    b,c = inv["baseline"],inv["candidate"]
    report = dict(inventory=inv, live="NOT RUN", android_compatibility="NOT PROVEN", apk_delta_bytes=None)
    if b == c:
        return dict(report, classification="NO UPDATE REQUIRED")
    for libs, r in ((base,b), (candidate,c)):
        check_libs(libs, r)
    check(max(b["jar"]["target_jvm"],c["jar"]["target_jvm"]) <= 21, "runtime requires newer JDK than approved")
    classpath = "/classes:/fork-core.jar:/jars/*"
    compile_cmd = ["/jdk/bin/javac", "-proc:none", "-d", "/classes", "-cp", classpath, "/ExtractorComparison.java"]
    execute = ["/jdk/bin/java", "-Xmx192m", "-cp", classpath, "ExtractorComparison"]
    rows = {}
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as candidate_tmp:
        core = base / "youtube-core.jar"
        # Check source compatibility independently; execute BOTH lanes with the exact BASE-compiled bytecode and core.
        restricted(jdk, base, core, Path(tmp), compile_cmd, compile=True)
        restricted(jdk, candidate, core, Path(candidate_tmp), compile_cmd, compile=True)
        for lane, libs, r in (("baseline", base,b), ("candidate", candidate,c)):
            raw = restricted(jdk, libs, core, Path(tmp), execute)
            rows[lane] = parse_results(raw, r["jar"]["sha256"])
    diffs = {k: {"before": rows["baseline"][k], "after": rows["candidate"][k], "expected": expected}
             for k,expected in EXPECTED.items() if rows["baseline"][k] != rows["candidate"][k]
             or rows["candidate"][k] != expected}
    verdict = ("HOLD FOR REGRESSION" if any(rows["candidate"][k] != EXPECTED[k] for k in diffs)
               else "READY FOR OWNER REVIEW")
    return dict(report, classification=verdict, fixture_source_sha256=fingerprint(ROOT/"scripts/tests/ExtractorComparison.java"),
                baseline_fork_core_sha256=fingerprint(base/"youtube-core.jar"), results=rows, differences=diffs,
                jar_delta_bytes=c["jar"]["bytes"] - b["jar"]["bytes"], source_compile="PASS (fixture only)",
                binary_linkage="PASS (baseline-compiled probe and fork core in both runtimes)")


def markdown(report):
    lines = ["# Offline extractor review", "", report["classification"], "",
             "No live requests or media playback. Android compatibility and minified APK delta are not established."]
    if "results" in report:
        b,c = (report["inventory"][key] for key in ("baseline","candidate"))
        lines += ["", f"[{b['tag']}]({b['url']}) → [{c['tag']}]({c['url']}); registry JAR delta: "
                  f"{report['jar_delta_bytes']:+,} bytes (not APK growth).", "",
                  "| Fixture | Current | Candidate |", "|---|---|---|"]
        lines += [f"| {k} | {v} | {report['results']['candidate'][k]} |" for k,v in report["results"]["baseline"].items()]
    if "reason" in report:
        lines += ["", report["reason"]]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    subs = ap.add_subparsers(dest="mode", required=True)
    subs.add_parser("discover", help="Print official latest release and JitPack runtime metadata as JSON.")
    off = subs.add_parser("compare", help="Offline comparison using trusted same-day discovery and separate installDist libraries.")
    for key in ("inventory","baseline-libs","candidate-libs","jdk","out"):
        off.add_argument("--"+key, type=Path, required=True)
    a = ap.parse_args(argv)
    if a.mode == "compare":
        a.out.mkdir(parents=True, exist_ok=False)  # Never overwrite retained evidence.
    try:
        if a.mode == "discover":
            print(json.dumps(inventory(), indent=2))
            return 0
        with a.inventory.open("rb") as handle:
            raw = handle.read(1024*1024 + 1)
        check(len(raw) <= 1024*1024, "oversized inventory")
        report = compare(json.loads(raw), a.baseline_libs, a.candidate_libs, a.jdk)
    except (ValueError, KeyError, TypeError, IndexError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        report = dict(classification="HOLD FOR MISSING EVIDENCE", reason=type(exc).__name__+": "+str(exc)[:200])
    if a.mode == "compare":
        (a.out/"review.md").write_text(markdown(report))
        (a.out/"review.json").write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(report if a.mode == "discover" else report["classification"]))
    return 0 if report["classification"] in ("READY FOR OWNER REVIEW","NO UPDATE REQUIRED") else 2


if __name__ == "__main__":
    raise SystemExit(main())
