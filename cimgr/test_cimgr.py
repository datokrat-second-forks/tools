#!/usr/bin/env python3
"""Tests for cimgr. Stdlib unittest only — no third-party packages.

    python3 test_cimgr.py        # or: python3 -m unittest -v

All GitHub access goes through a stub client, so the tests run offline. The
stub models a small slice of lean4 history: a linear master with nightly tags
on most days and downstream-lean4 green-nightly branches on a subset of them.
"""

import datetime
import importlib.machinery
import importlib.util
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "cimgr"


def _load():
    loader = importlib.machinery.SourceFileLoader("cimgr_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cm = _load()

D = datetime.date

# The fake history below lives in June 2026; pin "now" so the forward scan
# for newer nightlies behaves the same whenever the tests run.
cm.today = lambda: D(2026, 6, 12)


class FakeGitHub:
    """Stub for cimgr.GitHub backed by a linear fake master history.

    `master` is an ordered list of (sha, date) from oldest to newest; ancestry
    is list order. `nightlies` / `green_branches` map ISO dates to shas.
    """

    def __init__(
        self,
        master,
        nightlies,
        branch_commits=None,
        green_branches=None,
        adaptation_branches=None,
        pulls=None,
    ):
        self.master = master
        self.order = {sha: i for i, (sha, _) in enumerate(master)}
        self.dates = dict(master)
        self.nightlies = nightlies
        # branch commits: sha -> (merge_base_sha, ahead_by)
        self.branch_commits = branch_commits or {}
        # downstream-lean4: ISO date -> sha of green-nightly-<date>, and
        # adaptation branch name -> sha
        self.green_branches = green_branches or {}
        self.adaptation_branches = adaptation_branches or {}
        # lean4 sha -> list of (pr_number, state) of PRs containing it
        self.pulls = pulls or {}
        self.calls = []

    def get(self, path):
        self.calls.append(path)
        parts = path.split("/")
        if path.startswith("search/issues?q="):
            return self._search(path[len("search/issues?q="):].split("+"))
        if path.startswith(f"repos/{cm.LEAN_REPO}/commits/"):
            return self._commit(parts[-1])
        if path.startswith(f"repos/{cm.LEAN_REPO}/compare/"):
            base, head = parts[-1].split("...")
            return self._compare(base, head)
        if "/git/ref/tags/" in path:
            repo = "/".join(parts[1:3])
            return self._tag(repo, parts[-1])
        if "/git/ref/heads/" in path:
            repo = "/".join(parts[1:3])
            return self._branch(repo, parts[-1])
        raise AssertionError(f"unexpected API path: {path}")

    def _search(self, terms):
        assert terms[1:] == [f"repo:{cm.LEAN_REPO}", "is:pr", "is:open"], terms
        sha = self._resolve(terms[0])
        items = [
            {"number": n, "state": state}
            for n, state in self.pulls.get(sha, [])
            if state == "open"
        ]
        return 200, {"total_count": len(items), "items": items}

    def _branch(self, repo, branch):
        assert repo == cm.DOWNSTREAM_REPO, repo
        if branch.startswith("green-nightly-"):
            sha = self.green_branches.get(branch[len("green-nightly-"):])
        else:
            sha = self.adaptation_branches.get(branch)
        if sha is None:
            return 404, None
        return 200, {"object": {"sha": sha, "type": "commit"}}

    def _resolve(self, ref):
        if ref == "master":
            return self.master[-1][0]
        for sha in list(self.order) + list(self.branch_commits):
            if sha.startswith(ref):
                return sha
        return None

    def _commit(self, ref):
        sha = self._resolve(ref)
        if sha is None:
            return 404, None
        date = self.dates.get(sha) or self.dates[self.branch_commits[sha][0]]
        return 200, {
            "sha": sha,
            "commit": {
                "message": f"subject of {sha}\n\nbody",
                "committer": {"date": f"{date.isoformat()}T08:00:00Z"},
            },
        }

    def _mb(self, a, b):
        """Merge base of two shas in the fake history."""
        if a in self.branch_commits:
            a = self.branch_commits[a][0]
        if b in self.branch_commits:
            b = self.branch_commits[b][0]
        return a if self.order[a] <= self.order[b] else b

    def _compare(self, base, head):
        base, head = self._resolve(base), self._resolve(head)
        if base is None or head is None:
            return 404, None
        mb = self._mb(base, head)
        ahead = self.branch_commits.get(head, (None, 0))[1] or (
            self.order.get(head, 0) - self.order[mb]
            if head not in self.branch_commits
            else 0
        )
        behind = self.order.get(base, len(self.master) - 1) - self.order[mb]
        if head in self.branch_commits:
            ahead = self.branch_commits[head][1]
        return 200, {
            "merge_base_commit": {
                "sha": mb,
                "commit": {
                    "committer": {"date": f"{self.dates[mb].isoformat()}T08:00:00Z"}
                },
            },
            "ahead_by": ahead,
            "behind_by": behind,
        }

    def _tag(self, repo, tag):
        assert repo == cm.NIGHTLY_REPO, repo
        assert tag.startswith("nightly-"), tag
        sha = self.nightlies.get(tag[len("nightly-"):])
        if sha is None:
            return 404, None
        return 200, {"object": {"sha": sha, "type": "commit"}}


def make_world():
    """A week of fake history.

    master:    c1 .. c6 on June 4..9 (no commit on the 7th)
    nightlies: June 5, 6, 8, 9 (the 7th has no tag at all).
    downstream: green-nightly branches for June 6 and 8 (June 9 still red).
    branch:    'feat1' commit, 2 ahead of merge base c4 (June 6); it is the
               head of open PR 4242, which has adaptation branch
               adaptation-4242 in downstream-lean4.
    """
    master = [
        ("c1" * 20, D(2026, 6, 4)),
        ("c2" * 20, D(2026, 6, 5)),
        ("c3" * 20, D(2026, 6, 5)),
        ("c4" * 20, D(2026, 6, 6)),
        ("c5" * 20, D(2026, 6, 8)),
        ("c6" * 20, D(2026, 6, 9)),
    ]
    nightlies = {
        "2026-06-05": "c2" * 20,
        "2026-06-06": "c3" * 20,
        "2026-06-08": "c4" * 20,
        "2026-06-09": "c5" * 20,
    }
    branch_commits = {"f1" * 20: ("c4" * 20, 2)}
    green_branches = {
        "2026-06-06": "g6" * 20,
        "2026-06-08": "g8" * 20,
    }
    adaptation_branches = {"adaptation-4242": "a4" * 20}
    pulls = {"f1" * 20: [(4242, "open")]}
    return FakeGitHub(
        master, nightlies, branch_commits, green_branches,
        adaptation_branches, pulls,
    )


# --------------------------------------------------------------------------- #
# pure helpers
# --------------------------------------------------------------------------- #
class TestHelpers(unittest.TestCase):
    def test_parse_date(self):
        self.assertEqual(
            cm.parse_date("2026-06-10T12:34:56Z"), D(2026, 6, 10)
        )

    def test_ref_names(self):
        self.assertEqual(cm.nightly_tag(D(2026, 6, 5)), "nightly-2026-06-05")
        self.assertEqual(
            cm.green_branch(D(2026, 6, 5)), "green-nightly-2026-06-05"
        )
        self.assertEqual(cm.adaptation_branch(4242), "adaptation-4242")

    def test_is_ancestor(self):
        gh = make_world()
        self.assertTrue(cm.is_ancestor(gh, "c2" * 20, "c4" * 20))
        self.assertTrue(cm.is_ancestor(gh, "c4" * 20, "c4" * 20))
        self.assertFalse(cm.is_ancestor(gh, "c5" * 20, "c4" * 20))

    def test_commit_info_not_found(self):
        gh = make_world()
        with self.assertRaises(cm.CimgrError):
            cm.commit_info(gh, "deadbeef")


# --------------------------------------------------------------------------- #
# nightly resolution
# --------------------------------------------------------------------------- #
class TestFindNightly(unittest.TestCase):
    def test_basic(self):
        gh = make_world()
        # merge base c4 (June 6): June 8's nightly tags c4 itself, and it is
        # the newest nightly that's still an ancestor -> the skipped day and
        # the forward walk over re-tagged history are both exercised.
        date, tag, sha = cm.find_nightly(gh, "c4" * 20, D(2026, 6, 6))
        self.assertEqual(tag, "nightly-2026-06-08")
        self.assertEqual(sha, "c4" * 20)

    def test_tip_of_master(self):
        gh = make_world()
        date, tag, sha = cm.find_nightly(gh, "c6" * 20, D(2026, 6, 9))
        self.assertEqual(tag, "nightly-2026-06-09")
        self.assertEqual(sha, "c5" * 20)

    def test_no_nightly_found(self):
        gh = make_world()
        gh.nightlies = {}
        with self.assertRaises(cm.CimgrError):
            cm.find_nightly(gh, "c4" * 20, D(2026, 6, 6))


class TestFindNightlyWithDownstream(unittest.TestCase):
    def test_falls_back_past_red_nightly(self):
        gh = make_world()
        # June 9's toolchain never went green downstream: fall back to the
        # June 8 nightly and its frozen green-nightly branch.
        tag, sha, branch, g_sha = cm.find_nightly_with_downstream(
            gh, "c5" * 20, D(2026, 6, 9)
        )
        self.assertEqual(tag, "nightly-2026-06-08")
        self.assertEqual(sha, "c4" * 20)
        self.assertEqual(branch, "green-nightly-2026-06-08")
        self.assertEqual(g_sha, "g8" * 20)

    def test_same_day_hit(self):
        gh = make_world()
        tag, sha, branch, g_sha = cm.find_nightly_with_downstream(
            gh, "c4" * 20, D(2026, 6, 8)
        )
        self.assertEqual(tag, "nightly-2026-06-08")
        self.assertEqual(g_sha, "g8" * 20)

    def test_none_within_lookback(self):
        gh = make_world()
        gh.green_branches = {}
        with self.assertRaises(cm.CimgrError):
            cm.find_nightly_with_downstream(gh, "c4" * 20, D(2026, 6, 8))


class TestAdaptationFor(unittest.TestCase):
    def test_open_pr_with_branch(self):
        gh = make_world()
        self.assertEqual(
            cm.adaptation_for(gh, "f1" * 20),
            {"pr": 4242, "branch": "adaptation-4242", "sha": "a4" * 20},
        )

    def test_no_pr(self):
        gh = make_world()
        self.assertIsNone(cm.adaptation_for(gh, "c6" * 20))

    def test_closed_pr_ignored(self):
        gh = make_world()
        gh.pulls["f1" * 20] = [(4242, "closed")]
        self.assertIsNone(cm.adaptation_for(gh, "f1" * 20))

    def test_pr_without_adaptation_branch(self):
        gh = make_world()
        gh.adaptation_branches = {}
        self.assertIsNone(cm.adaptation_for(gh, "f1" * 20))


# --------------------------------------------------------------------------- #
# end to end (stubbed network)
# --------------------------------------------------------------------------- #
class TestGatherStats(unittest.TestCase):
    def test_branch_commit(self):
        gh = make_world()
        stats = cm.gather_stats(gh, "f1f1")
        self.assertEqual(stats["commit"]["sha"], "f1" * 20)
        self.assertEqual(stats["merge_base"]["sha"], "c4" * 20)
        self.assertEqual(stats["merge_base"]["ahead_by"], 2)
        self.assertEqual(stats["merge_base"]["behind_by"], 2)
        self.assertEqual(stats["nightly"]["tag"], "nightly-2026-06-08")
        d = stats["nightly_with_downstream"]
        self.assertEqual(d["tag"], "nightly-2026-06-08")
        self.assertEqual(d["downstream"]["branch"], "green-nightly-2026-06-08")
        self.assertEqual(d["downstream"]["sha"], "g8" * 20)
        self.assertEqual(d["adaptation"]["branch"], "adaptation-4242")

    def test_master_tip_splits_the_two_nightlies(self):
        gh = make_world()
        stats = cm.gather_stats(gh, "c6c6")
        self.assertEqual(stats["nightly"]["tag"], "nightly-2026-06-09")
        # No green downstream build for June 9 yet: fall back to June 8.
        self.assertEqual(
            stats["nightly_with_downstream"]["tag"], "nightly-2026-06-08"
        )
        self.assertIsNone(stats["nightly_with_downstream"]["adaptation"])

    def test_render_and_json_roundtrip(self):
        gh = make_world()
        stats = cm.gather_stats(gh, "c6c6")
        text = cm.render_stats(stats)
        self.assertIn("nightly:               nightly-2026-06-09", text)
        # The downstream nightly differs from the plain one: no "(same)".
        self.assertNotIn("(same)", text)
        self.assertIn("downstream-lean4: green-nightly-2026-06-08", text)
        self.assertNotIn("adaptation branch", text)
        self.assertEqual(json.loads(json.dumps(stats)), stats)

    def test_render_adaptation_branch(self):
        gh = make_world()
        text = cm.render_stats(cm.gather_stats(gh, "f1f1"))
        self.assertIn("adaptation branch: adaptation-4242  a4a4a4a4a4a4  (PR #4242)", text)

    def test_render_marks_same_nightly(self):
        gh = make_world()
        stats = cm.gather_stats(gh, "f1f1")
        self.assertIn("(same)", cm.render_stats(stats))


if __name__ == "__main__":
    unittest.main()
