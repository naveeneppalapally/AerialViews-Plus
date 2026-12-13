#!/usr/bin/env python3
"""Verify Android connectedTest JUnit XML results against empty or narrow discovery."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

DEFAULT_RESULTS_DIR = Path("app/build/outputs/androidTest-results/connected")

DEFAULT_REQUIRED_CLASSES = (
    # Deterministic screensaver playback & lifecycle coverage
    "com.neilturner.aerialviews.ui.screensaver.ScreensaverYouTubeBehaviorTest",
    "com.neilturner.aerialviews.ui.core.SegmentPlaybackAccuracyTest",
    "com.neilturner.aerialviews.ui.core.NetworkFailurePlaybackTest",
    "com.neilturner.aerialviews.quality.CodecPlaybackIntegrationTest",
    "com.neilturner.aerialviews.ui.screensaver.LifecycleAndMemoryStabilityTest",
    # Deterministic Projectivy wallpaper & source-mix coverage
    "com.neilturner.aerialviews.services.projectivy.WallpaperProviderServiceTest",
    "com.neilturner.aerialviews.services.projectivy.WallpaperProviderServiceMixTest",
)

DEFAULT_FORBIDDEN_CLASSES = (
    # Excluded from deterministic TV PR smoke: live YouTube network, long soak, reboot
    "com.neilturner.aerialviews.ui.core.YouTubeStreamingSmokeTest",
    "com.neilturner.aerialviews.ui.screensaver.PlaybackSoakTest",
    "com.neilturner.aerialviews.services.projectivy.WallpaperProviderServiceRebootPersistenceTest",
)


@dataclass(frozen=True)
class ConnectedTestAudit:
    xml_files: int
    total_tests: int
    executed_tests: int
    failed_tests: int
    error_tests: int
    skipped_tests: int
    executed_by_class: dict[str, int]
    errors: list[str]

    @property
    def ok(self) -> bool:
        return not self.errors


def audit_connected_results(
    results_dir: Path,
    required_classes: tuple[str, ...] = DEFAULT_REQUIRED_CLASSES,
    forbidden_classes: tuple[str, ...] = DEFAULT_FORBIDDEN_CLASSES,
    allow_skipped: bool = False,
) -> ConnectedTestAudit:
    errors: list[str] = []
    if not results_dir.exists():
        return ConnectedTestAudit(
            xml_files=0,
            total_tests=0,
            executed_tests=0,
            failed_tests=0,
            error_tests=0,
            skipped_tests=0,
            executed_by_class={},
            errors=[f"Connected test results directory does not exist: {results_dir}"],
        )

    xml_paths = sorted(p for p in results_dir.rglob("*.xml") if p.is_file())
    if not xml_paths:
        return ConnectedTestAudit(
            xml_files=0,
            total_tests=0,
            executed_tests=0,
            failed_tests=0,
            error_tests=0,
            skipped_tests=0,
            executed_by_class={},
            errors=[f"No connected test JUnit XML files found under: {results_dir}"],
        )

    total_tests = 0
    executed_tests = 0
    failed_tests = 0
    error_tests = 0
    skipped_tests = 0
    executed_by_class: dict[str, int] = {}

    for xml_path in xml_paths:
        try:
            tree = ET.parse(xml_path)
        except ET.ParseError as exc:
            errors.append(f"Malformed JUnit XML {xml_path}: {exc}")
            continue

        root = tree.getroot()
        suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
        if not suites:
            errors.append(f"No <testsuite> element in JUnit XML {xml_path}")
            continue

        for suite in suites:
            suite_failures = int(suite.attrib.get("failures", "0"))
            suite_errors = int(suite.attrib.get("errors", "0"))
            suite_skipped = int(suite.attrib.get("skipped", "0"))
            failed_tests += suite_failures
            error_tests += suite_errors
            skipped_tests += suite_skipped

            cases = list(suite.findall("testcase"))
            total_tests += len(cases)
            for case in cases:
                classname = (case.attrib.get("classname") or "").strip()
                is_skipped = case.find("skipped") is not None
                if is_skipped:
                    continue
                executed_tests += 1
                if classname:
                    executed_by_class[classname] = executed_by_class.get(classname, 0) + 1

    if executed_tests <= 0:
        errors.append("Connected test run executed 0 test cases (empty discovery or all skipped).")
    if failed_tests > 0 or error_tests > 0:
        errors.append(
            f"Connected test run reported failures={failed_tests}, errors={error_tests}."
        )
    if not allow_skipped and skipped_tests > 0:
        errors.append(f"Connected test run unexpectedly skipped {skipped_tests} test case(s).")

    missing_required = [cls for cls in required_classes if executed_by_class.get(cls, 0) <= 0]
    if missing_required:
        errors.append(
            "Representative deterministic test classes did not execute: "
            + ", ".join(missing_required)
        )

    unexpected_forbidden = [cls for cls in forbidden_classes if executed_by_class.get(cls, 0) > 0]
    if unexpected_forbidden:
        errors.append(
            "Excluded non-deterministic/soak/reboot classes unexpectedly executed: "
            + ", ".join(unexpected_forbidden)
        )

    return ConnectedTestAudit(
        xml_files=len(xml_paths),
        total_tests=total_tests,
        executed_tests=executed_tests,
        failed_tests=failed_tests,
        error_tests=error_tests,
        skipped_tests=skipped_tests,
        executed_by_class=executed_by_class,
        errors=errors,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=DEFAULT_RESULTS_DIR,
        help="Directory containing connectedTest JUnit XML files.",
    )
    parser.add_argument(
        "--require-class",
        action="append",
        dest="required_classes",
        default=None,
        help="Required test FQCN (repeatable; defaults to playback & Projectivy representatives).",
    )
    parser.add_argument(
        "--forbid-class",
        action="append",
        dest="forbidden_classes",
        default=None,
        help="Forbidden/excluded test FQCN (repeatable; defaults to live/soak/reboot classes).",
    )
    parser.add_argument(
        "--allow-skipped",
        action="store_true",
        help="Allow skipped test cases.",
    )
    args = parser.parse_args(argv)

    required = tuple(args.required_classes) if args.required_classes else DEFAULT_REQUIRED_CLASSES
    forbidden = tuple(args.forbidden_classes) if args.forbidden_classes else DEFAULT_FORBIDDEN_CLASSES

    audit = audit_connected_results(
        results_dir=args.results_dir,
        required_classes=required,
        forbidden_classes=forbidden,
        allow_skipped=args.allow_skipped,
    )
    print(
        f"connectedTest XML audit: files={audit.xml_files}, total={audit.total_tests}, "
        f"executed={audit.executed_tests}, classes={len(audit.executed_by_class)}, "
        f"failures={audit.failed_tests}, errors={audit.error_tests}, skipped={audit.skipped_tests}"
    )
    if not audit.ok:
        for err in audit.errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
