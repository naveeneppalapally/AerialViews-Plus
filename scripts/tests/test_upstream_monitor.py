"""Offline fixtures for the actual public comparison and durable report entry points."""
from datetime import datetime, timezone
from io import BytesIO, StringIO
import base64
from contextlib import redirect_stdout
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts.automation_health import DEFINITIONS, scheduled_policy
from scripts.automation_health_checkpoint import CheckpointError, create_local_checkpoint, file_sha
from scripts.upstream_tree_evidence import Finding
from scripts.upstream_monitor import (
    BRANCH, CRON, CURSOR_FILE, FILE_CAP, MAX_COMMITS, PAGE, PLAN_FILE, REPORT_FILE, UPSTREAM, UPSTREAM_ID,
    WORKFLOW, Incomplete, LocalCursor, RemoteCursor, Upstream, advance, checked_cursor, cursor_state,
    main, prepare, render, scheduled,
)

BASE = "a" * 40
HEAD = "b" * 40
NEXT = "c" * 40
NS = "0123456789abcdef"
NOW = datetime(2026, 12, 21, 4, 35, tzinfo=timezone.utc)
READ_ROUTE = f"https://api.github.com/repos/{UPSTREAM}"
CREDENTIAL = "github_pat_fixture_not_a_real_secret"


def fixture_tree(delta):
    return set(), {c.sha: Finding("No exact match; review", ()) for c in delta.commits}


class Response(BytesIO):
    status = 200
    headers = {}


def file(path, status="modified", **kwargs):
    return {"filename": path, "status": status} | kwargs


class PublicAPI:
    def __init__(self, *, base=BASE, head=HEAD, subjects=("Fix Media3 playback",), files=None):
        self.base, self.head = base, head
        self.repo = {"id": UPSTREAM_ID, "full_name": UPSTREAM, "default_branch": BRANCH,
                     "private": False, "visibility": "public"}
        self.files = [file("app/build.gradle.kts")] if files is None else files
        self.commits = [{"sha": head if i == len(subjects) - 1 else f"{i+1:040x}", "commit": {"message": title}}
                        for i, title in enumerate(subjects)]
        self.calls, self.errors, self.edits = [], {}, {}

    def __call__(self, request, timeout):
        assert request.method == "GET" and request.full_url.startswith(READ_ROUTE)
        assert "Authorization" not in request.headers and 0 < timeout <= 8
        path = request.full_url[len(READ_ROUTE):]
        self.calls.append(path)
        if path == "":
            data = self.repo
        elif path == f"/branches/{BRANCH}":
            data = {"name": BRANCH, "commit": {"sha": self.head}}
        else:
            prefix = f"/compare/{self.base}...{self.head}?page="
            assert path.startswith(prefix), path
            page, size = map(int, path[len(prefix):].split("&per_page="))
            assert size == PAGE
            start = (page - 1) * PAGE
            data = {"base_commit": {"sha": self.base}, "merge_base_commit": {"sha": self.base}, "status": "ahead",
                    "total_commits": len(self.commits), "ahead_by": len(self.commits), "behind_by": 0,
                    "commits": self.commits[start:start + PAGE]}
            if page == 1:
                data["files"] = self.files
            data |= self.edits.get(page, {})
        if path in self.errors:
            status = self.errors[path]
            raise HTTPError(request.full_url, status, CREDENTIAL, {"Location": "https://untrusted.invalid/"}, None)
        return Response(json.dumps(data).encode())

    def client(self):
        return Upstream(opener=self)


