#!/usr/bin/env python3
"""Tests for tmux-osc52-screen and its install.sh. Stdlib unittest only.

    python3 test_tmux_osc52_screen.py      # or: python3 -m unittest -v

A fake `tmux` on PATH stands in for the real one: it prints a buffer from a
file, lists plain files as client ttys, and logs the commands it receives.
Every installer test runs with HOME set to a temporary directory.
"""

import base64
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "tmux-osc52-screen"
INSTALL = HERE / "install.sh"

FAKE_TMUX = r"""#!/bin/sh
echo "$*" >> "$FAKE_DIR/log"
case "$1" in
  save-buffer) cat "$FAKE_DIR/buffer" ;;
  list-clients) cat "$FAKE_DIR/clients" ;;
  info) [ -e "$FAKE_DIR/running" ] ;;
  show) cat "$FAKE_DIR/overrides" 2>/dev/null ;;
  *) : ;;
esac
"""

RECIPE = """\
# Clipboard through screen: stop tmux's own one-piece OSC 52, send a split one from a hook
set -as terminal-overrides ',screen*:Ms@'
set-hook -g after-load-buffer 'run-shell -b "/home/u/.local/bin/tmux-osc52-screen"'
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.fake = self.tmp / "fake"
        self.fake.mkdir()
        bindir = self.tmp / "bin"
        bindir.mkdir()
        (bindir / "tmux").write_text(FAKE_TMUX)
        (bindir / "tmux").chmod(0o755)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
                        FAKE_DIR=str(self.fake), HOME=str(self.home))

    def tearDown(self):
        subprocess.run(["rm", "-rf", str(self.tmp)])

    def log(self):
        p = self.fake / "log"
        return p.read_text().splitlines() if p.exists() else []


class CopyScript(Base):
    def copy(self, data: bytes, ttys=1):
        (self.fake / "buffer").write_bytes(data)
        paths = [self.tmp / f"tty{i}" for i in range(ttys)]
        for p in paths:
            p.write_bytes(b"")
        (self.fake / "clients").write_text("".join(f"{p}\n" for p in paths))
        subprocess.run([str(SCRIPT)], env=self.env, check=True)
        return [p.read_bytes() for p in paths]

    def decode(self, out: bytes):
        """Check the DCS framing and return (piece lengths, decoded payload)."""
        pieces = re.findall(rb"\x1bP(.*?)\x1b\\", out, re.S)
        self.assertEqual(b"".join(b"\x1bP" + p + b"\x1b\\" for p in pieces), out)
        inner = b"".join(pieces)
        m = re.fullmatch(rb"\x1b\]52;c;([A-Za-z0-9+/=]*)\x07", inner)
        self.assertIsNotNone(m, inner)
        return [len(p) for p in pieces], base64.b64decode(m.group(1))

    def test_short_buffer(self):
        (out,) = self.copy(b"hello")
        _, data = self.decode(out)
        self.assertEqual(data, b"hello")

    def test_long_buffer_is_split_into_short_pieces(self):
        payload = bytes(range(256)) * 20
        (out,) = self.copy(payload)
        lengths, data = self.decode(out)
        self.assertEqual(data, payload)
        self.assertGreater(len(lengths), 10)
        self.assertLessEqual(max(lengths), 76 + len(b"\x1b]52;c;"))

    def test_every_client_gets_the_sequence(self):
        outs = self.copy(b"x\ny", ttys=3)
        self.assertEqual(len(set(outs)), 1)
        self.assertEqual(self.decode(outs[0])[1], b"x\ny")

    def test_empty_buffer_writes_nothing(self):
        (out,) = self.copy(b"")
        self.assertEqual(out, b"")


class Installer(Base):
    def install(self):
        return subprocess.run(["bash", str(INSTALL)], env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def conf(self):
        return (self.home / ".tmux.conf").read_text()

    def hook_line(self):
        return f"""set-hook -g after-load-buffer 'run-shell -b "{SCRIPT}"'"""

    def test_fresh_install_creates_block(self):
        self.install()
        conf = self.conf()
        self.assertIn("set -as terminal-overrides ',screen*:Ms@'", conf)
        self.assertIn(self.hook_line(), conf)
        self.assertTrue(conf.startswith("# BEGIN tmux-osc52-screen"))

    def test_rerun_is_idempotent_and_keeps_other_lines(self):
        (self.home / ".tmux.conf").write_text("set -g mouse on\n")
        self.install()
        first = self.conf()
        self.install()
        self.assertEqual(self.conf(), first)
        self.assertTrue(first.startswith("set -g mouse on\n\n# BEGIN"))
        self.assertEqual(first.count("# BEGIN tmux-osc52-screen"), 1)

    def test_replaces_the_copy_paste_recipe(self):
        (self.home / ".tmux.conf").write_text("set -g mouse on\n" + RECIPE + "bind r source-file ~/.tmux.conf\n")
        self.install()
        conf = self.conf()
        self.assertNotIn(".local/bin/tmux-osc52-screen", conf)
        self.assertEqual(conf.count("Ms@"), 1)
        self.assertIn("set -g mouse on\nbind r source-file ~/.tmux.conf\n\n# BEGIN", conf)
        backups = list(self.home.glob(".tmux.conf.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertIn(RECIPE, backups[0].read_text())

    def test_no_server_means_no_tmux_commands(self):
        self.install()
        self.assertEqual([l for l in self.log() if not l.startswith("info")], [])

    def test_running_server_gets_settings_once(self):
        (self.fake / "running").write_text("")
        self.install()
        log = self.log()
        self.assertIn("set -as terminal-overrides ,screen*:Ms@", log)
        self.assertIn(f'set-hook -g after-load-buffer run-shell -b "{SCRIPT}"', log)
        # With the override already present, the installer does not add it again.
        (self.fake / "log").unlink()
        (self.fake / "overrides").write_text("linux*:AX@\nscreen*:Ms@\n")
        self.install()
        self.assertFalse(any(l.startswith("set -as") for l in self.log()))


if __name__ == "__main__":
    unittest.main()
