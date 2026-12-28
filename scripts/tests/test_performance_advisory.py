"""Measured ZIPs, connected JUnit XML and per-method instrumentation logs; no device or network."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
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

    def test_verified_debug_apk_does_not_depend_on_release_certificate_renderer(self):
        apk=self.d/"fixture.apk"
        with zipfile.ZipFile(apk,"w") as z:
            z.writestr("classes.dex",b"fixture")
            z.writestr("AndroidManifest.xml",b"fixture")
        app=a.APP+".debug"
        (self.d/"output-metadata.json").write_text(json.dumps({
            "artifactType":{"type":"APK"},"elements":[{"filters":[],"outputFile":apk.name,
            "versionCode":1,"versionName":"1.0.0"}],"applicationId":app,"variantName":"githubDebug"}))
        def badging(debug=True):
            name=app if debug else a.APP
            return (f"package: name='{name}' versionCode='1' versionName='1.0.0'\n"
                    "sdkVersion:'24'\ntargetSdkVersion:'35'\n"+("application-debuggable\n" if debug else ""))
        # Actual hosted tool exited successfully, but its exact output was not retained.
        # This intentionally models that condition, not a guess at the real SDK format.
        verify=subprocess.CompletedProcess(["apksigner"],0,"Verified with a different certificate display format")
        with patch.object(a,"_find_sdk_tool",side_effect=lambda name:name), \
             patch.object(a.subprocess,"check_output",side_effect=[badging(),""]), \
             patch.object(a.subprocess,"run",return_value=verify):
            report=a.apk_report(apk)
        self.assertEqual("debug",report["context"]["signing"])
        self.assertEqual(apk.stat().st_size,report["apk_bytes"])
        with patch.object(a,"_find_sdk_tool",side_effect=lambda name:name), \
             patch.object(a.subprocess,"check_output",side_effect=[badging(),""]), \
             patch.object(a.subprocess,"run",return_value=subprocess.CompletedProcess(["apksigner"],1,"")):
            with self.assertRaises(ValueError): a.apk_report(apk)
        # No change to official release signer verification. Unknown format or wrong
        # cert remain rejected; only matching pinned SHA from verified output passes.
        for output,accepted in ((verify.stdout,False),("Signer #1 certificate DN: CN=test\nSigner #1 certificate SHA-256 digest: "+"b"*64,False),
                                ("Signer #1 certificate DN: CN=test\nSigner #1 certificate SHA-256 digest: "+"a"*64,True)):
            with self.subTest(release=accepted),patch.object(a,"_find_sdk_tool",side_effect=lambda name:name), \
                 patch.object(a.subprocess,"check_output",side_effect=[badging(False),""]), \
                 patch.object(a,"load_version_properties",return_value={"expectedSignerSha256":"a"*64}), \
                 patch.object(a.subprocess,"run",return_value=subprocess.CompletedProcess(["apksigner"],0,output)):
                if accepted:
                    self.assertEqual("published-official",a.apk_report(apk,published=True)["context"]["signing"])
                else:
                    with self.assertRaises(ValueError): a.apk_report(apk,published=True)

    def test_report_stages_preserve_independent_evidence_and_fail_closed(self):
        # Run the actual reporting function and runtime CLI without entering the
        # device collector. Stub only APK stage status/output (APK parser tested above).
        script=Path(a.__file__).with_name("run_tv_advisory.sh")
        command=r'''
source "$1"
python3() {
  if [[ "$2" == apk ]]; then
    if [[ "$TEST_SIZE_FAIL" == 1 ]]; then return 1; fi
    printf '{"kind":"fixture-size"}\n' > "${@: -1}"
    echo 'Fixture size report'
    return 0
  fi
  command python3 "$@"
}
report_advisory "$2" "$3" "$4"
'''
        env={k:v for k,v in os.environ.items() if not k.startswith("GITHUB_")}
        for size_fail,runtime_type,ok,size,run in (
            (True,"complete",False,False,True),
            (False,"invalid",False,True,False),
            (False,"partial",False,True,True),
            (False,"complete",True,True,True),
        ):
            with self.subTest(size_fail=size_fail,runtime_type=runtime_type):
                r=self.d/f"reports-{size_fail}-{runtime_type}"
                r.mkdir();(r/"reports").mkdir()
                (r/"context.json").write_text(json.dumps(dict(self.ctx,api="invalid") if runtime_type=="invalid" else self.ctx))
                if runtime_type!="partial":
                    (r/"cold.txt").write_text("31\n33\n32\n")
                result=subprocess.run(["bash","-c",command,"test",str(script),str(r),str(self.d),"fixture.apk"],
                                      env=dict(env,TEST_SIZE_FAIL=str(int(size_fail)),GITHUB_SHA="a"*40,
                                               GITHUB_STEP_SUMMARY=str(r/"summary.md")),capture_output=True,text=True)
                self.assertEqual(ok,result.returncode==0,result.stderr)
                self.assertEqual(size,(r/"reports/size.json").exists())
                self.assertEqual(size,(r/"reports/size.md").exists())
                self.assertEqual(run,(r/"reports/runtime.json").exists())
                self.assertEqual(run,(r/"reports/runtime.md").exists())
                files=set()
                for line in (r/"reports/SHA256SUMS").read_text().splitlines():
                    digest,name=line.split()
                    self.assertEqual(a.digest(r/"reports"/name),digest)
                    files.add(name)
                self.assertEqual(({ "size.json","size.md" } if size else set()) |
                                 ({ "runtime.json","runtime.md" } if run else set()),files)
                if run:
                    self.assertEqual(runtime_type,json.loads((r/"reports/runtime.json").read_text())["measurement_status"])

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

    def test_aggregate_and_suite_counts_agree(self):
        suite=ET.fromstring(ET.tostring(self.suite))
        root=ET.Element("testsuites",tests=str(len(a.METHODS)),failures="0",errors="0",skipped="0")
        # Both normal single-suite and aggregate formats can represent the same exact methods.
        root.append(suite)
        ET.ElementTree(root).write(self.xml)
        self.assertEqual(len(a.METHODS),self.runtime()["executed_tests"])
        # Some Gradle/xUnit consumers omit aggregate attributes entirely.
        ET.ElementTree(ET.Element("testsuites")).write(self.xml)
        with self.assertRaises(ValueError): self.runtime()
        bare=ET.Element("testsuites"); bare.append(suite)
        ET.ElementTree(bare).write(self.xml)
        self.assertEqual(len(a.METHODS),self.runtime()["executed_tests"])
        for attr,value in (("tests",str(len(a.METHODS)+1)),("failures","1"),("errors","1"),("skipped","1")):
            with self.subTest(attr=attr):
                bad=ET.fromstring(ET.tostring(root)); bad.set(attr,value)
                ET.ElementTree(bad).write(self.xml)
                with self.assertRaises(ValueError): self.runtime()
        root.tag="unknown"
        ET.ElementTree(root).write(self.xml)
        with self.assertRaises(ValueError): self.runtime()
        root.tag="testsuites"
        ET.SubElement(root, "testcase", name="extra", classname=a.NS+"hidden")
        ET.ElementTree(root).write(self.xml)
        with self.assertRaises(ValueError): self.runtime()

    def test_pause_control_is_required_in_v2_but_v1_archives_still_parse(self):
        self.assertEqual(len(a.METHODS), self.runtime()["executed_tests"])
        self.ctx.update(fixture_protocol="advisory-v2", suite="tv-advisory-v2")
        with self.assertRaisesRegex(ValueError, "required test"):
            self.runtime()
        classname, name = a.NEGATIVE_PAUSE.split("#")
        case = ET.SubElement(self.suite, "testcase", classname=a.NS+classname, name=name)
        self.suite.set("tests", str(len(self.suite)))
        ET.ElementTree(self.suite).write(self.xml)
        self.assertEqual(len(a.METHODS)+1, self.runtime()["executed_tests"])
        ET.SubElement(case, "skipped")
        self.suite.set("skipped", "1")
        ET.ElementTree(self.suite).write(self.xml)
        with self.assertRaisesRegex(ValueError, "required test"):
            self.runtime()

    def test_cold_host_capture_cannot_be_shorter_than_activity_duration(self):
        cold=self.d/"cold.txt"
        now=time.time_ns()
        # The command's host wall span necessarily includes the Activity TotalTime.
        rows=[(now-6*10**8,now-6*10**8+1,31),
              (now-4*10**8,now-4*10**8+1,33),
              (now-2*10**8,now-2*10**8+1,32)]
        cold.write_text("".join(f"{start} {finish} {elapsed}\n" for start,finish,elapsed in rows))
        with self.assertRaisesRegex(ValueError,"exceeds capture span"):
            a.runtime_report(self.d,self.ctx,cold,(now-10**9,now+10**9))
        cold.write_text("".join(f"{start} {start+10**8} {elapsed}\n" for start,_,elapsed in rows))
        result=a.runtime_report(self.d,self.ctx,cold,(now-10**9,now+10**9))
        self.assertEqual([31,33,32],result["samples"]["cold_activity_ms"])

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


    def full_report(self, commit):
        cold=self.d/"cold.txt"
        if not cold.exists():
            cold.write_text("31\n33\n32\n")
        return dict(a.runtime_report(self.d,self.ctx,cold),schema=1,commit=commit*40,
                    provenance={"source":"owner-supplied revision (not independently verified)"})

    def test_replayed_measurements_with_changed_xml_and_source_label(self):
        x=self.full_report("a")
        self.suite.set("timestamp","2026-12-28T12:00:00")
        ET.ElementTree(self.suite).write(self.xml)
        y=self.full_report("b")
        self.assertNotEqual(x["xml_sha256"],y["xml_sha256"])
        self.assertEqual(x["method_log_sha256"],y["method_log_sha256"])
        self.assertEqual(11,len(y["samples"]))
        with self.assertRaisesRegex(ValueError,"reused|identical archived"):
            a.compare(x,y)

    def test_zero_skip_and_warm_launch_durations_are_not_measurements(self):
        self.log(a.TRANSITION,"Screensaver next-button timings ms=["+", ".join(["0"]*10)+"]")
        self.log(a.CYCLE,"5-cycle teardown: heapDelta=-4KB nativeDelta=0KB\nAVP five cycles: launches=[0, 0, 0, 0, 0] pssDelta=-73KiB cpu=29ms")
        r=self.full_report("a")
        self.assertNotEqual("complete",r["measurement_status"])
        self.assertTrue({"skip_to_render_ms","process_warm_screen_to_render_ms"} <= set(r["unavailable"]))
        self.assertEqual([0],r["samples"]["dropped_frames"])
        self.assertEqual([0],r["samples"]["native_heap_delta_kib"])
        self.assertEqual([-4],r["samples"]["java_heap_delta_kib"])

    def independent_pair(self):
        cold=self.d/"cold.txt"
        cold.write_text("100000000 150000000 31\n200000000 250000000 33\n300000000 350000000 32\n")
        old=self.full_report("a")
        for log in self.d.glob("logcat-*.txt"):
            log.write_text("second-emulator-log timestamp: 14:01:31\n"+log.read_text())
        self.suite.set("timestamp","later")
        ET.ElementTree(self.suite).write(self.xml)
        cold.write_text("500000000 550000000 31\n600000000 650000000 33\n700000000 750000000 32\n")
        return old,self.full_report("b")

    def test_distinct_sources_can_have_identical_numbers_and_missing_or_reused_cold_cannot(self):
        x,y=self.independent_pair()
        self.assertEqual(x["samples"],y["samples"])
        self.assertNotEqual(x["cold_sha256"],y["cold_sha256"])
        deltas=a.compare(x,y)
        self.assertEqual(11,len(deltas))
        self.assertTrue(all(row["median_delta"]==0 and "owner-supplied" in row["classification"]
                            for row in deltas.values()))
        for h in (None,"invalid",x["cold_sha256"]):
            with self.subTest(h=h),self.assertRaises(ValueError):
                a.compare(x,dict(y,cold_sha256=h))

    def test_different_run_and_checkout_required_and_never_mix_owner_with_hosted(self):
        x,y=self.independent_pair()
        ref="refs/heads/staging"
        def hosted(report,n):
            return dict(source=a.HOSTED,repository=a.REPO,repository_id="1177138810",job="measure",
                        ref=ref,workflow_ref=f"{a.REPO}/{a.WORKFLOW_PATH}@{ref}",
                        workflow_sha=report["commit"],run_id=n,run_attempt="1")
        old=dict(x,provenance=hosted(x,"1"))
        with self.assertRaisesRegex(ValueError,"mix hosted"): a.compare(old,y)
        y["provenance"]=hosted(y,"2")
        self.assertEqual(11,len(a.compare(old,y)))
        for bad_hash in ("invalid","0"*63,"G"*64,None):
            with self.subTest(xml_hash=bad_hash),self.assertRaises(ValueError):
                a.compare(old,dict(y,xml_sha256=bad_hash))
        for change in ({"run_id":"1","run_attempt":"2"},{"run_id":"0"},{"run_attempt":""},
                       {"workflow_sha":"c"*40},{"workflow_ref":"foreign@"+ref},{"ref":"refs/heads/elsewhere"},
                       {"repository":"fork/project"},{"repository_id":"0"},{"job":"other"}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                a.compare(old,dict(y,provenance={**y["provenance"],**change}))

    def test_invalid_archived_samples_and_missing_method_hash_are_not_evidence(self):
        x,y=self.independent_pair()
        for key,values in (("skip_to_render_ms",[0]*10),("process_warm_screen_to_render_ms",[12]*4),
                           ("rendered_frames",[False]),("cold_activity_ms",[-1]*3)):
            bad=copy.deepcopy(x)
            bad["samples"][key]=values
            with self.subTest(key=key),self.assertRaises(ValueError): a.compare(bad,y)
        del x["method_log_sha256"][a.TRANSITION]
        with self.assertRaisesRegex(ValueError,"source hash"): a.compare(x,y)

    def test_stale_missing_duplicate_log_and_unsupported_api_or_abi(self):
        log=next(self.d.glob("*startupLatencyMeasurement.txt"))
        now=time.time_ns()
        os.utime(log,ns=(1,1))
        with self.assertRaisesRegex(ValueError,"outside"): a.runtime_report(self.d,self.ctx,None,(1_000_000,now))
        d=self.d/"second"
        d.mkdir()
        extra=d/log.name
        extra.write_bytes(log.read_bytes())
        self.assertNotIn("player_first_frame_ms",self.runtime()["samples"])
        extra.unlink();log.unlink()
        self.assertNotIn("player_ready_ms",self.runtime()["samples"])
        for api,abi in (("24","x86"),("34","arm64-v8a"),("28","x86_64")):
            with self.subTest(api=api,abi=abi),self.assertRaisesRegex(ValueError,"unsupported"):
                a.runtime_report(self.d,dict(self.ctx,api=api,abi=abi),None)

    def test_cli_baseline_replay_is_refused_without_replacing_artifact(self):
        ctx,out,baseline=self.d/"ctx.json",self.d/"report.json",self.d/"baseline.json"
        ctx.write_text(json.dumps(self.ctx))
        cmd=[sys.executable,"-B",a.__file__,"runtime",str(self.d),"--context",str(ctx)]
        env={k:v for k,v in os.environ.items() if not k.startswith("GITHUB_")}
        subprocess.run(cmd+["--commit","a"*40,"--out",str(baseline)],env=env,capture_output=True,check=True)
        self.suite.set("timestamp","2030-01-01T00:00:00");ET.ElementTree(self.suite).write(self.xml)
        r=subprocess.run(cmd+["--commit","b"*40,"--out",str(out),"--baseline",str(baseline),
                              "--baseline-sha256",a.digest(baseline)],env=env,capture_output=True,text=True)
        self.assertNotEqual(0,r.returncode)
        self.assertIn("reused measurement",r.stderr)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