class Comparison(unittest.TestCase):
    def test_same_sha_no_compare_call_no_changes(self):
        api = PublicAPI(head=BASE)
        delta = api.client().compare(BASE)
        self.assertFalse(delta.commits)
        self.assertEqual(api.calls, ["", f"/branches/{BRANCH}"])
        self.assertIn("No upstream changes", render(delta, set()))

    def test_multiple_commits_with_verified_links_and_distinct_risk_signals(self):
        api = PublicAPI(subjects=("Fix Android TV crash", "Improve Media3 playback memory", "Document settings"),
                        files=[file("app/src/main/java/avp/screensaver/DreamActivity.kt"),
                               file("gradle/libs.versions.toml"),
                               file("docs/new.md", "renamed", previous_filename="scripts/validate_catalog.py"),
                               file(".github/workflows/promote-release.yml"),
                               file("projectivyapi/src/main/Provider.kt"), file("app/build.gradle.kts")])
        d = api.client().compare(BASE)
        text = render(d, {"app/build.gradle.kts", "scripts/validate_catalog.py"})
        self.assertEqual((len(d.commits), d.files, len(d.paths)), (3, 6, 7))
        self.assertIn("2 changed or renamed path names", text)
        for label in ("Curated YouTube", "NewPipeExtractor", "Projectivy", "Catalog updates", "Firebase",
                      "Release / signing", "Automation workflows", "Android TV compatibility",
                      "Playback / Media3", "Performance / memory", "Bug fixes", "UI / settings"):
            self.assertIn(label, text)
        self.assertIn(f"https://github.com/{UPSTREAM}/commit/{HEAD}", text)
        self.assertIn("not proven conflicts or compatibility", text)
        self.assertIn("High", text)

    def test_complete_large_paginated_history_uses_all_pages_and_collapsible_commit_list(self):
        subjects = tuple(f"Update UI setting {i}" for i in range(MAX_COMMITS))
        api = PublicAPI(subjects=subjects, files=[file("README.md")])
        d = api.client().compare(BASE)
        self.assertEqual(len(d.commits), MAX_COMMITS)
        self.assertEqual(len([p for p in api.calls if "/compare/" in p]), MAX_COMMITS // PAGE)
        text = render(d, {"README.md"})
        self.assertEqual(text.count(f"https://github.com/{UPSTREAM}/commit/"), MAX_COMMITS)
        self.assertIn("<details>", text)

    def test_truncated_pages_dropped_head_duplicate_counts_and_commit_cap_never_complete(self):
        for kind in ("short", "duplicate", "head missing", "changed total", "over limit"):
            with self.subTest(kind=kind):
                api = PublicAPI(subjects=["Fix playback"] * (PAGE + 1))
                if kind == "short":
                    api.edits[2] = {"commits": []}
                elif kind == "duplicate":
                    api.edits[2] = {"commits": api.commits[:1]}
                elif kind == "head missing":
                    api.commits[-1]["sha"] = "e" * 40
                elif kind == "changed total":
                    api.edits[2] = {"total_commits": PAGE + 2, "ahead_by": PAGE + 2}
                else:
                    api.edits[1] = {"total_commits": MAX_COMMITS + 1, "ahead_by": MAX_COMMITS + 1}
                with self.assertRaises(Incomplete):
                    api.client().compare(BASE)

    def test_absent_duplicate_or_possibly_truncated_paths_never_complete(self):
        for files in (None, [file("README.md")] * 2, [file(f"src/X{i}") for i in range(FILE_CAP)],
                      [file("../secret"), file("ok")], [{"filename": "README.md", "status": "renamed"}]):
            with self.subTest(files=type(files).__name__):
                api = PublicAPI()
                api.edits[1] = {"files": files}
                with self.assertRaises(Incomplete):
                    api.client().compare(BASE)

    def test_rewritten_or_behind_history_is_not_silently_rebased(self):
        for style in ({"status": "behind", "behind_by": 1}, {"merge_base_commit": {"sha": "d"*40}},
                      {"status": "diverged", "behind_by": 1}):
            api = PublicAPI()
            api.edits[1] = style
            with self.assertRaisesRegex(Incomplete, "fast-forward"):
                api.client().compare(BASE)

    def test_api_outage_deleted_branch_rate_limit_or_redirect_is_redacted_without_retry(self):
        for status in (403, 429, 404, 503, 302):
            with self.subTest(status=status):
                api = PublicAPI()
                api.errors[f"/branches/{BRANCH}"] = status
                with self.assertRaises(Incomplete) as ex:
                    api.client().compare(BASE)
                self.assertEqual(api.calls, ["", f"/branches/{BRANCH}"])
                self.assertNotIn(CREDENTIAL, str(ex.exception))
                self.assertNotIn("untrusted.invalid", str(ex.exception))

    def test_pinned_identity_rejects_repository_replacement_and_branch_rename(self):
        for field, value in (("id", 123), ("full_name", "someone/AerialViews"), ("default_branch", "main"),
                             ("private", True), ("visibility", "private")):
            with self.subTest(field=field):
                api = PublicAPI()
                api.repo[field] = value
                with self.assertRaisesRegex(Incomplete, "identity or default branch"):
                    api.client().compare(BASE)
                self.assertEqual(api.calls, [""])

    def test_untrusted_subject_and_path_never_render_markdown_or_workflow_commands(self):
        # Include a policy-matching path so the malicious name is selected for the report.
        api = PublicAPI(subjects=(f"Fix [link](https://untrusted.invalid) <img> @person | ::warning:: {CREDENTIAL}\nrun bad",),
                        files=[file("app/src/main/player/<b>[click]@person|name.kt")])
        text = render(api.client().compare(BASE), set())
        self.assertNotIn("untrusted.invalid", text)
        self.assertNotIn("<img>", text)
        self.assertNotIn("<b>", text)
        self.assertNotIn("@person", text)
        self.assertNotIn("run bad", text)
        self.assertNotIn(CREDENTIAL, text)
        self.assertIn("URL omitted", text)
        self.assertNotIn("::warning::", text)
        with self.assertRaisesRegex(Incomplete, "route"):
            api.client().get("/contents/unsafe")
        with self.assertRaisesRegex(Incomplete, "SHA"):
            api.client().compare("BASE...https://evil.invalid")

    def test_documentation_only_is_low_priority_but_not_a_compatibility_claim(self):
        result = PublicAPI(subjects=("Update docs",), files=[file("docs/changes.md")]).client().compare(BASE)
        doc = render(result, set())
        self.assertIn("**Priority: Low.**", doc)
        self.assertIn("reasonable to defer", doc)
        self.assertIn("does not establish compatibility", doc)


class CursorTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)
        create_local_checkpoint(self.store(), cursor_state(NS, BASE))

    def store(self):
        return LocalCursor(self.state, NS)

    def stage(self, name="report", client=None):
        path = self.root / name
        prepare(client or PublicAPI().client(), path, store=self.store(), run_id=9, inventory=fixture_tree)
        return path

    def publish(self, path, client=None, artifact=11):
        advance(client or PublicAPI().client(), path, self.store(), run_id=9, artifact_id=artifact, now=NOW)

    def test_successful_retained_report_advances_and_the_same_changes_are_not_reported_again(self):
        staged = self.stage()
        self.assertEqual(checked_cursor(self.store())["head"], BASE)
        self.publish(staged)
        saved = self.store()
        state = checked_cursor(saved)
        self.assertEqual((state["head"], saved.revision, state["report"]["artifact"]), (HEAD, 1, 11))
        after = self.root / "other-runner"
        result = prepare(PublicAPI(base=HEAD).client(), after, store=self.store(), run_id=10)
        self.assertFalse(result.commits)
        self.assertFalse((after / PLAN_FILE).exists())
        self.assertIn("No upstream changes", (after / REPORT_FILE).read_text())
        self.assertEqual(checked_cursor(self.store()), state)

    def test_no_advance_on_retention_failure_report_tampering_or_conflicting_run(self):
        staged = self.stage()
        with self.assertRaisesRegex(Incomplete, "artifact"):
            self.publish(staged, artifact=0)
        self.assertEqual(checked_cursor(self.store())["head"], BASE)
        with self.assertRaisesRegex(Incomplete, "binding"):
            advance(PublicAPI().client(), staged, self.store(), run_id=99, artifact_id=11, now=NOW)
        report = staged / REPORT_FILE
        report.write_text("tampered output")
        with self.assertRaisesRegex(Incomplete, "binding"):
            self.publish(staged)
        self.assertEqual(checked_cursor(self.store())["head"], BASE)

    def test_stale_staging_and_moved_branch_do_not_advance(self):
        staged = self.stage()
        parallel = self.stage("other")
        with self.assertRaisesRegex(Incomplete, "branch moved"):
            self.publish(staged, PublicAPI(head=NEXT).client())
        self.assertEqual(checked_cursor(self.store())["head"], BASE)
        self.publish(staged)
        with self.assertRaisesRegex(Incomplete, "no stale overwrite"):
            self.publish(parallel)
        self.assertEqual(checked_cursor(self.store())["head"], HEAD)

    def test_missing_corrupt_or_wrong_namespace_cursor_does_not_bootstrap(self):
        path = self.state / CURSOR_FILE
        before = path.read_bytes()
        with self.assertRaises(CheckpointError):
            checked_cursor(LocalCursor(self.state, "b" * 16))
        path.write_bytes(before[:-4])
        with self.assertRaises(CheckpointError):
            self.stage("corrupt")
        self.assertEqual(path.read_bytes(), before[:-4])
        path.unlink()
        with self.assertRaises(CheckpointError):
            self.stage("missing")
        self.assertFalse(path.exists())

    def test_failed_report_generation_and_upstream_comparison_leave_identical_checkpoint(self):
        path = self.state / CURSOR_FILE
        before = path.read_bytes()
        with patch("scripts.upstream_monitor.render", side_effect=OSError("fixture render failed")):
            with self.assertRaises(OSError):
                self.stage("render-failed")
        api = PublicAPI()
        api.errors[f"/compare/{BASE}...{HEAD}?page=1&per_page={PAGE}"] = 429
        with self.assertRaises(Incomplete):
            self.stage("api-failed", api.client())
        self.assertFalse((self.root / "render-failed" / PLAN_FILE).exists())
        self.assertFalse((self.root / "api-failed" / PLAN_FILE).exists())
        self.assertEqual(path.read_bytes(), before)

    def test_missing_one_fork_evidence_row_cannot_stage_success(self):
        api = PublicAPI(subjects=("First", "Second")).client()
        with self.assertRaisesRegex(Incomplete, "does not cover"):
            prepare(api, self.root / "partial", store=self.store(), run_id=9,
                    inventory=lambda _: (set(), {HEAD: Finding("No exact match; review", ())}))
        self.assertEqual(checked_cursor(self.store())["head"], BASE)
        self.assertFalse((self.root / "partial" / PLAN_FILE).exists())

    def test_remote_reuses_private_identity_and_cas_for_only_the_new_fixed_file(self):
        repo = "naveeneppalapally/upstream-fixture"
        token_root = f"https://api.github.com/repos/{repo}"
        calls = []
        raw = self.store().read_raw()[0]
        visible = "private"

        def private_api(req, timeout):
            nonlocal raw
            assert req.full_url.startswith(token_root)
            assert req.headers["Authorization"] == f"Bearer {CREDENTIAL}"
            route = req.full_url[len(token_root):]
            calls.append((req.method, route))
            if not route:
                result = {"id": 132, "full_name": repo, "default_branch": "main",
                          "private": True, "visibility": visible, "archived": False}
            elif req.method == "GET":
                assert route == f"/contents/{CURSOR_FILE}?ref=main"
                result = {"type": "file", "path": CURSOR_FILE, "encoding": "base64",
                          "size": len(raw), "content": base64.b64encode(raw).decode(), "sha": file_sha(raw)}
            else:
                assert route == f"/contents/{CURSOR_FILE}"
                sent = json.loads(req.data)
                assert sent["branch"] == "main" and sent["sha"] == file_sha(raw)
                raw = base64.b64decode(sent["content"])
                result = {"content": {"path": CURSOR_FILE, "sha": file_sha(raw)}}
            return Response(json.dumps(result).encode())

        remote = RemoteCursor(repo, 132, NS, CREDENTIAL, opener=private_api)
        staged = self.root / "remote"
        prepare(PublicAPI().client(), staged, store=remote, run_id=9, inventory=fixture_tree)
        advance(PublicAPI().client(), staged, remote, run_id=9, artifact_id=11, now=NOW)
        self.assertEqual(checked_cursor(remote)["head"], HEAD)
        self.assertEqual(sum(method == "PUT" for method, _ in calls), 1)
        self.assertTrue(all("incidents.json" not in route for _, route in calls))
        visible = "public"
        with self.assertRaisesRegex(CheckpointError, "not the expected"):
            remote.load()
        self.assertEqual(calls[-1], ("GET", ""))


