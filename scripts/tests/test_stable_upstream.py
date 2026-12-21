"""Exercise the actual public release planner using deterministic public-API-shaped fixtures."""
import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import stable_upstream as s
from scripts.upstream_monitor import API, UPSTREAM, UPSTREAM_ID, WEB, Incomplete, Upstream

API_REPO = f"{API}/repos/{UPSTREAM}"
DEV = "9" * 40


def release(n, tag, **overrides):
    row = dict(id=n, tag_name=tag, name=f"v{tag}", draft=False, prerelease=False,
               url=f"{API_REPO}/releases/{n}", html_url=f"{WEB}/releases/tag/{tag}",
               published_at="2026-11-01T00:00:00Z")
    return dict(row, **overrides)


def pins(tags):
    return {tag: (f"{i:040x}", f"{i+500:040x}") for i, tag in enumerate(sorted(tags), 1)}


def observe(rows, old=None, *, tagmap=None):
    references = tagmap or pins([r["tag_name"] for r in rows])
    with patch.object(s, "fetch_tags", side_effect=lambda tags: {t:references[t] for t in tags}):
        return s.observe(FixtureAPI(rows), old)


class FixtureAPI:
    def __init__(self, rows):
        self.rows = rows

    def head(self):
        return DEV

    def get(self, path):
        page = int(path.split("page=")[-1])
        start = (page - 1) * s.PAGE_SIZE
        return self.rows[start:start+s.PAGE_SIZE], len(self.rows) > start+s.PAGE_SIZE


