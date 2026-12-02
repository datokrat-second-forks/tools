#!/usr/bin/env python3
"""Tests for as-socket. Stdlib unittest only.

    python3 test_as_socket.py      # or: python3 -m unittest -v

Each test runs the real script as a subprocess, with `python3 -m http.server`
(or a shell one-liner) as the wrapped command, in a temporary directory.
"""

import http.client
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "as-socket"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.unix_path)


def get(sock_path, path="/"):
    conn = UnixHTTPConnection(sock_path)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def wait_for(cond, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie still answers kill(0); treat it as dead.
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


class AsSocketTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.www = self.dir / "www"
        self.www.mkdir()
        (self.www / "index.html").write_text("hello\n")
        self.sock = str(self.dir / "s.sock")
        self.port = free_port()
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stdout.close()
            p.stderr.close()
        self.tmp.cleanup()

    def start(self, *cmd, args=None):
        args = [str(self.port), self.sock] if args is None else args
        p = subprocess.Popen(
            [sys.executable, str(SCRIPT), *args, "--", *cmd],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.procs.append(p)
        return p

    def http_server(self, delay=0):
        cmd = f"exec {sys.executable} -m http.server -b 127.0.0.1 -d {self.www} {self.port}"
        if delay:
            cmd = f"sleep {delay}; {cmd}"
        return self.start("sh", "-c", cmd)

    def test_forwards_requests(self):
        p = self.http_server()
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        self.assertEqual(get(self.sock), (200, b"hello\n"))
        self.assertEqual(get(self.sock, "/index.html"), (200, b"hello\n"))

    def test_large_body(self):
        data = os.urandom(8 * 1024 * 1024)
        (self.www / "big").write_bytes(data)
        self.http_server()
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        status, body = get(self.sock, "/big")
        self.assertEqual(status, 200)
        self.assertEqual(body, data)

    def test_concurrent_connections(self):
        self.http_server()
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        conns = [UnixHTTPConnection(self.sock) for _ in range(5)]
        for c in conns:
            c.connect()
        for c in conns:
            c.request("GET", "/")
        for c in conns:
            r = c.getresponse()
            self.assertEqual((r.status, r.read()), (200, b"hello\n"))
            c.close()

    def test_waits_for_slow_startup(self):
        # The socket exists before the command listens; early clients wait.
        self.http_server(delay=1)
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        self.assertEqual(get(self.sock), (200, b"hello\n"))

    def test_command_exit_removes_socket_and_propagates_status(self):
        p = self.start("sh", "-c", "sleep 0.5; exit 3")
        self.assertEqual(p.wait(timeout=10), 3)
        self.assertFalse(os.path.exists(self.sock))

    def test_command_killed_by_signal(self):
        p = self.start("sh", "-c", "kill -TERM $$")
        self.assertEqual(p.wait(timeout=10), 128 + signal.SIGTERM)
        self.assertFalse(os.path.exists(self.sock))

    def test_sigterm_stops_command_and_removes_socket(self):
        p = self.http_server()
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        get(self.sock)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=10)
        self.assertFalse(os.path.exists(self.sock))
        with socket.socket() as s:
            self.assertNotEqual(s.connect_ex(("127.0.0.1", self.port)), 0)

    def test_sigkill_of_wrapper_stops_command(self):
        pidfile = self.dir / "pid"
        p = self.start("sh", "-c", f"echo $$ > {pidfile}; exec sleep 60")
        self.assertTrue(wait_for(lambda: pidfile.exists() and pidfile.read_text().strip()))
        child = int(pidfile.read_text())
        p.kill()
        p.wait()
        self.assertTrue(wait_for(lambda: not alive(child)))

    def test_no_connection_after_command_exits(self):
        p = self.start("sh", "-c", "sleep 0.5")
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        p.wait(timeout=10)
        with socket.socket(socket.AF_UNIX) as s:
            with self.assertRaises(OSError):
                s.connect(self.sock)

    def test_replaces_stale_socket(self):
        s = socket.socket(socket.AF_UNIX)
        s.bind(self.sock)
        s.close()  # leaves the file behind with nobody listening
        self.http_server()
        self.assertTrue(wait_for(lambda: self._connectable()))
        self.assertEqual(get(self.sock), (200, b"hello\n"))

    def _connectable(self):
        try:
            return get(self.sock)[0] == 200
        except OSError:
            return False

    def test_refuses_socket_in_use(self):
        s = socket.socket(socket.AF_UNIX)
        s.bind(self.sock)
        s.listen()
        try:
            p = self.start("true")
            self.assertEqual(p.wait(timeout=10), 2)
            self.assertIn("in use", p.stderr.read())
            self.assertTrue(os.path.exists(self.sock))
        finally:
            s.close()

    def test_refuses_non_socket_file(self):
        Path(self.sock).write_text("precious")
        p = self.start("true")
        self.assertEqual(p.wait(timeout=10), 2)
        self.assertEqual(Path(self.sock).read_text(), "precious")

    def test_usage_errors(self):
        for args in (["8080", self.sock], ["notaport", self.sock], ["8080"]):
            p = subprocess.run([sys.executable, str(SCRIPT), *args],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2, args)

    def test_host_port(self):
        self.start(sys.executable, "-m", "http.server", "-b", "127.0.0.1",
                   "-d", str(self.www), str(self.port),
                   args=[f"127.0.0.1:{self.port}", self.sock])
        self.assertTrue(wait_for(lambda: os.path.exists(self.sock)))
        self.assertEqual(get(self.sock), (200, b"hello\n"))


if __name__ == "__main__":
    unittest.main()
