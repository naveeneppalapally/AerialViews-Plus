"""Measured ZIPs, connected JUnit XML and per-method instrumentation logs; no device or network."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import performance_advisory as a


class AdvisoryTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        self.d = Path(self.t.name)
        self.xml = self.d / "TEST-emu.xml"
        self.ctx = dict.fromkeys(("api","abi","fingerprint","emulator","runner_image","runner_revision","cpu_model",
                                 "cores","ram_mib","gpu","variant","suite","warmup","profile","fixture_protocol"), "test")
        self.ctx.update(api="34", abi="x86", variant="githubDebug", fixture_protocol="advisory-v1")
        self.suite = ET.Element("testsuite", tests=str(len(a.METHODS)), failures="0", errors="0", skipped="0")
        for method in a.METHODS:
            classname, name = method.split("#")
            ET.SubElement(self.suite, "testcase", name=name, classname=a.NS+classname)
        ET.ElementTree(self.suite).write(self.xml)
        self.log(a.START, "Startup latency: timeToReady=150ms timeToFirstFrame=142ms")
        self.log(a.TRANSITION, "Screensaver next-button timings ms=[10, 15, 14, 22, 26, 23, 65, 12, 9, 4]")
        self.log(a.CYCLE, "5-cycle teardown: heapDelta=-4KB nativeDelta=2KB\nAVP five cycles: launches=[20, 22, 18, 21, 24] pssDelta=73KiB cpu=29ms")
        self.log(a.DROP, "Frame drop stats: dropped=0 rendered=1")

    def log(self, method, content):
        path=self.d / ("logcat-"+a.NS+method.replace("#","-")+".txt")
        path.write_text(content)

    def runtime(self):
        return a.runtime_report(self.d, self.ctx, None)

    def test_zip_accounts_for_every_byte_once(self):
        apk=self.d/"test.apk"
        with zipfile.ZipFile(apk, "w", zipfile.ZIP_DEFLATED) as z:
            for n in ("classes.dex","classes2.dex","AndroidManifest.xml","resources.arsc",
                      "assets/youtube_catalog/current.json","assets/other","lib/x86/example.so"):
                z.writestr(n, n.encode()*12)
        result=a.inventory(apk)
        self.assertEqual(2, result["groups"]["dex"]["count"])
        self.assertEqual(1, result["groups"]["catalog"]["count"])
        self.assertEqual(result["apk_bytes"], result["payload_compressed_bytes"]+result["packaging_overhead_bytes"])
        self.assertGreater(result["payload_uncompressed_bytes"],result["payload_compressed_bytes"])

    def test_duplicate_zip_entries_rejected(self):
        apk=self.d/"test.apk"
        with zipfile.ZipFile(apk,"w") as z:
            z.writestr("AndroidManifest.xml",b"test")
            z.writestr("classes.dex",b"a")
            with self.assertWarns(UserWarning):
                z.writestr("classes.dex",b"b")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            a.inventory(apk)

    def test_actual_method_rows_and_metrics(self):
        r=self.runtime()
        self.assertEqual(len(a.METHODS),r["executed_tests"])
        self.assertEqual({"median":14.5,"mad":6.5,"n":10},r["summaries"]["skip_to_render_ms"])
        self.assertEqual(142,r["summaries"]["player_first_frame_ms"]["median"])
        self.assertEqual(-4,r["samples"]["java_heap_delta_kib"][0])
        self.assertIn("cold_activity_ms",r["unavailable"])

    def test_mixed_failed_skipped_or_duplicate_partial_xml_cannot_report_success(self):
        for variant in ("missing","skipped","failed","error","duplicate","compiled_only","extra"):
            with self.subTest(variant=variant):
                s=ET.fromstring(ET.tostring(self.suite))
                if variant=="missing":
                    s.remove(s[0]); s.set("tests",str(len(s)))
                elif variant in ("skipped","failed","error"):
                    ET.SubElement(s[0],"failure" if variant=="failed" else variant)
                elif variant in ("duplicate","extra"):
                    child=ET.fromstring(ET.tostring(s[0]))
                    if variant=="extra": child.set("name","unrelated")
                    s.append(child);s.set("tests",str(len(s)))
                elif variant=="compiled_only":
                    s.clear();s.set("tests","0")
                ET.ElementTree(s).write(self.xml)
                with self.assertRaises(ValueError): self.runtime()

    def test_missing_ambiguous_and_nonpositive_callbacks_are_not_zero_performance(self):
        for message in ("", "Startup latency: timeToReady=0ms timeToFirstFrame=-1651ms",
                        "Startup latency: timeToReady=13ms timeToFirstFrame=2ms\n"*2):
            self.log(a.START,message)
            self.assertIn("player_first_frame_ms",self.runtime()["unavailable"])
        self.log(a.DROP,"Frame drop stats: dropped=0 rendered=0")
        self.assertIn("dropped_frames",self.runtime()["unavailable"])

    def test_need_comparable_apks_and_distinct_evidence(self):
        x={"kind":"apk","schema":1,"context":{"variant":"githubDebug","signing":"debug"},
           "commit":"a"*40,"apk_sha256":"1"*64,"entries_compressed":{"classes.dex":10},"apk_bytes":20}
        y=dict(x,commit="b"*40)
        with self.assertRaisesRegex(ValueError,"identical archived"): a.compare(x,y)
        y.update(apk_sha256="2"*64,apk_bytes=25,entries_compressed={"classes.dex":15})
        self.assertEqual(5,a.compare(x,y)["apk_bytes_delta"])
        for lane in (dict(variant="githubRelease",signing="unsigned"),dict(variant="githubRelease",signing="published-official")):
            with self.assertRaisesRegex(ValueError,"incomparable"): a.compare(x,dict(y,context=lane))

    def test_runtime_context_and_relabelled_digest(self):
        x=dict(self.runtime(),schema=1,commit="a"*40)
        y=dict(x,commit="b"*40)
        with self.assertRaisesRegex(ValueError,"identical archived"): a.compare(x,y)
        for field in ("api","abi","runner_revision","cpu_model","ram_mib","gpu","warmup","profile","fixture_protocol"):
            with self.subTest(field=field),self.assertRaisesRegex(ValueError,"incomparable"):
                a.compare(x,dict(y, context=dict(self.ctx, **{field:"different"}), xml_sha256="2"*64))

    def test_cli_pins_baseline_and_never_replaces_output(self):
        ctx,out=self.d/"ctx.json",self.d/"out.json"
        ctx.write_text(json.dumps(self.ctx))
        cmd=[sys.executable,"-B",str(Path(a.__file__)),"runtime",str(self.d),"--context",str(ctx),"--commit","a"*40,"--out",str(out)]
        env={k:v for k,v in os.environ.items() if not k.startswith("GITHUB_")}
        def run(*extra, override=None):
            return subprocess.run(cmd+list(extra),env=dict(env,**(override or {})),capture_output=True,text=True)
        self.assertNotEqual(0,run("--baseline",str(ctx),"--baseline-sha256","0"*64).returncode)
        self.assertNotEqual(0,run(override={"GITHUB_ACTIONS":"true","GITHUB_SHA":"f"*40}).returncode)
        self.assertFalse(out.exists())
        self.assertEqual(0,run().returncode)
        old=out.read_bytes()
        self.assertIn("owner-supplied",json.loads(old)["provenance"]["source"])
        self.assertNotEqual(0,run().returncode)
        self.assertEqual(old,out.read_bytes())


if __name__ == "__main__":
    unittest.main()