class StableTests(unittest.TestCase):
    def test_stable_only_numerical_order_cold_start_and_legacy_flags(self):
        rows = [release(1,"1.7"), release(2,"1.10.0"), release(3,"1.6-rc1"), release(4,"1.1-beta2"),
                release(5,"1.99",name="v1.99 Alpha 1"), release(6,"2.0-DEV"),
                release(7,"1.20",draft=True), release(8,"1.21",prerelease=True)]
        report = observe(rows)
        self.assertEqual(report["latest_observed_stable"]["id"], 2)
        self.assertEqual([r["id"] for r in report["observed"]], [1,2])
        self.assertEqual(report["development_sha"],DEV)
        self.assertEqual(report["new_release_ids"],[])
        self.assertIsNone(report["last_integrated_id"])
        self.assertIsNone(report["since_integration"])
        self.assertIsNone(report["last_reviewed_id"])

    def test_test_build_canary_and_testing_labels_are_not_stable(self):
        for title in ("Test build 1.9.1", "1.9.1 Android TV Canary", "Release 1.9.1 (for testing only)",
                      "1.9.1 experimental", "v1.9.1 development snapshot"):
            with self.subTest(title=title):
                self.assertEqual(observe([release(1,"1.8.0"),release(2,"1.9.1",name=title)])[
                    "latest_observed_stable"]["id"],1)
        self.assertEqual(observe([release(2,"1.9.1",name="Better tests and playback fixes")])[
            "latest_observed_stable"]["id"],2)

    def test_conflicting_version_in_descriptive_title_and_future_publication_are_unverified(self):
        for overrides in (
            {"name": "AerialViews 1.9.2 stable"},
            {"published_at": "2100-01-01T00:00:00Z"},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(Incomplete):
                observe([release(1, "1.9.1", **overrides)])

    def test_intervening_stables_are_all_proposed_even_if_lower_version_published_late(self):
        rows = [release(11,"1.9"), release(12,"2.0"), release(13,"2.1"), release(14,"1.8.4")]
        tags=pins(r["tag_name"] for r in rows)
        prev=observe(rows[:1], tagmap=tags)
        prev.update(last_reviewed_id=11, last_integrated_id=11)
        original=copy.deepcopy(prev)
        later=observe(rows,prev,tagmap=tags)
        self.assertEqual(prev, original)
        self.assertCountEqual(later["new_release_ids"], [12,13,14])
        self.assertEqual(later["since_integration"],[12,13])
        self.assertEqual(later["last_integrated_id"], 11)
        self.assertEqual(later["last_reviewed_id"],11)
        self.assertEqual(observe(rows,later,tagmap=tags)["new_release_ids"], [])

    def test_integrated_cursor_cannot_exist_without_review(self):
        rows = [release(11, "1.9")]
        previous = observe(rows)
        with self.assertRaises(Incomplete):
            observe(rows, dict(previous, last_integrated_id=11))
        self.assertIsNone(observe(rows, dict(previous, last_reviewed_id=11))["last_integrated_id"])

    def test_changed_deleted_replaced_tag_and_release_alias_are_not_advancement(self):
        rows = [release(11,"1.9"),release(12,"2.0")]
        prev=observe(rows)
        for altered, change in ((rows[1:],None),([release(911,"1.9"),rows[1]],None),
                              (rows+[release(13,"v2.0.0")],None),(rows,("e"*40,"f"*40)),
                              (rows,("e"*40,prev["observed"][0]["commit"]))):
            tags=pins(r["tag_name"] for r in altered)
            if change: tags["1.9"]=change
            with self.subTest(altered=altered,change=change),self.assertRaises(ValueError):
                observe(altered,prev,tagmap=tags)

    def test_malformed_foreign_release_unknown_stable_tag_and_invalid_cursor_are_incomplete(self):
        for change in ({"id":True},{"draft":None},{"prerelease":"false"},{"url":"https://example.test"},
                       {"html_url":"https://example.test"},{"published_at":None},{"name":"v1.999.0"},{"tag_name":"banana","name":"A release"}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                observe([dict(release(1,"1.0"),**change)])
        old=observe([release(1,"1.0"),release(2,"1.1")])
        old["observed"].pop(0)  # Quietly deleting previous rows must not authorize reinitialization.
        with self.assertRaises(ValueError): observe([release(2,"1.1")],old)
        base=observe([release(1,"1.0")])
        for field, value in (("last_integrated_id",999),("last_reviewed_id",True),("upstream_id",123)):
            with self.subTest(field=field),self.assertRaises(ValueError):
                observe([release(1,"1.0")],dict(base,**{field:value}))

    def test_releases_across_page_boundary_and_racing_snapshots(self):
        rows=[release(i+1,f"2.{i}.1") for i in range(101)]
        self.assertEqual(len(observe(rows)["observed"]),101)
        with patch.object(s,"fetch_tags",return_value=pins(["1.9"])):
            class Racing(FixtureAPI):
                def get(self,path):
                    self.rows=[release(1 if self.rows else 2,"1.9")]
                    result=super().get(path)
                    self.rows=[] if result[0][0]["id"]==1 else self.rows
                    return result
            with self.assertRaises(ValueError): s.observe(Racing([release(1,"1.9")]))

    def test_premature_pagination_and_wrong_repository_fail_closed(self):
        class BadPages(FixtureAPI):
            def get(self,path): return self.rows, True
        with self.assertRaises(ValueError): s.observe(BadPages([release(1,"1.0")]))
        class Response(io.BytesIO):
            status = 200
            headers = {}
        def opener(request,timeout):
            return Response(json.dumps(dict(id=123, full_name=UPSTREAM, default_branch="master",
                                            private=False,visibility="public")).encode())
        with self.assertRaises(Incomplete): s.observe(Upstream(opener=opener))

    def test_lightweight_annotated_and_noncommit_targets_with_real_git_objects(self):
        with tempfile.TemporaryDirectory() as tmp:
            def git(*args):
                return subprocess.check_output(["git","-C",tmp,"-c","user.name=Fixture",
                         "-c","user.email=fixture@example.invalid",*args],stderr=subprocess.DEVNULL).decode().strip()
            git("init","--quiet"); git("commit","--allow-empty","-m","one")
            git("tag","1.0"); git("tag","-a","1.1","-m","release")
            commit=git("rev-parse","HEAD")
            result=s.local_tags(tmp,["1.0","1.1"])
            self.assertEqual(result["1.0"],(commit,commit))
            self.assertEqual(result["1.1"],(git("rev-parse","refs/tags/1.1"),commit))
            git("update-ref","refs/tags/1.2",git("rev-parse","HEAD^{tree}"))
            with self.assertRaises(ValueError): s.local_tags(tmp,["1.2"])
