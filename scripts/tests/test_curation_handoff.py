"""Offline phone/PC CLI checks. Never open an actual website, USB device or catalog writer."""

from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import curation_handoff as usb
import curation_policy as policy
import daily_curator as daily
import local_cpu_audit as cpu

VID = "aBcdEf01234"
CID = "UC0000000000000000000000"
ENTRY = {"id": VID, "title": "Mountain clouds", "duration": 600, "channel_id": CID, "channel": "Vista"}
NOW = 1700000000


def read(path):
    return json.loads(path.read_bytes())


class PhoneHandoffTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        enter = stack.enter_context
        root = Path(enter(tempfile.TemporaryDirectory()))
        self.phone, self.pc = root / "phone", root / "pc"
        self.phone.mkdir(mode=0o700)
        self.catalog = root / "catalog.json"
        policy.save_json(self.catalog, [])
        enter(patch.object(usb, "DEFAULT_CATALOG", self.catalog))
        self.registry = self.phone / "registry.json"
        policy.save_json(self.registry, {"channels": {CID: {
            "channel_id": CID, "channel": "Vista", "pool": "good", "pass_vids": [], "fail_vids": [],
        }}})
        self.queue = self.phone / "curation_retry.json"
        self.summary = self.phone / "phone_discovery_summary.json"
        self.request = Path(f"exchange/requests/{VID}.json")
        self.receipt = Path(f"exchange/receipts/{VID}.json")
        self.clock = enter(patch.object(daily.time, "time", return_value=NOW))
        enter(patch.object(daily.time, "sleep"))
        enter(patch.object(daily, "yt_dlp", MagicMock()))
        self.flat = enter(patch.object(daily, "_extract_flat", return_value=[ENTRY]))
        enter(patch.object(daily, "_collect_new_channels", side_effect=AssertionError("No search")))
        self.call = enter(patch.object(daily.subprocess, "call", side_effect=self.cpu_cli))
        self.dependencies = enter(patch.object(cpu, "_audit_environment_missing", return_value=["numpy", "ffmpeg"]))
        ydl = enter(patch.object(cpu, "yt_dlp", MagicMock()))
        self.extract = ydl.YoutubeDL.return_value.__enter__.return_value.extract_info
        self.extract.return_value = dict(ENTRY, duration=420, formats=[{
            "width": 3840, "height": 2160, "url": "https://fixture.invalid/private",
            "acodec": "none", "vcodec": "vp9",
        }])
        self.watch = enter(patch.object(cpu, "_fetch_watch_ai_metadata", return_value={
            "ok": True, "videoId": VID, "disclosure_state": "clear",
        }))
        frames = [(float(i), object()) for i in range(3)]
        self.frames = enter(patch.object(cpu, "_grab_frames_and_motion", return_value=(frames, [5, 6, 7])))
        enter(patch.object(cpu, "_check_black_bars", return_value={"has_bars": False}))
        enter(patch.object(cpu, "_compute_fullframe_watermark_grid", return_value=({}, {}, {}, None, [])))
        enter(patch.object(cpu, "_compute_frame_quality_metrics", return_value={"mean_sharpness": 20.0}))
        self.ocr = enter(patch.object(cpu, "_run_ocr_overlay_check", return_value={
            "available": True, "complete": True, "flagged": False, "hits": [], "passes": 2,
        }))
        self.clip = enter(patch.object(cpu, "is_clip_available", return_value=True))
        self.score = enter(patch.object(cpu, "score_frames_clip", return_value={
            "available": True, "top_scene": "NATURE", "mean_junk_prob": 0.01, "flagged_non_scenic": False,
        }))
        enter(patch.object(cpu, "detect_intro_bounds", return_value=(15000, 405000, {})))
        enter(patch.object(cpu, "_save_preview"))
        enter(patch.object(cpu.urllib.request, "urlopen", side_effect=AssertionError("No live HTTP")))

    def cpu_cli(self, cmd, *, pass_fds, timeout=None):
        self.assertTrue(pass_fds)
        self.assertEqual(cmd[1], "-BE")
        if timeout:
            for flag in ("--fresh", "--metadata-only", "--no-clip", "--skip-audio", "--no-intro-detect"):
                self.assertNotIn(flag, cmd)
        with patch.object(sys, "argv", cmd[2:]):
            return cpu.main()

    def phone_cli(self, *args):
        with patch.object(sys, "argv", ["daily_curator.py", "--out", str(self.phone),
                                        "--catalog", str(self.catalog), "--phone-discovery", *args]):
            return daily.main()

    def transfer(self, action):
        root = self.pc if action in {"init", "audit"} else self.phone
        vid = ["--video-id", VID] if action in {"audit", "ack"} else []
        return usb.main([action, "--state", str(root), *vid])

    def prepare(self):
        self.assertEqual(self.phone_cli(), 3)
        self.assertEqual(self.transfer("export"), 0)
        self.assertEqual(self.transfer("init"), 0)
        shutil.copy(self.phone / self.request, self.pc / self.request)
        self.dependencies.return_value = []

    def test_queue_to_pc_and_back_with_duplicate_deliveries(self):
        self.prepare()
        pending = read(self.queue)["pending"][VID]
        self.assertEqual(pending["candidate"]["duration_s"], 420)
        self.assertEqual(pending["candidate"]["endMs"], 405000)
        self.assertEqual(read(self.summary)["status"], "queued")
        self.assertEqual(read(self.phone / "marathon_all.json")[0]["status"], policy.PENDING_FULL_AUDIT)
        self.assertEqual(read(self.phone / "marathon_winners.json"), [])
        self.assertEqual(self.frames.call_count, 0)
        self.assertEqual(self.flat.call_args.args[1], 4)
        wire = self.pc / self.request
        self.assertEqual(wire.stat().st_mode & 0o777, 0o600)
        for value in ("https://", "Vista", "Mountain clouds", "private"):
            self.assertNotIn(value, json.dumps(read(wire)["candidate"]))
        self.assertEqual(self.transfer("audit"), 0)
        self.assertEqual(self.transfer("audit"), 0)
        self.assertEqual(self.score.call_count, 1)
        self.assertEqual(self.ocr.call_count, 1)
        self.assertEqual(read(self.pc / "registry.json")["channels"][CID]["pass_vids"], [VID])
        self.assertEqual(read(self.pc / self.receipt)["status"], "REVIEW")
        self.assertEqual(self.transfer("ack"), 1)  # Interrupted copy, no data lost.
        self.assertIn(VID, read(self.queue)["pending"])
        shutil.copy(self.pc / self.receipt, self.phone / self.receipt)
        self.assertEqual(self.transfer("ack"), 0)
        self.assertEqual(self.transfer("ack"), 0)
        self.assertEqual(self.phone_cli(), 0)
        self.assertEqual(read(self.queue)["pending"], {})
        self.assertEqual(read(self.phone / "pending_full_audit.json"), [])
        self.assertEqual(read(self.registry)["channels"][CID]["pass_vids"], [])
        self.assertEqual(self.extract.call_count, 2)  # one metadata pass + one full evaluation
        self.assertEqual(read(self.catalog), [])

    def test_unknown_disclosure_retries_and_rechecks(self):
        self.watch.return_value["disclosure_state"] = "unknown"
        self.assertEqual(self.phone_cli(), 3)
        self.assertEqual(read(self.summary)["status"], "partial")
        self.assertEqual(read(self.queue)["pending"][VID]["retry_after"], NOW + daily.DAY)
        self.assertEqual(self.transfer("export"), 0)
        self.assertFalse((self.phone / self.request).exists())
        self.clock.return_value += daily.DAY
        self.watch.return_value["disclosure_state"] = "clear"
        self.assertEqual(self.phone_cli(), 3)
        self.assertEqual(read(self.summary)["status"], "queued")
        self.assertEqual(self.extract.call_count, 2)
        self.assertEqual(self.frames.call_count, 0)

    def test_metadata_disclosure_and_resolution_rejections_do_not_queue(self):
        self.watch.return_value["disclosure_state"] = "disclosed"
        self.extract.return_value["formats"][0]["width"] = 1280
        self.assertEqual(self.phone_cli(), 0)
        self.assertEqual(read(self.summary)["queued"], 0)
        self.assertEqual(read(self.phone / "marathon_all.json")[0]["flags"], ["AI_DISCLOSED", "NOT_4K_LANDSCAPE"])
        self.assertEqual(self.frames.call_count, 0)

    def test_empty_sources_are_bounded_and_rotate(self):
        reg = read(self.registry)
        for index, pool in enumerate(("good", "mixed", "mixed"), 1):
            channel = CID[:-1] + str(index)
            reg["channels"][channel] = dict(reg["channels"][CID], channel_id=channel, pool=pool)
        policy.save_json(self.registry, reg)
        self.flat.return_value = [dict(ENTRY, title="AI-generated")] * 4 + [ENTRY]
        self.assertEqual(self.phone_cli("--existing-quota", "500", "--new-quota", "500"), 0)
        self.assertEqual(self.flat.call_count, 2)
        self.assertEqual(self.extract.call_count, 0)
        self.assertEqual(read(self.registry)["channel_cursor"], {"good": 1, "mixed": 1})
        self.assertEqual(read(self.summary)["status"], "empty")
        self.assertEqual(self.transfer("export"), 0)

    def test_reject_conflicting_run_and_preserve_original_pending_entry(self):
        self.prepare()
        self.assertEqual(self.transfer("audit"), 0)
        shutil.copy(self.pc / self.receipt, self.phone / self.receipt)
        state = read(self.queue)
        entry = state["pending"][VID]
        entry["phone_run_id"] = "d" * 32
        entry.pop("export_id")
        policy.save_json(self.queue, state)
        self.assertEqual(self.transfer("export"), 0)
        self.assertEqual(self.transfer("ack"), 1)
        self.assertIn(VID, read(self.queue)["pending"])
        shutil.copy(self.phone / self.request, self.pc / self.request)
        self.assertEqual(self.transfer("audit"), 1)
        self.assertEqual(self.frames.call_count, 1)

    def test_pc_missing_clip_no_receipt_and_no_promotion(self):
        self.prepare()
        self.clip.return_value = False
        self.assertEqual(self.transfer("audit"), 3)
        self.assertEqual(self.transfer("audit"), 3)
        self.assertEqual(self.frames.call_count, 1)
        self.assertFalse((self.pc / self.receipt).exists())
        self.assertFalse((self.pc / "registry.json").exists())
        self.assertIn(VID, read(self.queue)["pending"])

    def test_pc_rate_limit_stops_all_retries_and_never_acks(self):
        self.prepare()
        self.extract.side_effect = RuntimeError("HTTP 429")
        self.assertEqual(self.transfer("audit"), 2)
        self.assertEqual(self.transfer("audit"), 2)
        self.assertEqual(self.extract.call_count, 2)
        self.assertFalse((self.pc / self.receipt).exists())

    def test_rejected_reason_retained_and_old_ack_cannot_erase_newer_item(self):
        self.prepare()
        self.ocr.return_value.update(flagged=True, hits=["test.example"])
        self.assertEqual(self.transfer("audit"), 0)
        receipt = read(self.pc / self.receipt)
        self.assertEqual(receipt["reason"], "OCR_CAPTION_OVERLAY")
        policy.save_json(self.phone / self.receipt, dict(receipt, run_id="0" * 32))
        self.assertEqual(self.transfer("ack"), 1)
        self.assertIn(VID, read(self.queue)["pending"])
        shutil.copy(self.pc / self.receipt, self.phone / self.receipt)
        self.assertEqual(self.transfer("ack"), 0)
        self.assertEqual(read(self.queue)["phone_receipts"][VID], receipt)
        self.assertEqual(read(self.pc / "registry.json")["channels"][CID]["fail_vids"], [VID])

    def test_pc_avoids_duplicate_after_catalog_update(self):
        self.prepare()
        policy.save_json(self.catalog, [{"videoId": VID}])
        self.assertEqual(self.transfer("audit"), 0)
        self.assertEqual(read(self.pc / self.receipt)["reason"], "CATALOG_DUPLICATE")
        self.assertEqual(self.extract.call_count, 1)

    def test_stale_malformed_or_untrusted_transport_rejected_before_audit(self):
        self.prepare()
        path = self.pc / self.request
        original = read(path)
        for change in ({"exported_at": NOW - 99999}, {"exported_at": NOW + 99999},
                       {"audit_version": True}, {"run_id": "f" * 32}, {"evil": 1},
                       {"candidate": dict(original["candidate"], url="file:///tmp/input")},
                       {"candidate": dict(original["candidate"], videoId="../invalid!")}):
            with self.subTest(change=change):
                changed = dict(original, **change)
                changed.pop("checksum")
                policy.save_json(path, dict(changed, checksum=usb._digest(changed)))
                self.assertEqual(self.transfer("audit"), 1)
        for value in (b"{", b" " * 4097, b'{"key":1,"key":1}'):
            path.write_bytes(value)
            self.assertEqual(self.transfer("audit"), 1)
        policy.save_json(path, original)
        path.chmod(0o644)
        self.assertEqual(self.transfer("audit"), 1)
        path.unlink()
        path.symlink_to(self.phone / self.request)
        self.assertEqual(self.transfer("audit"), 1)
        self.assertEqual(self.extract.call_count, 1)

    def test_reexport_after_offline_interval_reuses_durable_audit(self):
        self.prepare()
        initial = read(self.phone / self.request)
        self.assertEqual(self.transfer("audit"), 0)
        self.clock.return_value += 3 * daily.DAY
        self.assertEqual(self.transfer("audit"), 1)
        self.assertEqual(self.transfer("export"), 0)
        self.assertEqual(read(self.phone / self.request)["request_id"], initial["request_id"])
        shutil.copy(self.phone / self.request, self.pc / self.request)
        self.assertEqual(self.transfer("audit"), 0)
        self.assertEqual(self.frames.call_count, 1)

    def test_resume_after_scoring_before_receipt_does_not_repeat_audit_or_score(self):
        self.prepare()
        original = usb._write

        def interrupt(path, data):
            if path.name == "result.json":
                raise OSError("fixture interruption")
            original(path, data)

        with patch.object(usb, "_write", side_effect=interrupt):
            self.assertEqual(self.transfer("audit"), 1)
        self.assertEqual(self.transfer("audit"), 0)
        self.assertEqual(self.frames.call_count, 1)
        self.assertEqual(read(self.pc / "registry.json")["channels"][CID]["passes"], 1)


