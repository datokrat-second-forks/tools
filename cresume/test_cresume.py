#!/usr/bin/env python3
"""Tests for cresume. Stdlib unittest only — no third-party packages.

    python3 test_cresume.py     # or: python3 -m unittest -v

Every test builds a fake Claude config dir (selected via $CLAUDE_CONFIG_DIR)
with hand-written transcripts. Transcript scanning is tested by importing the
script as a module; the picker and the final `claude --resume` are tested by
driving the CLI with fzf hidden from PATH (numbered-list fallback) and a stub
`claude` that reports its cwd and arguments.
"""

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "cresume"


def load_module(config_dir):
    os.environ["CLAUDE_CONFIG_DIR"] = str(config_dir)
    loader = importlib.machinery.SourceFileLoader("cresume_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def user(text, cwd, **extra):
    rec = {"parentUuid": None, "type": "user", "cwd": cwd, "gitBranch": "main",
           "timestamp": "2026-10-01T12:00:00.000Z",
           "message": {"role": "user", "content": text}, "origin": {"kind": "human"}}
    rec.update(extra)
    return rec


def assistant(text, cwd):
    return {"parentUuid": "x", "type": "assistant", "cwd": cwd,
            "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def proc_start(pid):
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = self.root / "claude"
        (self.cfg / "projects").mkdir(parents=True)
        (self.cfg / "sessions").mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.m = load_module(self.cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, sid, cwd, records, mtime=None, project=None):
        cwd = str(cwd)
        d = self.cfg / "projects" / (project or self.m.project_key(cwd))
        d.mkdir(exist_ok=True)
        p = d / f"{sid}.jsonl"
        p.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))
        if mtime is not None:
            os.utime(p, (mtime, mtime))
        return p

    def live(self, sid, pid, start):
        (self.cfg / "sessions" / f"{sid}.json").write_text(
            json.dumps({"pid": pid, "sessionId": sid, "procStart": start}))


class ScanTest(Fixture):
    def test_title_prefers_custom_then_ai_then_first_prompt(self):
        cwd = str(self.work)
        recs = [{"type": "mode", "mode": "normal"},
                user("<command-name>/clear</command-name>", cwd),
                user("ignored notification", cwd, origin={"kind": "task-notification"}),
                user("fix the parser", cwd),
                assistant("done", cwd)]
        p = self.session("a", cwd, recs)
        self.assertEqual(self.m.scan(p)["title"], "fix the parser")
        self.assertEqual(self.m.scan(p)["first_prompt"], "fix the parser")

        self.session("a", cwd, recs + [{"type": "ai-title", "aiTitle": "old"},
                                       {"type": "ai-title", "aiTitle": "Parser fix"}])
        self.assertEqual(self.m.scan(p)["title"], "Parser fix")

        self.session("a", cwd, recs + [{"type": "custom-title", "customTitle": "mine"},
                                       {"type": "ai-title", "aiTitle": "Parser fix"}])
        self.assertEqual(self.m.scan(p)["title"], "mine")

    def test_session_without_messages_is_skipped(self):
        p = self.session("e", self.work, [{"type": "mode", "mode": "normal"}])
        self.assertIsNone(self.m.scan(p))

    def test_relocated_session_resumes_from_new_dir(self):
        old, new = self.work / "old", self.work / "new"
        p = self.session("r", old, [user("hi", str(old)),
                                    {"type": "relocated", "relocatedCwd": str(new)}],
                         project=self.m.project_key(str(new)))
        info = self.m.scan(p)
        self.assertEqual(info["cwd"], str(old))
        self.assertEqual(info["resume_dir"], str(new))

    def test_cwd_wins_when_it_matches_the_project_dir(self):
        # A later `cd` inside the session changes the records' cwd; the
        # transcript stays filed under the starting directory.
        sub = self.work / "sub"
        p = self.session("c", self.work, [user("hi", str(self.work)),
                                          user("more", str(sub))])
        self.assertEqual(self.m.scan(p)["resume_dir"], str(self.work))


class ListTest(Fixture):
    def test_newest_first_and_running_excluded(self):
        cwd = str(self.work)
        self.session("old", cwd, [user("o", cwd)], mtime=1_000_000)
        self.session("new", cwd, [user("n", cwd)], mtime=2_000_000)
        self.session("mid", cwd, [user("m", cwd)], mtime=1_500_000)
        self.session("busy", cwd, [user("b", cwd)], mtime=3_000_000)
        self.live("busy", os.getpid(), proc_start(os.getpid()))
        # Stale entries: a reused pid (start time mismatch) and a dead pid.
        self.live("mid", os.getpid(), "1")
        self.live("old", 2**22 + 12345, "1")
        self.assertEqual([s["id"] for s in self.m.all_sessions()], ["new", "mid", "old"])


class CliTest(Fixture):
    def setUp(self):
        super().setUp()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        stub = self.bin / "claude"
        stub.write_text('#!/bin/sh\necho "cwd=$(pwd)"\necho "args=$*"\n')
        stub.chmod(0o755)

    def run_cli(self, *args, choice="1"):
        # PATH holds only the stub claude: no fzf, so the numbered-list
        # fallback reads `choice`.
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.cfg), PATH=str(self.bin))
        return subprocess.run([sys.executable, str(SCRIPT), *args], input=choice + "\n",
                              text=True, capture_output=True, env=env)

    def test_resume_runs_claude_in_session_dir(self):
        a, b = self.work / "a", self.work / "b"
        a.mkdir(), b.mkdir()
        self.session("s-a", a, [user("in a", str(a))], mtime=1_000_000)
        self.session("s-b", b, [user("in b", str(b))], mtime=2_000_000)
        res = self.run_cli("--", "--fork-session", choice="2")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn(f"cwd={a}", res.stdout)
        self.assertIn("args=--resume s-a --fork-session", res.stdout)

    def test_print_and_cancel(self):
        self.session("s", self.work, [user("hello", str(self.work))])
        res = self.run_cli("--print")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.endswith(f"s\t{self.work}\n"), res.stdout)
        self.assertEqual(self.run_cli("--print", choice="").returncode, 1)

    def test_missing_dir_is_reported(self):
        gone = self.work / "gone"
        self.session("g", gone, [user("hi", str(gone))])
        res = self.run_cli()
        self.assertEqual(res.returncode, 1)
        self.assertIn("no longer exists", res.stderr)

    def test_preview(self):
        cwd = str(self.work)
        self.session("p", cwd, [user("first question", cwd), assistant("an answer", cwd),
                                user("follow-up", cwd),
                                {"type": "ai-title", "aiTitle": "The title"}])
        res = self.run_cli("_preview", "p")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(res.stdout.startswith("The title\n"))
        self.assertIn("prompts  : 2", res.stdout)
        self.assertIn("claude: an answer", res.stdout)
        self.assertIn("you:    follow-up", res.stdout)


if __name__ == "__main__":
    unittest.main()
