"""Exercise the real file policy with small, non-executable workflow fixtures."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import automation_health as health


class CronPolicyTests(unittest.TestCase):
    def check(self, document, expected):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            workflows = root / ".github" / "workflows"
            workflows.mkdir(parents=True)
            (workflows / health.UPSTREAM.file).write_text(document)
            with patch.object(health, "__file__", str(root / "scripts" / "automation_health.py")):
                self.assertIs(health.scheduled_policy(health.UPSTREAM.file), expected, document)

    def test_manual_and_exact_reviewed_schedule(self):
        self.check("on:\n  workflow_dispatch:\n    inputs:\n      base_sha:\n        required: true\n", False)
        self.check("on:\n  workflow_dispatch:\n  schedule:\n    - cron: '35 4 * * 1'\n", True)

    def test_upstream_schedule_also_requires_manual_dispatch(self):
        self.check("on:\n  schedule:\n    - cron: '35 4 * * 1'\n", None)

    def test_supported_quotes_comments_and_whitespace(self):
        self.check('"on":\n  "schedule": # approved cadence\n    # first and only slot\n'
                   '    - "cron": "35 4 * * 1"  # Monday\n  workflow_dispatch:\n', True)
        self.check("on:\n   workflow_dispatch:\n   schedule:\n       - cron: 35 4 * * 1\n", True)
        self.check("on: workflow_dispatch # manual only\n", False)

    def test_second_cron_with_inline_comment_cannot_hide(self):
        self.check("on:\n  workflow_dispatch:\n  schedule:\n"
                   "    - cron: '35 4 * * 1'\n    - cron: '0 0 * * *' # extra slot\n", None)

    def test_every_schedule_entry_must_be_recognized(self):
        start = "on:\n  workflow_dispatch:\n  schedule:\n    - cron: '35 4 * * 1'\n"
        for extra in ("    - cron: '35 4 * * 1'", "    - cron: '0 0 * * *'",
                      '    - {cron: "0 0 * * *"}', "      timezone: America/New_York",
                      "  schedule:\n    - cron: '0 0 * * *'"):
            with self.subTest(extra=extra):
                self.check(start + extra + "\n", None)
        self.check("on:\n  workflow_dispatch:\n  schedule:\n    - cron: '0 0 * * *'\n", None)

    def test_unapproved_events_do_not_prove_manual_or_scheduled_policy(self):
        for event in ("push", "pull_request_target", "workflow_run"):
            for schedule in ("", "  schedule:\n    - cron: '35 4 * * 1'\n"):
                with self.subTest(event=event, scheduled=bool(schedule)):
                    self.check("on:\n  workflow_dispatch:\n" + schedule + "  " + event + ":\n", None)

    def test_ambiguous_or_unsupported_trigger_structure_is_unknown(self):
        start = "on:\n  workflow_dispatch:\n  schedule:\n    - cron: '35 4 * * 1'\n"
        for tail in ('"on":\n  push:', "  <<: *more_events", "   unexpected:",
                     "on: [push]", "---\non:\n  workflow_dispatch:"):
            with self.subTest(tail=tail):
                self.check(start + tail + "\n", None)
        self.check("on:\n  workflow_dispatch:\n  workflow_dispatch:\n", None)

    def test_existing_other_workflow_event_sets_are_preserved(self):
        for spec in (health.STATS, health.TV_SOAK, health.OPTIONAL):
            with self.subTest(file=spec.file):
                self.assertIs(health.scheduled_policy(spec.file), True)
