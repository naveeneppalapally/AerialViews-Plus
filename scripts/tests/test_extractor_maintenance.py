import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from scripts import extractor_maintenance as m


class ExtractorMaintenanceTest(unittest.TestCase):
    now = datetime(2026, 12, 27, tzinfo=timezone.utc)
    tags = ("v0.27.1", "v0.27.2")

    def metadata(self, tag):
        return {"component": {"group": m.GROUP, "module": m.MODULE, "version": tag}, "variants": [
            {"name": "runtimeElements", "attributes": {"org.gradle.jvm.version": 17, "org.gradle.usage": "java-runtime"},
             "files": [{"name": f"{m.MODULE}-{tag}.jar", "url": f"{m.MODULE}-{tag}.jar", "size": 813,
                        "sha256": ("a" if tag == self.tags[0] else "b")*64}], "dependencies": []}]}

    def fetch(self, url):
        if url == m.API:
            return {"id": m.REPO_ID, "full_name": m.REPO, "private": False}
        if url.endswith(".module"):
            return self.metadata(url.split("/")[-2])
        if "/releases?per_page=50&page=" in url:
            return [self.fetch(m.API+"/releases/tags/"+t) for t in self.tags] if url.endswith("=1") else []
        if "/git/ref/" in url:
            tag = url.rsplit("/", 1)[1]
            sha = ("1" if tag == self.tags[0] else "2")*40
            kind = "tag" if tag == self.tags[0] else "commit"
            return {"ref": f"refs/tags/{tag}", "object": {"sha": sha, "type": kind, "url": f"{m.API}/git/{kind}s/{sha}"}}
        if "/git/tags/" in url:
            sha = "3"*40
            return {"tag": self.tags[0], "sha": "1"*40, "object": {"sha": sha, "type": "commit",
                                                                    "url": f"{m.API}/git/commits/{sha}"}}
        tag = self.tags[1] if url.endswith("/latest") else url.rsplit("/", 1)[1]
        rid = self.tags.index(tag) + 100
        return dict(tag_name=tag, published_at="2026-12-15T00:00:00Z", draft=False, prerelease=False,
                    id=rid, url=f"{m.API}/releases/{rid}", html_url=f"https://github.com/{m.REPO}/releases/tag/{tag}")

    def inv(self):
        with patch.object(m, "pinned", return_value=self.tags[0]):
            return m.inventory(self.fetch,self.now)

    def test_annotated_lightweight_and_runtime_artifact(self):
        r = self.inv()
        self.assertEqual("3"*40, r["baseline"]["commit"])
        self.assertEqual("2"*40, r["candidate"]["tag_object"])
        self.assertEqual("b"*64, r["candidate"]["jar"]["sha256"])

    def test_flags_tag_and_origin(self):
        valid = self.fetch(m.API+"/releases/latest")
        for key,value in (("tag_name","v0.27.2-rc1"),("draft",True),("prerelease",True),
                          ("url","wrong"),("published_at","2026-12-28T00:00:00Z"),("id",True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                m.release(dict(valid, **{key:value}), self.fetch,self.now)

    def test_stable_newer_than_designated_latest(self):
        def wrong_latest(url):
            if url.endswith("/latest"):
                return self.fetch(m.API+"/releases/tags/"+self.tags[0])
            return self.fetch(url)
        self.assertEqual(self.tags[1], m.inventory(wrong_latest,self.now)["candidate"]["tag"])

    def test_partial_page_or_duplicate_is_not_no_update(self):
        for partial in (True,False):
            def wrong(url):
                if url.endswith("page=2") and partial:
                    return self.fetch(m.API+"/releases?per_page=50&page=1")
                result = self.fetch(url)
                return result*2 if url.endswith("page=1") and not partial else result
            with self.assertRaises(ValueError):
                m.inventory(wrong,self.now)

    def test_wrong_tag_ref_or_target(self):
        row = self.fetch(m.API+"/releases/latest")
        for changes in ({"ref":"refs/heads/v0.27.2"}, {"object":{"sha":"1"*40,"type":"tree","url":"wrong"}}):
            def wrong(url):
                value = self.fetch(url)
                return dict(value, **changes) if "/git/ref/" in url else value
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                m.release(row, wrong, self.now)

    def test_missing_or_ambiguous_artifact(self):
        tag = self.tags[1]
        meta = self.metadata(tag)
        for variants in ([], meta["variants"]*2, [dict(meta["variants"][0], files=[])]):
            with self.assertRaises(ValueError):
                m.artifact(dict(meta,variants=variants),tag)

    def test_stale_future_or_changed_pin(self):
        inv = self.inv()
        for when in (self.now-timedelta(seconds=1),self.now+timedelta(days=1,seconds=1)):
            with self.assertRaises(ValueError):
                m.verify_inventory(inv,when)
        with patch.object(m,"pinned", return_value="v0.27.3"), self.assertRaises(ValueError):
            m.verify_inventory(inv,self.now)

    def test_same_jar_cannot_be_candidate(self):
        r = self.inv()
        r["candidate"]["jar"]["sha256"] = r["baseline"]["jar"]["sha256"]
        with self.assertRaises(ValueError):
            m.verify_inventory(r,self.now)

    def test_newpipe_absent_wrong_or_ambiguous(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            r = self.inv()["candidate"]
            for name in (None, r["jar"]["name"], "NewPipeExtractor-wrong.jar"):
                if name:
                    (p/name).write_bytes(b"x")
                with self.assertRaises(ValueError):
                    m.check_libs(p,r)

    def test_exact_executed_cases_and_loaded_binary(self):
        rows = {"loaded":"a"*64, **m.EXPECTED}
        def fmt(rs):
            return "\n".join(k+"\t"+v for k,v in rs)
        self.assertEqual(m.EXPECTED,m.parse_results(fmt(rows.items()),"a"*64))
        for lines in (list(rows.items())[:-1], list(rows.items())+[("hdr", "missing")],
                      [("loaded","b"*64), *m.EXPECTED.items()], [("extra","garbage"),*rows.items()]):
            with self.assertRaises(ValueError):
                m.parse_results(fmt(lines),"a"*64)

    def test_no_update_requires_same_identity(self):
        r = self.inv()
        r["candidate"] = copy.deepcopy(r["baseline"])
        self.assertEqual("NO UPDATE REQUIRED",m.compare(r,None,None,None,now=self.now)["classification"])
        r["candidate"]["commit"] = "4"*40
        with self.assertRaises(ValueError):
            m.compare(r,None,None,None,now=self.now)

    def test_truncated_input_emits_hold_and_no_reused_output(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            src = p/"inventory.json"
            src.write_text('{"schema":')
            out = p/"out"
            args = ["compare","--inventory",str(src),"--baseline-libs",d,"--candidate-libs",d,"--jdk",d,"--out",str(out)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(2,m.main(args))
            self.assertEqual("HOLD FOR MISSING EVIDENCE",json.loads((out/"review.json").read_text())["classification"])
            with self.assertRaises(FileExistsError):
                m.main(args)