class EntryPoints(unittest.TestCase):
    def test_preview_and_bootstrap_do_not_construct_remote_storage(self):
        with tempfile.TemporaryDirectory() as work, patch("scripts.upstream_monitor.RemoteCursor") as remote:
            out, local = Path(work) / "out", Path(work) / "new"
            with (patch("scripts.upstream_monitor.Upstream", return_value=PublicAPI().client()),
                  patch("scripts.upstream_monitor.compare_fork", side_effect=fixture_tree), redirect_stdout(StringIO())):
                self.assertEqual(main(["preview", "--base", BASE, "--directory", str(out)], env={}), 0)
                self.assertEqual(main(["bootstrap", "--directory", str(local)], env={}), 0)
                self.assertEqual(main(["bootstrap", "--directory", str(local)], env={}), 1)
            remote.assert_not_called()
            self.assertTrue((out / REPORT_FILE).exists())
            self.assertFalse((out / PLAN_FILE).exists())
            self.assertTrue((local / CURSOR_FILE).exists())
            state = json.loads((local / CURSOR_FILE).read_bytes())["payload"]["state"]
            self.assertEqual(state["head"], HEAD)
            self.assertIsNone(state["report"])

    @staticmethod
    def trusted_environment():
        return {"GITHUB_REPOSITORY": "naveeneppalapally/AerialViews-Plus", "GITHUB_REPOSITORY_ID": "1177138810",
                   "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
                   "GITHUB_WORKFLOW_REF": f"naveeneppalapally/AerialViews-Plus/{WORKFLOW}@refs/heads/main",
                   "GITHUB_EVENT_NAME": "schedule", "GITHUB_SHA": BASE, "GITHUB_RUN_ATTEMPT": "1", "AVP_UPSTREAM_SCHEDULE": CRON,
                   "AVP_UPSTREAM_SCHEDULE_ENABLED": "true"}

    def test_scheduled_cli_waits_for_report_receipt_before_saving(self):
        with tempfile.TemporaryDirectory() as work, redirect_stdout(StringIO()):
            root = Path(work)
            state = root / "state"
            state.mkdir(mode=0o700)
            create_local_checkpoint(LocalCursor(state, NS), cursor_state(NS, BASE))
            env = self.trusted_environment() | {"GITHUB_RUN_ID": "90", "AVP_UPSTREAM_STATE_REPO": "fixture",
                                               "AVP_UPSTREAM_STATE_REPO_ID": "132", "AVP_UPSTREAM_STATE_NAMESPACE": NS,
                                               "AVP_UPSTREAM_STATE_TOKEN": CREDENTIAL}
            argv = ["--directory", str(root / "job")]
            with (patch("scripts.upstream_monitor.Upstream", side_effect=PublicAPI().client),
                  patch("scripts.upstream_monitor.compare_fork", side_effect=fixture_tree),
                  patch("scripts.upstream_monitor.RemoteCursor", side_effect=lambda *_: LocalCursor(state, NS))):
                self.assertEqual(main(["prepare", *argv], env=env), 0)
                self.assertEqual(checked_cursor(LocalCursor(state, NS))["head"], BASE)
                self.assertEqual(main(["advance", *argv], env=env), 1)
                self.assertEqual(checked_cursor(LocalCursor(state, NS))["head"], BASE)
                self.assertEqual(main(["advance", *argv], env=env | {"AVP_UPSTREAM_ARTIFACT_ID": "17"}), 0)
            self.assertEqual(checked_cursor(LocalCursor(state, NS))["head"], HEAD)

    def test_only_trusted_protected_first_schedule_can_open_durable_state(self):
        trusted = self.trusted_environment()
        self.assertTrue(scheduled(trusted))
        with patch("scripts.upstream_monitor.RemoteCursor") as remote, redirect_stdout(StringIO()):
            for key, value in (("GITHUB_EVENT_NAME", "workflow_dispatch"), ("AVP_UPSTREAM_SCHEDULE_ENABLED", "TRUE"),
                               ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_REF_PROTECTED", "false"),
                               ("GITHUB_REPOSITORY_ID", "42"), ("AVP_UPSTREAM_SCHEDULE", "30 3 * * *")):
                with self.subTest(key=key):
                    env = trusted | {key: value}
                    self.assertFalse(scheduled(env))
                    self.assertEqual(main(["prepare", "--directory", "/unused"], env=env), 1)
            remote.assert_not_called()

    def test_scheduled_workflow_and_writer_reject_noncanonical_enable_values(self):
        # Actions string equality is case-insensitive. JSON boolean literals are not.
        workflow = (Path(__file__).resolve().parents[2] / WORKFLOW).read_text()
        predicate = workflow.split("\n  weekly:\n")[1].split("runs-on:")[0]
        flag = "vars.AVP_UPSTREAM_SCHEDULE_ENABLED"
        self.assertIn(f"{flag} == 'true' && fromJSON({flag}) == true", " ".join(predicate.split()))
        for value in ("true", "TRUE", "True", "false", "", " ", "true ", " true", "1", "yes", "unexpected"):
            with self.subTest(value=value):
                self.assertEqual(scheduled(self.trusted_environment() | {"AVP_UPSTREAM_SCHEDULE_ENABLED": value}), value == "true")

    def test_workflow_has_exact_cron_no_pr_trigger_and_writes_only_after_retaining_report(self):
        top = Path(__file__).resolve().parents[2]
        workflow = (top / WORKFLOW).read_text()
        manual_job, scheduled_job = workflow.split("\n  weekly:\n")
        self.assertTrue(scheduled_policy(Path(WORKFLOW).name))
        self.assertEqual(workflow.count(f"- cron: '{CRON}'"), 1)
        for blocked in ("\n  pull_request:", "pull_request_target", "workflow_run:", "contents: write"):
            self.assertNotIn(blocked, workflow)
        self.assertNotIn("secrets.", manual_job)
        self.assertIn("workflow_dispatch:", manual_job)
        producer, writer = scheduled_job.split("\n  checkpoint:\n")
        self.assertIn("needs: weekly", writer)
        # In particular, rerun-failed-jobs must not bypass writer admission merely
        # because the producer succeeded in the previous attempt.
        producer_if = producer.split("    if: >-\n")[1].split("    outputs:")[0]
        writer_if = writer.split("    if: >-\n")[1].split("    runs-on:")[0]
        self.assertEqual(producer_if, writer_if)
        self.assertEqual(producer.count("uses: actions/upload-artifact"), 2)
        for name in ("avp-upstream-review", "avp-upstream-stable"):
            self.assertIn("name: " + name, producer)
        self.assertIn("scripts.upstream_joint finalize", writer)
        self.assertIn("name: avp-upstream-receipt", writer)
        self.assertNotIn("scripts.upstream_monitor advance", workflow)
        self.assertNotIn("pending.json\n", scheduled_job.split("uses: actions/upload-artifact")[1])
        self.assertNotIn(Path(WORKFLOW).name, DEFINITIONS)
