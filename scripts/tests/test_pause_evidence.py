"""Offline rehearsal: real files, failed JUnit, allowlisted pause traces and cold timings."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import retain_pause_evidence as e


class PauseEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.results = self.root/"device"
        self.results.mkdir()
        xml = ET.Element("testsuite", tests="2", failures="1")
        self.logs = []
        self.msg = "PAUSE_PROBE ack player=13 Sample(ms=100, position=220, paused=true, pwr=false, playing=false, state=3, frames=12, discontinuities=0)"
        for method in (e.PAUSE, e.a.NEGATIVE_PAUSE):
            cls, name = method.split("#")
            case = ET.SubElement(xml, "testcase", classname=e.a.NS+cls, name=name)
            if method == e.PAUSE:
                ET.SubElement(case, "failure").text = "private: do not publish"
            log = self.results/("logcat-"+e.a.NS+method.replace("#","-")+".txt")
            self.logs.append(log)
            log.write_text("01-01 00:00:01 I AVP-Pause: "+self.msg+"\n"+"I AVP-Pause: PAUSE_PROBE other=private\n")
        ET.ElementTree(xml).write(self.results/"TEST-device.xml")

    def test_retains_real_failed_method_numeric_trace_and_cold_not_arbitrary_text(self):
        (self.root/"cold.txt").write_text("10000 20000 3\n")
        e.retain(self.results, self.root)
        out = self.root/"reports"
        self.assertNotIn("private", (out/"executed-junit.xml").read_text())
        self.assertEqual(1, len(ET.parse(out/"executed-junit.xml").findall(".//failure")))
        trace = json.loads((out/"pause-evidence.json").read_text())
        self.assertEqual([self.msg], trace["method_traces"][e.PAUSE]["rows"])
        self.assertNotIn("private", json.dumps(trace))
        self.assertEqual((self.root/"cold.txt").read_bytes(), (out/"cold.txt").read_bytes())

    def test_absent_or_duplicate_method_log_is_not_diagnostic_proof(self):
        self.logs[0].unlink()
        more = self.results/"more"
        more.mkdir()
        (more/self.logs[1].name).write_bytes(self.logs[1].read_bytes())
        with self.assertRaisesRegex(ValueError, "required pause traces"):
            e.retain(self.results, self.root)
        evidence = json.loads((self.root/"reports/pause-evidence.json").read_text())
        self.assertEqual({"missing_or_ambiguous"}, {s["status"] for s in evidence["method_traces"].values()})

    def test_rejects_non_numeric_cold_evidence(self):
        (self.root/"cold.txt").write_text("unexpected private text")
        with self.assertRaisesRegex(ValueError, "invalid cold"):
            e.retain(self.results, self.root)
        self.assertFalse((self.root/"reports/cold.txt").exists())
