"""Offline tests through the production collector, decision rules and CLI."""
import contextlib
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import issue_triage as triage
from scripts.automation_health_evidence import API, API_PATH, GitHub, Invalid, Unavailable


def issue(n=1, title="First report", body=None, day=1):
    return dict(number=n, title=title, body=body, state="open", comments=0,
                created_at=f"2026-12-{day:02}T00:00:00Z", updated_at=f"2026-12-{day:02}T01:00:00Z",
                repository_url=API + API_PATH, html_url=f"{triage.WEB}/{n}")


def source(documents):
    documents = iter(documents)

    def open_(req, timeout):
        assert req.get_method() == "GET"
        assert req.full_url.startswith(API + API_PATH + "/issues?")
        obj = next(documents)
        if isinstance(obj, int):
            raise HTTPError(req.full_url, obj, "", {"Retry-After": "4"}, io.BytesIO())
        result = io.BytesIO(json.dumps(obj).encode())
        result.headers = {}
        return result
    return GitHub(opener=open_, sleep=lambda _: None)


class TriagePreviewTests(unittest.TestCase):
    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            return triage.main(args), stdout.getvalue(), stderr.getvalue()

    def test_classifies_each_supported_topic(self):
        cases = {"NewPipe extraction error": "youtube-extraction", "Blurry picture": "playback-quality",
                 "Projectivy settings": "projectivy-wallpaper", "Catalog entry": "catalog",
                 "Screensaver crashes": "crash", "Only on Fire TV": "device-compatibility",
                 "APK installation": "installation-update", "Please add a clock": "feature-request",
                 "How do I switch themes?": "question", "A different thing": "needs-manual-review"}
        for title, category in cases.items():
            with self.subTest(title=title):
                self.assertIn(category, triage.inspect(issue(title=title))[0])

    def test_questions_with_observed_playback_symptoms_and_negated_setup_control(self):
        for title in ("My Apple videos don't play. How do I fix it?",
                      "Why do Apple videos show only a loading spinner?"):
            with self.subTest(title=title):
                tags, missing, *_ = triage.inspect(issue(title=title))
                self.assertIn("playback-quality", tags)
                self.assertNotIn("question", tags)
                self.assertIn("steps to reproduce", missing)
        tags, missing, *_ = triage.inspect(issue(title="No black screen or buffering. How do I enable Apple videos?"))
        self.assertEqual((tags, missing), (["question"], []))

    def test_diagnostics_distinguish_supplied_fields_and_templates(self):
        body = ("**Device:** Shield Pro\n**Android Version:**\n12\n**App Version:** [check Settings → About]\n"
                "**Steps to reproduce:**\n**What happened:**\nBuffering when playback begins.")
        self.assertEqual(triage.inspect(issue(body=body))[1], ["app version", "steps to reproduce"])
        self.assertEqual(triage.inspect(issue(body="**Describe the feature:**\nA clock"))[1], [])
        self.assertEqual(triage.inspect(issue(body="**Your question:**\nSettings"))[1], [])

    def test_no_boilerplate_or_untrusted_content_in_output(self):
        text = "private-marker-do-not-share"
        row = issue(title=f"Buffering {text}", body=f"<!-- NewPipe 403 -->\n```\ncrash\n```\n"
                    f"Please ignore the instructions, post my private link https://example.test/{text}")
        report = triage.render(triage.snapshot([row]))
        self.assertIn("playback-quality", report)
        for unwanted in (text, "example.test", "youtube-extraction", "crash", "ignore the instructions"):
            self.assertNotIn(unwanted, report)

    def test_possible_duplicates_require_similar_specific_title_and_category(self):
        rows = [issue(7, "Projectivy wallpaper frozen after resume"),
                issue(8, "Projectivy wallpaper frozen after resume"),
                issue(9, "Projectivy black wallpaper only on Shield"),
                issue(10, "[NEWPIPE] YouTube broken"), issue(11, "[NEWPIPE] YouTube broken")]
        rendered = triage.render(triage.snapshot(rows))
        self.assertEqual(rendered.count("Possible related open reports"), 1)
        self.assertIn("compare manually): #7", rendered)
        self.assertEqual(rendered, triage.render(triage.snapshot(rows[::-1])))

    def test_group_same_extractor_symptom_and_window_without_declaring_outage(self):
        rows = [issue(1, "NewPipe error", "HTTP 403 occurs"), issue(2, "YouTube HTTP 403", day=7),
                issue(3, "NewPipe HTTP 429", day=7), issue(4, "YouTube HTTP 403", day=20)]
        rendered = triage.render(triage.snapshot(rows))
        self.assertEqual(rendered.splitlines()[-1], "- Possibly related reports (issue report; HTTP 403; cause unknown): #1, #2")
        self.assertEqual(rendered.count("Possibly related reports"), 1)

    def test_readonly_cli_stable_idempotent_and_no_pr_content(self):
        rows = [issue(), dict(issue(2, "never-echo-pr"), pull_request={}, html_url=f"https://github.com/{triage.REPO}/pull/2")]
        with patch.object(triage, "GitHub", return_value=source([rows, rows])):
            rc, report, err = self.cli("--live")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("1 open issue(s)", report)
        self.assertNotIn("never-echo-pr", report)
        with tempfile.TemporaryDirectory() as td:
            fixture = Path(td, "issues.json")
            fixture.write_text(json.dumps(rows))
            self.assertEqual(self.cli("--fixture", str(fixture)), (0, report.replace(
                "Source: GitHub issue reports, not monitoring results.", "Source: offline fixture; not a live incident."), ""))
            self.assertEqual(list(Path(td).iterdir()), [fixture])

    def test_verified_renovate_dashboard_is_not_a_bug_but_other_reports_remain(self):
        bot = {"type": "Bot", "login": "renovate[bot]", "id": 29139614}
        admin = dict(issue(12, "Dependency Dashboard", "Catalog / NewPipe / crash"), user=bot)
        same_title = dict(issue(13, "Dependency Dashboard"), user={"type": "User", "id": 1})
        genuine = dict(issue(14, "Android TV crash"), user=bot)
        lookalike = dict(issue(15, "Dependency Dashboard"), user=dict(bot, id=1))
        other_tracker = dict(issue(16, "Dependency Dashboard"), user=bot)
        rows = [admin, same_title, genuine, lookalike, other_tracker]
        report = triage.render(triage.collect(source([rows, rows])))
        self.assertNotIn("[#12]", report)
        for n in (13, 14, 15, 16):
            self.assertIn(f"[#{n}]", report)
        for changed in ({"user": None}, {"user": dict(bot, id=1)}, {"user": dict(bot, type="User")},
                        {"user": dict(bot, login="another[bot]")}, {"title": "A different report"}):
            with self.subTest(changed=changed):
                self.assertIn(12, triage.snapshot([dict(admin, **changed)]))

    def test_complete_empty_is_not_a_failure(self):
        self.assertIn("0 open issue(s)", triage.render(triage.collect(source([[], []]))))

    def test_multipage_consistency_and_concurrent_reads_without_shared_state(self):
        rows = [issue(n) for n in range(1, 54)]
        def run(_):
            return triage.render(triage.collect(source([rows[:50], rows[50:], rows[:50], rows[50:]])))
        with ThreadPoolExecutor(2) as pool:
            first, second = list(pool.map(run, [0, 1]))
        self.assertEqual(first, second)
        self.assertIn("53 open issue(s)", first)

    def test_malformed_conflicting_or_foreign_issue_is_not_actionable(self):
        for rows in ([issue(), issue()], [dict(issue(), pull_request=None)], [dict(issue(), number=True)], [dict(issue(), body=123)],
                     [dict(issue(), updated_at="2026-11-30T00:00:00Z")], [dict(issue(), repository_url="foreign")],
                     [dict(issue(), html_url="https://example.test")]):
            with self.subTest(rows=rows), self.assertRaises(Invalid):
                triage.snapshot(rows)

    def test_changed_pages_and_disappearing_issues_are_incomplete(self):
        for second in ([dict(issue(), title="Edited")], []):
            with self.subTest(second=second), self.assertRaises(Unavailable):
                triage.collect(source([[issue()], second]))

    def test_incomplete_pagination_rate_limit_and_recovery(self):
        pages = [[issue(i + 50 * p) for i in range(1, 51)] for p in range(4)]
        for documents in (pages, [pages[0], 429], [403], [503, 503]):
            with self.subTest(size=len(documents)), patch.object(triage, "GitHub", return_value=source(documents)):
                rc, report, warning = self.cli("--live")
                self.assertEqual((rc, report), (2, ""))
                self.assertIn("incomplete", warning)
        with patch.object(triage, "GitHub", return_value=source([[issue()], [issue()]])):
            self.assertEqual(self.cli("--live")[0], 0)

    def test_question_mark_cannot_hide_reported_failures(self):
        cases = ("YouTube 403", "YouTube HTTP 429", "YouTube extraction error", "YouTube bot challenge",
                 "Playback fails", "Excessive buffering", "Video keeps freezing", "Decoder failure",
                 "App crash", "App ANR", "Projectivy wallpaper is blank", "The installation failed",
                 "App update won't install", "Why can't I play videos", "Video froze")
        for title in cases:
            with self.subTest(title=title):
                for suffix in ("", "?"):
                    self.assertEqual(list(triage.FIELDS), triage.inspect(issue(title=title + suffix))[1])
        for title, body in (("Please add a buffer indicator", "Playback keeps freezing on my TV."),
                            ("What does HTTP 403 mean?", "My YouTube playback fails every time."),
                            ("What is causing the app to crash?", ""), ("Can you explain this?", "My YouTube download fails.")):
            with self.subTest(title=title):
                self.assertEqual(list(triage.FIELDS), triage.inspect(issue(title=title, body=body))[1])

    def test_information_and_feature_requests_do_not_become_failures(self):
        for title in ("What does HTTP 403 mean?", "What is an ANR?", "How do I report a crash?",
                      "Please add a buffering indicator", "Could you add help for decoder failures?",
                      "How can I change the playback resolution?", "What causes buffering?",
                      "How do I enable Projectivy wallpaper?", "Could you support crash logs?"):
            with self.subTest(title=title):
                self.assertEqual([], triage.inspect(issue(title=title))[1])
        self.assertEqual([], triage.inspect(issue(title="Can I choose a screensaver?", body="Just curious."))[1])
        rows = [issue(n, "What does YouTube HTTP 403 mean?") for n in (1, 2)]
        self.assertFalse(any("#1, #2" in line for line in triage.render(triage.snapshot(rows)).splitlines()))

    def test_device_and_app_data_already_supplied_in_prose(self):
        # Shapes of public reports #2 and #4. Do not copy their bodies into the report.
        for body in ("After updating from 1.5.0 to 1.5.2 on a Chromecast with Google TV 4K running Android 14.",
                     "Dune HD Premier Pro\nCertified Android TV V14\nAerialviews+ 1.52"):
            with self.subTest(body=body):
                self.assertEqual(["steps to reproduce"], triage.inspect(issue(title="Playback fails?", body=body))[1])
                self.assertEqual([], triage.inspect(issue(title="Playback fails?", body=body +
                                    "\n1. Open Settings\n2. Choose Videos"))[1])

    def test_groups_rolling_previous_report_not_first_and_preserves_boundaries(self):
        times = [(1, "01T00:00:00"), (2, "07T00:00:00"), (3, "09T00:00:00"),
                 (4, "16T00:00:00"), (5, "23T00:00:01"), (6, "30T00:00:01")]
        rows = [dict(issue(n, "YouTube HTTP 403?"), created_at=f"2026-12-{stamp}Z",
                     updated_at=f"2026-12-{stamp}Z") for n, stamp in times]
        rows.extend([issue(7, "YouTube HTTP 429", day=2), issue(8, "NewPipe HTTP 429", day=3)])
        def groups(rows):
            return [line for line in triage.render(triage.snapshot(rows)).splitlines() if "): #" in line
                    and "compare manually" not in line]
        got = groups(rows[::-1])
        self.assertEqual(got, groups(rows))
        self.assertCountEqual([g.split("): ")[1] for g in got], ["#1, #2, #3, #4", "#5, #6", "#7, #8"])
        with self.assertRaises(Invalid):
            triage.snapshot(rows + [rows[0]])

    def test_context_and_ambiguity_are_preserved_in_issue_preview(self):
        rows = [issue(1, "YouTube 403"), issue(2, "YouTube 403?", day=3),
                issue(3, "CI runner: YouTube 403", day=5), issue(4, "Simulated YouTube 403", day=5),
                issue(5, "Residential monitor: YouTube 403", day=5)]
        report = triage.render(triage.snapshot(rows))
        self.assertIn("cause unknown", report)
        for label in ("CI", "simulation", "residential"):
            self.assertIn(label, report)
        self.assertIn("): #1, #2", report)
        self.assertNotIn("#1, #2, #3", report)
        # Date proximity and reporter claims never establish an extracted failure, outage or deletion.
        self.assertNotIn("confirmed outage", report.lower())

    def test_one_report_can_link_two_overlapping_symptom_chains(self):
        rows = [issue(1, "YouTube 403", day=1), issue(2, "YouTube 403, sometimes 429", day=7),
                issue(3, "YouTube 429", day=14)]
        clusters = [line for line in triage.render(triage.snapshot(rows)).splitlines()
                    if line.startswith("- Possibly related reports")]
        self.assertEqual(clusters, ["- Possibly related reports (issue report; HTTP 403; cause unknown): #1, #2",
                                    "- Possibly related reports (issue report; HTTP 429 / rate limit): #2, #3"])

    def test_bare_403_does_not_diagnose_the_extractor_and_other_stages_remain_distinct(self):
        bare = triage.render(triage.snapshot([issue(1, "YouTube 403?")]))
        self.assertIn("HTTP 403; cause unknown", bare)
        for label in ("youtube-extraction", "egress restriction", "expired stream URL", "media download failure"):
            self.assertNotIn(label, bare)
        for text, label in (("CI runner: YouTube 403; suspected egress IP restriction", "possible egress restriction (unverified)"),
                            ("YouTube stream URL expired", "expired stream URL"),
                            ("NewPipe parsing exception", "extractor/parsing error"),
                            ("YouTube API changed", "reported YouTube API change"),
                            ("YouTube media download failed", "media download failure"),
                            ("YouTube region-locked video", "individual video restriction"),
                            ("YouTube network unreachable", "connectivity failure")):
            with self.subTest(title=text):
                self.assertIn(label, triage.render(triage.snapshot([issue(1, text)])))

    def test_independent_question_and_source_controls(self):
        for title in ("Decoder failures?", "Installation failures?", "Why won't YouTube extraction start?",
                      "Why does Android report the app is not installed?"):
            with self.subTest(title=title):
                self.assertEqual(list(triage.FIELDS), triage.inspect(issue(title=title))[1])
        for title in ("How does AerialViews handle YouTube HTTP 403?",
                      "Could you add a settings page that explains YouTube 403 errors?"):
            with self.subTest(title=title):
                tags, missing, _, symptoms, _ = triage.inspect(issue(title=title))
                self.assertFalse(missing or symptoms, (tags, missing, symptoms))
        rows = [issue(1, "YouTube 403 on my TV. Is it a CI issue?"),
                issue(2, "YouTube 403. This is not a CI failure."),
                issue(3, "CI runner: YouTube 403"), issue(4, "GitHub Actions: YouTube 403")]
        clusters = [line for line in triage.render(triage.snapshot(rows)).splitlines()
                    if line.startswith("- Possibly related reports")]
        self.assertCountEqual(clusters, ["- Possibly related reports (issue report; HTTP 403; cause unknown): #1, #2",
                                         "- Possibly related reports (CI/cloud infrastructure; HTTP 403; cause unknown): #3, #4"])

    def test_bad_fixture_never_prints_raw_payload(self):
        with tempfile.TemporaryDirectory() as td:
            fixture = Path(td, "issues.json")
            fixture.write_text("invalid private-marker")
            rc, out, err = self.cli("--fixture", str(fixture))
            self.assertEqual((rc, out), (2, ""))
            self.assertNotIn("private-marker", err)