class PhoneProcessTest(unittest.TestCase):
    def test_real_separate_phone_process_without_media_dependencies(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            slot = path / "slot"
            scripts = slot / "scripts"
            scripts.mkdir(parents=True)
            for name in ("daily_curator", "curation_policy", "local_cpu_audit", "poi_formatter", "curation_handoff"):
                shutil.copy(daily.SCRIPT_DIR / f"{name}.py", scripts)
            channels = scripts / "channels"
            channels.mkdir()
            policy.save_json(channels / "blocked_channels.json", [{"channel": "Banned"}])
            policy.save_json(channels / "channel_registry.json", {"channels": {
                CID: {"channel_id": CID, "channel": "Vista", "pool": "good", "pass_vids": [], "fail_vids": []},
            }})
            (slot / "bundle-manifest.json").write_text("{}")
            catalog = path / "catalog.json"
            policy.save_json(catalog, [])
            for package in ("numpy", "PIL"):
                (scripts / f"{package}.py").write_text("raise ImportError('absent in phone fixture')")
            # Stand-in extractor and watch response; no sockets, media or model weights.
            (scripts / "yt_dlp.py").write_text(f"ENTRY = {ENTRY!r}\n" + '''
import io, json, socket, urllib.request

def deny(*args, **kwargs):
    raise AssertionError("No network in phone fixture")

socket.create_connection = deny
data = {
    "currentVideoEndpoint": {"watchEndpoint": {"videoId": ENTRY["id"]}},
    "contents": {"twoColumnWatchNextResults": {"results": {"results": {"contents": [
        {"videoPrimaryInfoRenderer": {"title": {"simpleText": ENTRY["title"]}}},
        {"videoSecondaryInfoRenderer": {"videoOwnerRenderer": {"title": {"simpleText": ENTRY["channel"]}}}},
    ]}}}},
}
urllib.request.urlopen = lambda *a, **kw: io.BytesIO(json.dumps(data).encode())

class YoutubeDL:
    def __init__(self, opts):
        self.flat = opts.get("extract_flat")
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        pass
    def extract_info(self, url, download):
        assert not download
        if self.flat:
            return {"entries": [ENTRY]}
        return dict(ENTRY, formats=[{"vcodec": "vp9", "width": 3840, "height": 2160}])
''')
            out = path / "state"
            run = subprocess.run([sys.executable, "-BE", scripts / "daily_curator.py", "--phone-discovery",
                                  "--out", out, "--catalog", catalog, "--delay", "0"],
                                 timeout=20, capture_output=True, text=True)
            self.assertEqual(run.returncode, 3, run.stdout + run.stderr)
            self.assertEqual(read(out / "phone_discovery_summary.json")["status"], "queued")
            subprocess.run([sys.executable, "-BE", scripts / "curation_handoff.py", "export", "--state", out],
                           check=True, timeout=20)
            self.assertTrue((out / f"exchange/requests/{VID}.json").is_file())
            self.assertEqual(read(catalog), [])
