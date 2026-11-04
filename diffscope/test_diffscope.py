#!/usr/bin/env python3
"""Tests for diffscope. Stdlib unittest only — no third-party packages.

    python3 test_diffscope.py            # or: python3 -m unittest -v

Unit tests cover intra-line highlighting and the three-way region/row logic
(including a randomized property test); integration tests drive the diff
backends and the HTTP API through real git repos and are skipped without git.
"""

import importlib.machinery
import importlib.util
import json
import os
import random
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent


def _load():
    loader = importlib.machinery.SourceFileLoader("diffscope_under_test", str(HERE / "diffscope"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


ds = _load()


def blocks(old, new):
    """(m0, ml, x0, xl) change blocks between two line lists, like `git diff -U0`."""
    return [(i1, i2 - i1, j1, j2 - j1)
            for op, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
            if op != "equal"]


# --------------------------------------------------------------------------- #
# intra-line highlighting
# --------------------------------------------------------------------------- #
class IntralineTests(unittest.TestCase):
    def test_word_change(self):
        a, b = ds.intraline("let x = foo(1)", "let x = bar(1)")
        self.assertEqual(a, [[8, 11]])
        self.assertEqual(b, [[8, 11]])

    def test_pure_insertion_has_empty_old_spans(self):
        a, b = ds.intraline("line 5", "line 5 B")
        self.assertEqual(a, [])
        self.assertEqual(b, [[6, 8]])

    def test_dissimilar_lines_not_highlighted(self):
        self.assertEqual(ds.intraline("completely different", "x = 42;"), (None, None))

    def test_long_lines_skipped(self):
        long = "a " * ds.MAX_INTRALINE
        self.assertEqual(ds.intraline(long, long + "b"), (None, None))

    def test_annotate_hunk_pairs_runs(self):
        h = {"lines": [
            {"kind": "context", "text": "x"},
            {"kind": "del", "text": "alpha beta"}, {"kind": "del", "text": "gamma"},
            {"kind": "add", "text": "alpha BETA"},
            {"kind": "context", "text": "y"},
            {"kind": "add", "text": "lonely"}]}
        ds.annotate_hunk(h)
        L = h["lines"]
        self.assertEqual(L[1]["hl"], [[6, 10]])
        self.assertEqual(L[3]["hl"], [[6, 10]])
        self.assertNotIn("hl", L[2])          # no partner
        self.assertNotIn("hl", L[5])


# --------------------------------------------------------------------------- #
# three-way logic
# --------------------------------------------------------------------------- #
def check_side(tc, region, side_idx, base, side):
    """The pane must read as a contiguous slice of base (ctx+del) and of the
    side (ctx+add), with matching texts and consecutive line numbers."""
    ms, xs = [], []
    for row in region["rows"]:
        c = row[side_idx]
        if c["k"] in ("ctx", "del"):
            tc.assertEqual(c["t"], base[c["m"] - 1])
            ms.append(c["m"])
        if c["k"] in ("ctx", "add"):
            tc.assertEqual(c["t"], side[c["x"] - 1])
            xs.append(c["x"])
    tc.assertEqual(ms, list(range(region["m1"], region["m2"] + 1)))
    if len(xs) > 1:
        tc.assertEqual(xs, list(range(xs[0], xs[-1] + 1)))
    return xs


class ThreeWayLogicTests(unittest.TestCase):
    def test_m_of_x(self):
        bl = [(2, 1, 2, 3)]                  # base line 2 replaced by 3 lines
        self.assertEqual(ds.m_of_x(1, bl, False), 1)
        self.assertEqual(ds.m_of_x(3, bl, False), 2)    # inside → snap to start
        self.assertEqual(ds.m_of_x(3, bl, True), 3)     # inside → snap to end
        self.assertEqual(ds.m_of_x(6, bl, False), 4)    # after: shifted by -2

    def test_identical_change_on_both_sides_hidden(self):
        base = [f"l{i}" for i in range(20)]
        a = list(base); a[3] = "same"; a[10] = "A"
        b = list(base); b[3] = "same"; b[10] = "B"
        regions = ds.three_way_regions(blocks(a, b), blocks(base, a), blocks(base, b), len(base), 0)
        self.assertEqual(regions, [[10, 11]])

    def test_conflict_classification(self):
        base = [f"l{i}" for i in range(20)]
        a = list(base); a[5] = "A"
        b = list(base); b[5] = "B"; b[15] = "B2"
        ba, bb = blocks(base, a), blocks(base, b)
        regs = ds.three_way_regions(blocks(a, b), ba, bb, len(base), 1)
        out = [ds.render_region(m1, m2, base, a, b, ba, bb)["changed"] for m1, m2 in regs]
        self.assertEqual(out, ["both", "after"])

    def test_random_property(self):
        rnd = random.Random(1234)
        for trial in range(400):
            base = [rnd.choice("abcdefgh") for _ in range(rnd.randint(0, 25))]

            def mutate(lines):
                out = list(lines)
                for _ in range(rnd.randint(0, 4)):
                    op = rnd.random()
                    i = rnd.randint(0, len(out))
                    if op < 0.4 and i < len(out):
                        out[i] = rnd.choice("XYZab")
                    elif op < 0.7:
                        out[i:i] = [rnd.choice("XYZab") for _ in range(rnd.randint(1, 3))]
                    elif i < len(out):
                        del out[i:i + rnd.randint(1, 3)]
                return out

            a, b = mutate(base), mutate(base)
            ba, bb, hab = blocks(base, a), blocks(base, b), blocks(a, b)
            ctx = rnd.choice([0, 1, 3])
            regs = ds.three_way_regions(hab, ba, bb, len(base), ctx)
            covered_a, covered_b = set(), set()
            for m1, m2 in regs:
                self.assertLessEqual(m1, m2 + 0)
                r = ds.render_region(m1, m2, base, a, b, ba, bb)
                covered_a.update(check_side(self, r, 0, base, a))
                covered_b.update(check_side(self, r, 1, base, b))
            # every line that differs tip-to-tip is shown on its side
            for a0, al, b0, bl in hab:
                for x in range(a0, a0 + al):
                    self.assertIn(x + 1, covered_a, f"trial {trial}: A line {x + 1} missing")
                for x in range(b0, b0 + bl):
                    self.assertIn(x + 1, covered_b, f"trial {trial}: B line {x + 1} missing")
            if not hab:
                self.assertEqual(regs, [])


# --------------------------------------------------------------------------- #
# integration through git
# --------------------------------------------------------------------------- #
@unittest.skipUnless(shutil.which("git"), "git not available")
class GitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        self.git("init", "-q", "-b", "main")
        self.write("f.txt", "".join(f"line {i}\n" for i in range(1, 31)))
        self.write("mv.txt", "".join(f"row {i}\n" for i in range(1, 21)))
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.git("checkout", "-qb", "a")
        self.sub("f.txt", "line 5\n", "line five A\n")
        self.git("mv", "mv.txt", "moved.txt")
        self.git("commit", "-qam", "A")
        self.git("checkout", "-q", "main")
        self.git("checkout", "-qb", "b")
        self.sub("f.txt", "line 5\n", "line 5 B\n")
        self.sub("f.txt", "line 28\n", "line 28 by B\n")
        self.sub("mv.txt", "row 10\n", "row ten (B)\n")
        self.git("commit", "-qam", "B")
        self.root, self.bare = ds.open_repo(self.repo)

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], env=self.env, check=True,
                              stdout=subprocess.PIPE, text=True).stdout

    def write(self, name, text):
        Path(self.repo, name).write_text(text)

    def sub(self, name, old, new):
        p = Path(self.repo, name)
        p.write_text(p.read_text().replace(old, new))

    def test_rejects_option_like_revisions(self):
        with self.assertRaises(ds.GitError):
            ds.resolve_side(self.root, "--output=/tmp/pwned")
        with self.assertRaises(ds.GitError):
            ds.resolve_side(self.root, "no-such-branch")

    def test_three_dot_vs_two_dot(self):
        d3 = ds.two_way(self.root, False, "a", "b", "three-dot", 3, False, True)
        d2 = ds.two_way(self.root, False, "a", "b", "two-dot", 3, False, True)
        self.assertIsNotNone(d3["merge_base"])
        self.assertIsNone(d2["merge_base"])
        p3 = {f["new_path"] for f in d3["files"]}
        self.assertEqual(p3, {"f.txt", "mv.txt"})          # only B's changes
        renames = {(f["old_path"], f["new_path"]) for f in d2["files"] if f["status"] == "renamed"}
        self.assertEqual(renames, {("moved.txt", "mv.txt")})  # A's rename shows tip-to-tip

    def test_worktree_index_and_untracked(self):
        self.sub("f.txt", "line 1\n", "line one\n")
        self.write("new.txt", "fresh\n")
        d = ds.two_way(self.root, False, "HEAD", ds.WORKTREE, "three-dot", 3, False, True)
        files = {f["new_path"]: f for f in d["files"]}
        self.assertTrue(files["new.txt"]["untracked"])
        self.assertEqual(files["f.txt"]["adds"], 1)
        d = ds.two_way(self.root, False, "HEAD", ds.WORKTREE, "three-dot", 3, False, False)
        self.assertNotIn("new.txt", {f["new_path"] for f in d["files"]})
        self.assertEqual(ds.two_way(self.root, False, "HEAD", ds.INDEX, "two-dot", 3, False, True)["files"], [])
        self.git("add", "f.txt")
        self.assertEqual(len(ds.two_way(self.root, False, "HEAD", ds.INDEX, "two-dot", 3, False, True)["files"]), 1)
        rev = ds.two_way(self.root, False, ds.WORKTREE, "HEAD", "two-dot", 3, False, True)
        st = {(f["old_path"], f["status"]) for f in rev["files"]}
        self.assertIn(("new.txt", "deleted"), st)

    def test_ignore_whitespace(self):
        self.git("checkout", "-q", "a")
        self.sub("f.txt", "line 7\n", "line   7\n")
        self.git("commit", "-qam", "ws")
        d = ds.two_way(self.root, False, "a~1", "a", "two-dot", 3, False, True)
        self.assertEqual(len(d["files"]), 1)
        d = ds.two_way(self.root, False, "a~1", "a", "two-dot", 3, True, True)
        self.assertEqual(d["files"], [])

    def test_three_way_with_rename_on_one_side(self):
        d = ds.three_way(self.root, False, "a", "b", 1, False)
        files = {(f["old_path"], f["new_path"]): f for f in d["files"]}
        f = files[("f.txt", "f.txt")]
        self.assertEqual([r["changed"] for r in f["regions"]], ["both", "after"])
        m = files[("moved.txt", "mv.txt")]
        self.assertEqual(m["base_path"], "mv.txt")
        # A only renamed; B's edit to row 10 is the one difference in content.
        self.assertEqual(len(m["regions"]), 1)
        rows = m["regions"][0]["rows"]
        self.assertTrue(all(r[0]["k"] in ("ctx", "pad") for r in rows))
        self.assertIn("row ten (B)", [r[1]["t"] for r in rows if r[1]["k"] == "add"])

    def test_exclude_pathspecs(self):
        self.assertEqual(ds.exclude_pathspecs(" stage0/  **/*.olean :(exclude)x "),
                         [":(exclude)stage0", ":(exclude,glob)**/*.olean", ":(exclude,glob)**/*.olean/**",
                          ":(exclude)x"])
        self.assertEqual(ds.exclude_pathspecs(""), [])

    def test_exclude_two_way_three_way_untracked(self):
        os.makedirs(Path(self.repo, "stage0", "src"))
        self.git("checkout", "-q", "b")
        self.write("stage0/src/gen.c", "generated\n")
        self.write("keep.c", "x\n")
        self.git("add", ".")
        self.git("commit", "-qm", "stage0")
        self.write("stage0/src/untracked.c", "u\n")
        self.write("other.olean", "bin\n")

        def paths(d):
            return {f["new_path"] or f["old_path"] for f in d["files"]}
        d = ds.two_way(self.root, False, "main", ds.WORKTREE, "three-dot", 3, False, True)
        self.assertTrue({"stage0/src/gen.c", "stage0/src/untracked.c", "other.olean"} <= paths(d))
        d = ds.two_way(self.root, False, "main", ds.WORKTREE, "three-dot", 3, False, True,
                       "stage0 *.olean")
        self.assertEqual(paths(d), {"f.txt", "mv.txt", "keep.c"})
        d = ds.three_way(self.root, False, "a", "b", 3, False, "stage0/")
        self.assertNotIn("stage0/src/gen.c", paths(d))
        self.assertIn("keep.c", paths(d))
        d = ds.three_way(self.root, False, "a", "b", 3, False, "**/src")
        self.assertNotIn("stage0/src/gen.c", paths(d))

    def test_search_revs_covers_all_refs(self):
        head = self.git("rev-parse", "HEAD").strip()
        # Many remote refs (more than any display cap), plus origin/HEAD.
        refs = "".join(f"create refs/remotes/origin/feature-{i:04d} {head}\n" for i in range(1500))
        subprocess.run(["git", "-C", self.repo, "update-ref", "--stdin"], input=refs, text=True,
                       env=self.env, check=True)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/feature-0000")
        self.git("tag", "v1.0", "main")

        def names(q):
            return [i["name"] for i in ds.search_revs(self.root, False, q)["items"]]
        self.assertEqual(names("origin/feature-1499"), ["origin/feature-1499"])
        self.assertEqual(names("origin/feature-0007"), ["origin/feature-0007"])
        self.assertEqual(names("feature 0042"), ["origin/feature-0042"])   # tokens, any order
        self.assertNotIn("origin", [i["name"] for i in ds.search_revs(self.root, False, "orig")["items"]
                                    if i["kind"] == "remote"])
        res = ds.search_revs(self.root, False, "")
        self.assertEqual([i["name"] for i in res["items"][:3]], [ds.WORKTREE, ds.INDEX, "HEAD"])
        self.assertEqual(len(res["items"]), 50)
        self.assertGreater(res["total"], 1500)
        self.assertEqual(names("v1")[0], "v1.0")
        top = ds.search_revs(self.root, False, "main~0")["items"][0]   # rev expressions resolve
        self.assertEqual((top["name"], top["kind"]), ("main~0", "rev"))
        self.assertEqual(names("--output=x"), [])                       # never handed to git
        self.assertEqual(ds.search_revs(self.root, True, "")["items"][0]["name"], "HEAD")  # bare: no specials

    def test_three_way_requires_commits(self):
        with self.assertRaises(ds.GitError):
            ds.three_way(self.root, False, "a", ds.WORKTREE, 3, False)

    def test_http_api(self):
        from http.server import ThreadingHTTPServer
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), ds.Handler)
        httpd.defaults = {"repo": self.root, "before": "a", "after": "b", "mode": "three-way"}
        httpd.loopback_only = True
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # bypass $http_proxy
        old_state = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = os.path.join(self.repo, ".state")
        try:
            page = opener.open(base + "/").read().decode()
            self.assertIn('"mode": "three-way"', page)
            q = urlencode({"repo": self.root, "before": "a", "after": "b", "mode": "three-way"})
            d = json.loads(opener.open(f"{base}/api/diff?{q}").read())
            self.assertEqual(d["mode"], "three-way")
            info = json.loads(opener.open(f"{base}/api/repo?{urlencode({'repo': self.root})}").read())
            self.assertEqual(info["head"]["branch"], "b")
            revs = json.loads(opener.open(f"{base}/api/revs?{urlencode({'repo': self.root, 'q': 'mai'})}").read())
            self.assertEqual(revs["items"][0]["name"], "main")
            self.assertEqual(info["recent"][0], self.root)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                opener.open(f"{base}/api/diff?{urlencode({'repo': self.root, 'before': 'nope', 'after': 'b'})}")
            self.assertEqual(cm.exception.code, 400)
            cm.exception.close()
            # The exclude list is remembered per repository and handed back on open.
            q = urlencode({"repo": self.root, "before": "a", "after": "b", "exclude": "  f.txt  "})
            d = json.loads(opener.open(f"{base}/api/diff?{q}").read())
            self.assertEqual(d["exclude"], "f.txt")
            self.assertNotIn("f.txt", {f["new_path"] for f in d["files"]})
            q = urlencode({"repo": self.root, "before": "a", "after": "b"})   # no exclude param:
            opener.open(f"{base}/api/diff?{q}").read()                          # doesn't reset it
            info = json.loads(opener.open(f"{base}/api/repo?{urlencode({'repo': self.root})}").read())
            self.assertEqual(info["exclude"], "f.txt")
            req = urllib.request.Request(base + "/", headers={"Host": "evil.example"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                opener.open(req)
            self.assertEqual(cm.exception.code, 403)
            cm.exception.close()
        finally:
            if old_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_state
            httpd.shutdown()
            httpd.server_close()


    def test_unix_socket_server(self):
        sock = os.path.join(self.repo, ".run", "ds.sock")
        env = {**self.env, "XDG_STATE_HOME": os.path.join(self.repo, ".state")}
        proc = subprocess.Popen([sys.executable, str(HERE / "diffscope"), "-C", self.repo,
                                 "--socket", sock, "--socket-mode", "640"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for _ in range(100):
                if os.path.exists(sock):
                    break
                time.sleep(0.05)
            self.assertEqual(stat.S_IMODE(os.stat(sock).st_mode), 0o640)

            def get(path, host):
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                c.connect(sock)
                c.sendall(f"GET {path} HTTP/1.0\r\nHost: {host}\r\n\r\n".encode())
                data = b""
                while chunk := c.recv(65536):
                    data += chunk
                c.close()
                head, _, body = data.partition(b"\r\n\r\n")
                return int(head.split()[1]), body

            # Any Host is fine (a proxy forwards its own), and a forwarded
            # path prefix in front of the routes is tolerated.
            code, body = get("/", "proxy.example")
            self.assertEqual(code, 200)
            self.assertIn(b"diffscope</h1>", body)
            q = urlencode({"repo": self.root, "before": "a", "after": "b", "mode": "two-dot"})
            code, body = get(f"/sub/dir/api/diff?{q}", "proxy.example")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body)["mode"], "two-dot")
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
        self.assertFalse(os.path.exists(sock), "socket file not removed on SIGTERM")


if __name__ == "__main__":
    unittest.main()
