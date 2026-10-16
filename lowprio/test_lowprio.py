#!/usr/bin/env python3
"""Tests for lowprio. Stdlib unittest only — no third-party packages.

    python3 test_lowprio.py      # or: python3 -m unittest -v

The tests never touch the real /sys/fs/cgroup. Each one builds a fake cgroup
tree in a temporary directory and swaps `lowprio.write` for an emulator that
models the one kernel behaviour a plain file cannot: writing a pid to a
cgroup's `cgroup.procs` *removes* it from the cgroup it came from.
"""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "lowprio"
WATCH = HERE / "lowprio-watch"

GIB = 1024 ** 3


def _load():
    loader = importlib.machinery.SourceFileLoader("lowprio_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


lp = _load()


class CgroupTestCase(unittest.TestCase):
    """A fake cgroup v2 tree plus an emulator for process migration."""

    ALL_CONTROLLERS = "cpuset cpu io memory hugetlb pids"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.writes = []       # (path, value) in order, migrations excluded
        self.unmovable = set()  # pids the emulator refuses to migrate

        real_write = lp.write

        def fake_write(path, value):
            path = Path(path)
            if path.name == "cgroup.procs" and path.parent != self.root:
                pid = str(value)
                if pid in self.unmovable:
                    raise lp.LowprioError(f"cannot move {pid}: No such process")
                source = self.root / "cgroup.procs"
                left = [p for p in lp.read(source).split() if p != pid]
                real_write(source, "\n".join(left))
                with open(path, "a") as handle:
                    handle.write(pid + "\n")
                return
            self.writes.append((path.name, str(value)))
            real_write(path, value)

        lp.write = fake_write
        self.addCleanup(setattr, lp, "write", real_write)

        # Keep the daemons' glue away from /run, /var/log and the real /proc.
        self.proc = self.root / "proc"
        self.proc.mkdir()
        for name, value in (
            ("WATCH_PIDFILE", self.root / "run" / "watch.pid"),
            ("WATCH_LOG", self.root / "watch.log"),
            ("PROC", self.proc),
            ("SCHED_DIR", self.root / "run" / "sched"),
            ("TASK_LOG_DIR", self.root / "tasklogs"),
            ("SCHED_LOG", self.root / "sched.log"),
        ):
            self.addCleanup(setattr, lp, name, getattr(lp, name))
            setattr(lp, name, value)

    def make_root(self, procs=(), subtree="", controllers=None, memory_max=16 * GIB):
        write = {
            "cgroup.procs": "\n".join(str(p) for p in procs),
            "cgroup.subtree_control": subtree,
            "cgroup.controllers": self.ALL_CONTROLLERS if controllers is None
            else controllers,
            "memory.max": str(memory_max),
        }
        for name, value in write.items():
            (self.root / name).write_text(value)
        return self.root

    def written(self, name):
        """The last value written to the interface file called `name`."""
        for path, value in reversed(self.writes):
            if path == name:
                return value
        self.fail(f"nothing was written to {name}: {self.writes}")


class LimitMath(CgroupTestCase):
    def test_limit_is_the_percentage_rounded_down_to_a_page(self):
        self.assertEqual(lp.limit_bytes(16 * GIB, 70), 12025905152)
        self.assertEqual(lp.limit_bytes(16 * GIB, 70) % 4096, 0)

    def test_limit_rejects_a_percentage_out_of_range(self):
        for bad in (0, -5, 101):
            with self.assertRaises(lp.LowprioError):
                lp.limit_bytes(16 * GIB, bad)

    def test_total_memory_prefers_the_container_limit(self):
        self.make_root(memory_max=8 * GIB)
        self.assertEqual(lp.total_memory(self.root), 8 * GIB)

    def test_total_memory_falls_back_to_installed_ram(self):
        self.make_root()
        (self.root / "memory.max").write_text("max")
        self.assertGreater(lp.total_memory(self.root), 0)

    def test_mib_passes_max_through(self):
        self.assertEqual(lp.mib(2 * GIB), "2048 MiB")
        self.assertEqual(lp.mib("max"), "max")


class Delegation(CgroupTestCase):
    def test_does_nothing_when_memory_is_already_delegated(self):
        self.make_root(procs=[101], subtree="cpu memory pids")
        self.assertFalse(lp.delegate(self.root))
        self.assertEqual(self.writes, [])

    def test_moves_every_process_into_the_leaf_and_enables_controllers(self):
        self.make_root(procs=[101, 102, 103])
        self.assertTrue(lp.delegate(self.root))
        self.assertEqual(lp.read(self.root / "cgroup.procs"), "")
        moved = lp.read(self.root / lp.LEAF / "cgroup.procs").split()
        self.assertEqual(moved, ["101", "102", "103"])
        self.assertEqual(self.written("cgroup.subtree_control"), "+memory +pids +cpu")

    def test_reports_when_a_process_cannot_be_moved(self):
        self.make_root(procs=[101, 102])
        self.unmovable = {"102"}
        with self.assertRaises(lp.LowprioError) as caught:
            lp.delegate(self.root)
        self.assertIn("could not be moved", str(caught.exception))
        # The controller must not be enabled after a failed migration.
        self.assertEqual(lp.read(self.root / "cgroup.subtree_control"), "")

    def test_reports_when_the_host_withholds_the_memory_controller(self):
        self.make_root(procs=[101], controllers="cpuset cpu io pids")
        with self.assertRaises(lp.LowprioError) as caught:
            lp.delegate(self.root)
        self.assertIn("not available", str(caught.exception))


class GroupSetup(CgroupTestCase):
    def test_writes_the_ceiling_and_the_group_kill_flag(self):
        self.make_root(procs=[101])
        group, limit, total = lp.ensure_group(self.root, percent=70)
        self.assertEqual(group, self.root / lp.GROUP)
        self.assertEqual((limit, total), ("12025905152", 16 * GIB))
        self.assertEqual(self.written("memory.max"), limit)
        self.assertEqual(self.written("memory.oom.group"), "1")
        self.assertEqual(self.written("cpu.weight"), str(lp.DEFAULT_CPU_WEIGHT))

    def test_leaves_the_throttle_off_by_default(self):
        self.make_root()
        lp.ensure_group(self.root)
        self.assertEqual(self.written("memory.high"), "max")

    def test_enables_the_throttle_on_request(self):
        self.make_root()
        lp.ensure_group(self.root, percent=70, high=50)
        self.assertEqual(self.written("memory.high"), str(lp.limit_bytes(16 * GIB, 50)))

    def test_relaxes_the_throttle_before_lowering_the_ceiling(self):
        # Otherwise a refresh to a smaller limit would briefly leave
        # memory.high above memory.max, which the kernel rejects.
        self.make_root()
        lp.ensure_group(self.root)
        names = [name for name, _ in self.writes]
        self.assertLess(names.index("memory.high"), names.index("memory.max"))

    def test_an_existing_group_keeps_the_limits_it_was_given(self):
        # Regression: `run` used to pass its own default --percent, silently
        # resetting a ceiling an earlier `setup` had established.
        self.make_root()
        lp.ensure_group(self.root, percent=5)
        tight = self.written("memory.max")
        self.writes.clear()
        _, limit, _ = lp.ensure_group(self.root)
        self.assertEqual(limit, tight)
        self.assertNotIn("memory.max", [name for name, _ in self.writes])

    def test_a_refresh_changes_the_ceiling_when_asked(self):
        self.make_root()
        lp.ensure_group(self.root, percent=70)
        _, limit, _ = lp.ensure_group(self.root, percent=25)
        self.assertEqual(limit, str(lp.limit_bytes(16 * GIB, 25)))

    def test_high_zero_switches_the_throttle_off(self):
        self.make_root()
        lp.ensure_group(self.root, high=50)
        lp.ensure_group(self.root, high=0)
        self.assertEqual(self.written("memory.high"), "max")

    def test_is_idempotent(self):
        self.make_root(procs=[101])
        first = lp.ensure_group(self.root)
        second = lp.ensure_group(self.root)
        self.assertEqual(first, second)


class CommandLine(CgroupTestCase):
    def test_a_bare_command_means_run(self):
        self.assertEqual(lp.normalize(["lake", "build"]), ["run", "lake", "build"])

    def test_a_subcommand_is_left_alone(self):
        for name in lp.SUBCOMMANDS:
            self.assertEqual(lp.normalize([name]), [name])

    def test_an_option_is_left_alone(self):
        self.assertEqual(lp.normalize(["--help"]), ["--help"])
        self.assertEqual(lp.normalize([]), [])

    def test_run_keeps_the_options_of_the_command_it_runs(self):
        args = lp.build_parser().parse_args(lp.normalize(["ls", "-la", "--percent"]))
        self.assertEqual(args.command, ["ls", "-la", "--percent"])
        self.assertIsNone(args.percent)  # not consumed by lowprio itself

    def test_run_without_a_command_is_an_error(self):
        argv = ["--root", str(self.make_root()), "run"]
        self.assertEqual(lp.main(argv), 1)

    def test_status_without_a_group_is_an_error(self):
        argv = ["--root", str(self.make_root()), "status"]
        self.assertEqual(lp.main(argv), 1)

    def test_watch_is_a_subcommand(self):
        args = lp.build_parser().parse_args(["watch", "--rate", "100", "--hold", "2"])
        self.assertEqual((args.rate, args.hold, args.stop), (100, 2, False))


class WatchdogGlue(CgroupTestCase):
    """The Python side: pid file, detection of a live daemon, start/stop."""

    def fake_process(self, pid, name, state="S (sleeping)"):
        (self.proc / str(pid)).mkdir()
        (self.proc / str(pid) / "status").write_text(f"Name:\t{name}\nState:\t{state}\n")

    def test_no_pidfile_means_not_running(self):
        self.assertIsNone(lp.watchdog_pid())

    def test_a_live_watchdog_is_recognised_by_its_pid_and_name(self):
        lp.WATCH_PIDFILE.parent.mkdir()
        lp.WATCH_PIDFILE.write_text("4242 rate=25000 hold=5\n")
        self.fake_process(4242, "lowprio-watch")
        self.assertEqual(lp.watchdog_pid(), 4242)
        self.assertEqual(lp.watchdog_settings(), "rate=25000 hold=5")

    def test_a_reused_pid_or_a_zombie_does_not_count(self):
        lp.WATCH_PIDFILE.parent.mkdir()
        lp.WATCH_PIDFILE.write_text("4242\n")
        self.fake_process(4242, "bash")
        self.assertIsNone(lp.watchdog_pid())
        lp.WATCH_PIDFILE.write_text("4243\n")
        self.fake_process(4243, "lowprio-watch", "Z (zombie)")
        self.assertIsNone(lp.watchdog_pid())

    def test_spawn_detached_returns_a_running_orphan(self):
        pid = lp.spawn_detached(["/bin/sleep", "30"])
        self.addCleanup(lambda: os.kill(pid, signal.SIGKILL))
        self.assertTrue(Path(f"/proc/{pid}").is_dir())
        self.assertNotEqual(int(Path(f"/proc/{pid}/stat").read_text().split()[3]), os.getpid())

    def test_start_records_pid_and_settings_and_stop_removes_them(self):
        lp.PROC = Path("/proc")  # the daemon is a real process here
        self.addCleanup(lp.stop_watchdog)
        pid, started = lp.start_watchdog(self.make_root(), rate=123, hold=4, dry_run=True)
        self.assertTrue(started)
        self.assertEqual(lp.watchdog_pid(), pid)
        self.assertEqual(lp.watchdog_settings(), "rate=123 hold=4 dry-run")
        self.assertEqual(lp.start_watchdog(self.root), (pid, False))  # idempotent
        self.assertEqual(lp.stop_watchdog(), pid)
        self.assertIsNone(lp.watchdog_pid())
        self.assertFalse(lp.WATCH_PIDFILE.exists())

    def test_a_missing_binary_is_an_error(self):
        self.addCleanup(setattr, lp, "WATCH_BIN", lp.WATCH_BIN)
        lp.WATCH_BIN = self.root / "nope"
        with self.assertRaises(lp.LowprioError):
            lp.start_watchdog(self.make_root())

    def test_setup_starts_the_watchdog_unless_told_not_to(self):
        calls = []
        self.addCleanup(setattr, lp, "start_watchdog", lp.start_watchdog)
        lp.start_watchdog = lambda root, *a, **k: calls.append(root) or (1, True)
        root = str(self.make_root(procs=[10]))
        lp.main(["--root", root, "setup", "--no-watchdog"])
        self.assertEqual(calls, [])
        lp.main(["--root", root, "setup"])
        self.assertEqual(calls, [Path(root)])


@unittest.skipUnless(WATCH.exists(), "lowprio-watch is not built (run make)")
class WatchdogDaemon(CgroupTestCase):
    """The C daemon, driven against a fake /proc and a fake cgroup tree.

    The counters are plain files that the test bumps while the daemon polls
    them at a fast interval. Rates are pages per second, so 1000 pages every
    5 ms is 200 000/s — far above the 1000/s threshold used here — and
    nothing at all is far below it.
    """

    INTERVAL = 0.02
    HOLD = 0.1

    def setUp(self):
        super().setUp()
        self.make_root()
        self.group = self.root / "lowprio"
        self.group.mkdir()
        (self.group / "memory.stat").write_text("workingset_refault_file 0\n")
        (self.group / "cgroup.kill").write_text("")
        (self.group / "cgroup.procs").write_text("")
        self.log = self.root / "watch.log"
        self.refaults = 0
        self.bump(0)

    group_share = 1.0  # fraction of the machine's refaults the group produces

    def bump(self, pages):
        """Advance the machine-wide and group refault counters atomically."""
        self.refaults += pages
        for file, count in ((self.proc / "vmstat", self.refaults),
                            (self.group / "memory.stat", int(self.refaults * self.group_share))):
            tmp = file.with_suffix(".tmp")
            tmp.write_text(f"nr_free_pages 1\nworkingset_refault_file {count}\n")
            tmp.replace(file)

    def run_daemon(self, ticks, pages_per_bump=1000, extra=()):
        command = [
            str(WATCH), "--root", str(self.root), "--proc", str(self.proc),
            "--log", str(self.log), "--interval", str(self.INTERVAL),
            "--hold", str(self.HOLD), "--rate", "1000", "--no-lock",
            "--max-ticks", str(ticks), *extra,
        ]
        daemon = subprocess.Popen(command)
        deadline = time.monotonic() + ticks * self.INTERVAL + 2
        while daemon.poll() is None and time.monotonic() < deadline:
            self.bump(pages_per_bump)
            time.sleep(0.005)
        daemon.wait(timeout=5)
        self.assertEqual(daemon.returncode, 0)
        return self.log.read_text()

    def test_a_calm_machine_triggers_nothing(self):
        (self.group / "cgroup.procs").write_text("10\n11\n")
        log = self.run_daemon(ticks=15, pages_per_bump=0)
        self.assertIn("started", log)
        self.assertNotIn("kill", log.split("\n", 1)[1])
        self.assertEqual((self.group / "cgroup.kill").read_text(), "")

    def test_sustained_refaults_kill_the_group(self):
        (self.group / "cgroup.procs").write_text("10\n11\n12\n")
        log = self.run_daemon(ticks=15)
        self.assertIn("killed the lowprio group (3 processes)", log)
        self.assertEqual((self.group / "cgroup.kill").read_text(), "1")

    def test_dry_run_only_logs(self):
        (self.group / "cgroup.procs").write_text("10\n")
        log = self.run_daemon(ticks=15, extra=["--dry-run"])
        self.assertIn("would kill the lowprio group (1 processes)", log)
        self.assertEqual((self.group / "cgroup.kill").read_text(), "")

    def test_an_empty_group_escalates_to_the_highest_oom_score(self):
        bystander = subprocess.Popen(["/bin/sleep", "30"])
        victim = subprocess.Popen(["/bin/sleep", "30"])
        for child in (bystander, victim):
            self.addCleanup(lambda c=child: (c.kill(), c.wait()))
        for pid, score in ((1, 999), (bystander.pid, 5), (victim.pid, 700)):
            (self.proc / str(pid)).mkdir()
            (self.proc / str(pid) / "oom_score").write_text(f"{score}\n")
            (self.proc / str(pid) / "comm").write_text("sleep\n")
        log = self.run_daemon(ticks=15)
        self.assertIn(f"killed pid {victim.pid} (sleep, oom_score 700)", log)
        self.assertEqual(victim.wait(timeout=5), -signal.SIGKILL)
        self.assertIsNone(bystander.poll())

    def test_a_group_that_is_not_the_culprit_is_spared(self):
        (self.group / "cgroup.procs").write_text("10\n")
        (self.proc / "77").mkdir()
        (self.proc / "77" / "oom_score").write_text("900\n")
        (self.proc / "77" / "comm").write_text("hog\n")
        self.group_share = 0.1  # below the quarter that pins the blame on it
        log = self.run_daemon(ticks=15, extra=["--dry-run"])
        self.assertIn("would kill pid 77 (hog, oom_score 900)", log)
        self.assertIn("only", log)
        self.assertNotIn("would kill the lowprio group", log)

    def test_no_escalate_leaves_other_processes_alone(self):
        (self.proc / "77").mkdir()
        (self.proc / "77" / "oom_score").write_text("900\n")
        log = self.run_daemon(ticks=15, extra=["--no-escalate"])
        self.assertIn("escalation is off", log)
        self.assertNotIn("killed pid", log)

    def test_kills_are_spaced_by_the_hold_time(self):
        (self.group / "cgroup.procs").write_text("10\n")
        log = self.run_daemon(ticks=40, extra=["--dry-run"])  # 0.8 s of thrash
        kills = log.count("would kill")
        # one kill per hold (0.1 s) plus a hold of quiet after each: ≤ 4
        self.assertGreaterEqual(kills, 2)
        self.assertLessEqual(kills, 4)



class SchedulerTests(CgroupTestCase):
    """The scheduler, driven tick by tick against the fake tree with real
    child processes. `schedule`/`cancel` go through the CLI; the daemon and
    the watchdog are stubbed out so nothing escapes the test."""

    def setUp(self):
        super().setUp()
        self.make_root(procs=[10])
        for name in ("start_watchdog", "ensure_scheduler"):
            self.addCleanup(setattr, lp, name, getattr(lp, name))
        lp.start_watchdog = lambda *a, **k: (0, False)
        lp.ensure_scheduler = lambda root: (0, False)
        # In the fake tree a cgroup directory holds real files.
        self.addCleanup(setattr, lp.Scheduler, "remove_cgroup", lp.Scheduler.remove_cgroup)
        lp.Scheduler.remove_cgroup = staticmethod(lambda cg: shutil.rmtree(cg, ignore_errors=True))
        self.out = self.root / "out"
        self.sched = None
        self.addCleanup(self.stop_everything)

    def stop_everything(self):
        if self.sched and self.sched.running:
            self.sched.stop_running()

    def schedule(self, name, script, preemptable=False):
        argv = ["--root", str(self.root), "schedule"]
        if preemptable:
            argv.append("--preemptable")
        with contextlib.redirect_stdout(io.StringIO()):
            code = lp.main(argv + [name, "sh", "-c", script])
        self.assertEqual(code, 0)

    def scheduler(self):
        if self.sched is None:
            self.sched = lp.Scheduler(self.root)
        return self.sched

    def run_until_idle(self, timeout=10):
        sched = self.scheduler()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sched.tick()
            if sched.idle():
                return sched
            time.sleep(0.02)
        self.fail("scheduler did not go idle")

    def run_until_running(self, name, timeout=5):
        sched = self.scheduler()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            sched.tick()
            if sched.running and sched.running["name"] == name:
                return sched
            time.sleep(0.02)
        self.fail(f"{name} never ran")

    def wait_for_output(self, text, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.out.exists() and text in self.out.read_text():
                return
            time.sleep(0.02)
        self.fail(f"{text!r} never appeared in {self.out.read_text() if self.out.exists() else ''!r}")

    def results(self):
        return [(t["name"], t["state"], t["exit"]) for t in self.scheduler().done]

    # -- basics ------------------------------------------------------------ #
    def test_runs_tasks_one_after_the_other_in_arrival_order(self):
        for name in ("a", "b", "c"):
            self.schedule(name, f"echo start-{name} >> {self.out}; sleep 0.15; echo end-{name} >> {self.out}")
        self.run_until_idle()
        self.assertEqual(self.out.read_text().split(),
                         ["start-a", "end-a", "start-b", "end-b", "start-c", "end-c"])
        self.assertEqual(self.results(), [("a", "done", 0), ("b", "done", 0), ("c", "done", 0)])

    def test_records_exit_status_and_output(self):
        self.schedule("bad", "echo oops >&2; exit 3")
        self.run_until_idle()
        self.assertEqual(self.results(), [("bad", "failed", 3)])
        self.assertIn("oops", (lp.TASK_LOG_DIR / "bad.log").read_text())
        self.assertEqual(self.sched.done[0]["note"], "exit status 3")

    def test_runs_in_the_directory_and_environment_of_the_caller(self):
        workdir = self.root / "work"
        workdir.mkdir()
        cwd = os.getcwd()
        os.chdir(workdir)
        self.addCleanup(os.chdir, cwd)
        os.environ["LOWPRIO_TEST_MARK"] = "present"
        self.addCleanup(os.environ.pop, "LOWPRIO_TEST_MARK")
        self.schedule("env", f"echo $LOWPRIO_TEST_MARK $PWD > {self.out}")
        self.run_until_idle()
        self.assertEqual(self.out.read_text().split(), ["present", str(workdir.resolve())])

    def test_tasks_run_in_a_child_cgroup_of_the_group(self):
        self.schedule("cg", f"cat /proc/self/cgroup > /dev/null; sleep 0.3")
        self.run_until_running("cg")
        procs = self.root / "lowprio" / "task-cg" / "cgroup.procs"
        deadline = time.monotonic() + 5
        while not procs.exists() and time.monotonic() < deadline:
            time.sleep(0.02)  # the child writes it right before exec
        self.assertEqual(procs.read_text().split(), [str(self.sched.pid)])
        self.run_until_idle()
        self.assertFalse(procs.parent.exists())

    def test_duplicate_names_are_refused_while_active(self):
        self.schedule("dup", "sleep 0.3")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = lp.main(["--root", str(self.root), "schedule", "dup", "true"])
        self.assertEqual(code, 1)
        self.run_until_idle()
        self.schedule("dup", "true")  # fine once the first has finished
        self.run_until_idle()
        self.assertEqual([r[0] for r in self.results()], ["dup", "dup"])

    def test_a_bad_name_or_missing_command_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lp.main(["--root", str(self.root), "schedule", "a/b", "true"]), 1)
            self.assertEqual(lp.main(["--root", str(self.root), "schedule", "ok"]), 1)

    # -- preemption -------------------------------------------------------- #
    def test_a_normal_task_preempts_a_preemptable_one_which_restarts_after(self):
        self.schedule("slow", f"echo slow-start >> {self.out}; sleep 5", preemptable=True)
        self.run_until_running("slow")
        self.wait_for_output("slow-start")
        first_pid = self.sched.pid
        self.schedule("urgent", f"echo urgent >> {self.out}")
        self.run_until_running("urgent")
        with self.assertRaises(ProcessLookupError):
            os.kill(first_pid, 0)  # the preempted process is gone, not lingering
        self.assertEqual([t["name"] for t in self.sched.queue], ["slow"])
        self.assertEqual(self.sched.queue[0]["note"], "preempted by urgent")
        self.run_until_running("slow")
        self.wait_for_output("urgent\nslow-start")
        self.assertEqual(self.sched.running["restarts"], 1)
        self.sched.cancel("slow")
        self.assertEqual(self.results()[0], ("urgent", "done", 0))

    def test_normal_tasks_go_before_queued_preemptable_ones(self):
        self.schedule("low", f"echo low >> {self.out}", preemptable=True)
        self.schedule("high", f"echo high >> {self.out}")
        self.run_until_idle()
        self.assertEqual(self.out.read_text().split(), ["high", "low"])

    def test_a_preemptable_task_is_left_alone_by_another_preemptable_one(self):
        self.schedule("p1", "sleep 0.3", preemptable=True)
        self.run_until_running("p1")
        self.schedule("p2", "true", preemptable=True)
        self.run_until_idle()
        self.assertEqual([r[0] for r in self.results()], ["p1", "p2"])
        self.assertEqual(self.sched.done[0]["restarts"], 0)

    def retag(self, name, preemptable):
        flag = "--preemptable" if preemptable else "--no-preemptable"
        with contextlib.redirect_stdout(io.StringIO()):
            code = lp.main(["--root", str(self.root), "retag", name, flag])
        self.assertEqual(code, 0)

    def test_a_running_task_marked_preemptable_is_preempted(self):
        self.schedule("slow", f"echo slow-start >> {self.out}; sleep 5")
        self.run_until_running("slow")
        self.schedule("urgent", f"echo urgent >> {self.out}")
        self.sched.tick()
        self.assertEqual(self.sched.running["name"], "slow")  # not yet preemptable
        self.retag("slow", True)
        self.run_until_running("urgent")
        self.assertEqual(self.sched.queue[0]["note"], "preempted by urgent")
        self.assertTrue(self.sched.queue[0]["preemptable"])
        self.run_until_running("slow")
        self.sched.cancel("slow")

    def test_a_running_task_no_longer_preemptable_is_left_alone(self):
        self.schedule("slow", "sleep 0.3", preemptable=True)
        self.run_until_running("slow")
        self.retag("slow", False)
        self.schedule("urgent", "true")
        self.run_until_idle()
        self.assertEqual([r[0] for r in self.results()], ["slow", "urgent"])
        self.assertEqual(self.sched.done[0]["restarts"], 0)

    def test_retagging_queued_tasks_changes_their_order(self):
        self.schedule("a", f"echo a >> {self.out}")
        self.schedule("b", f"echo b >> {self.out}", preemptable=True)
        self.retag("a", True)
        self.retag("b", False)
        self.run_until_idle()
        self.assertEqual(self.out.read_text().split(), ["b", "a"])

    def test_retag_of_an_unknown_task_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lp.main(["--root", str(self.root), "retag", "ghost", "--preemptable"]), 1)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            lp.main(["--root", str(self.root), "retag", "ghost"])  # a mark is required

    # -- pause ------------------------------------------------------------- #
    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(lp.main(["--root", str(self.root), *argv]), 0)
        return out.getvalue()

    def tick_for(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.scheduler().tick()
            time.sleep(0.02)

    def test_pause_stops_a_preemptable_task_and_resume_restarts_it(self):
        self.schedule("slow", f"echo slow-start >> {self.out}; sleep 5", preemptable=True)
        self.run_until_running("slow")
        self.wait_for_output("slow-start")
        pid = self.sched.pid
        self.assertIn("stopping slow", self.cli("pause"))
        self.tick_for(0.2)
        self.assertIsNone(self.sched.running)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.sched.queue[0]["note"], "stopped by pause")
        self.cli("resume")
        self.run_until_running("slow")
        self.assertEqual(self.sched.running["restarts"], 1)
        self.sched.cancel("slow")

    def test_pause_lets_a_normal_task_finish_but_starts_nothing_new(self):
        self.schedule("first", f"sleep 0.3; echo first >> {self.out}")
        self.schedule("second", f"echo second >> {self.out}")
        self.schedule("low", f"echo low >> {self.out}", preemptable=True)
        self.run_until_running("first")
        self.assertIn("first keeps running", self.cli("pause"))
        self.schedule("late", f"echo late >> {self.out}")
        self.tick_for(0.6)
        self.assertEqual(self.out.read_text().split(), ["first"])
        self.assertEqual([t["name"] for t in self.sched.queue], ["second", "low", "late"])
        self.assertIn("paused:", self.cli("queue"))
        self.cli("resume")
        self.run_until_idle()
        self.assertEqual(self.out.read_text().split(), ["first", "second", "late", "low"])
        self.assertNotIn("paused:", self.cli("queue"))

    def test_pause_and_resume_are_idempotent(self):
        self.assertEqual(self.cli("resume"), "the queue is not paused\n")
        self.assertEqual(self.cli("pause"), "paused\n")
        self.assertIn("already paused", self.cli("pause"))
        self.assertEqual(self.cli("resume"), "resumed\n")

    # -- cancel ------------------------------------------------------------ #
    def test_cancel_drops_a_queued_task_and_kills_a_running_one(self):
        self.schedule("runner", "sleep 5")
        self.schedule("waiter", "true")
        self.run_until_running("runner")
        pid = self.sched.pid
        for name in ("waiter", "runner"):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(lp.main(["--root", str(self.root), "cancel", name]), 0)
        self.run_until_idle()
        self.assertEqual(self.results(), [("waiter", "cancelled", None), ("runner", "cancelled", None)])
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_cancel_of_an_unknown_task_is_an_error(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lp.main(["--root", str(self.root), "cancel", "ghost"]), 1)

    # -- kills from outside ------------------------------------------------ #
    def killed_by(self, cause):
        """Kill the running task the way `cause` would, then let the scheduler notice."""
        if cause == "watchdog":
            with open(lp.WATCH_LOG, "a") as log:
                log.write("2026-09-10T17:00:00Z killed the lowprio group (3 processes): 90000 refaults/s\n")
        elif cause == "cap":
            events = self.root / "lowprio" / "memory.events"
            kills = int(events.read_text().split()[-1]) + 1 if events.exists() else 1
            events.write_text(f"low 0\nhigh 0\nmax 9\noom 0\noom_kill 0\noom_group_kill {kills}\n")
        pid = self.sched.pid
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        # Not `while running`: with no retry pause the task restarts in the same tick.
        while self.sched.pid == pid and time.monotonic() < deadline:
            self.sched.tick()
            time.sleep(0.02)

    def test_a_task_killed_by_the_watchdog_is_retried_after_a_pause(self):
        self.addCleanup(setattr, lp, "RETRY_AFTER", lp.RETRY_AFTER)
        lp.RETRY_AFTER = 0.3
        self.schedule("victim", f"echo run >> {self.out}; sleep 5")
        self.run_until_running("victim")
        self.wait_for_output("run")
        self.killed_by("watchdog")
        task = self.sched.queue[0]
        self.assertEqual(task["name"], "victim")
        self.assertIn("killed by the watchdog (1 of 3)", task["note"])
        self.sched.tick()
        self.assertIsNone(self.sched.running)  # still pausing
        self.run_until_running("victim")
        self.assertGreaterEqual(time.time(), task["not_before"])
        self.assertIn("retrying", (lp.TASK_LOG_DIR / "victim.log").read_text())

    def test_repeated_watchdog_kills_make_the_scheduler_give_up(self):
        self.addCleanup(setattr, lp, "RETRY_AFTER", lp.RETRY_AFTER)
        lp.RETRY_AFTER = 0
        self.schedule("victim", "sleep 5")
        for _ in range(3):
            self.run_until_running("victim")
            self.killed_by("watchdog")
        self.assertEqual(self.results(), [("victim", "failed", -9)])
        note = self.sched.done[0]["note"]
        self.assertEqual(note, "killed by the watchdog 3 times; giving up")
        self.assertIn("giving up", (lp.TASK_LOG_DIR / "victim.log").read_text())
        self.assertTrue(self.sched.idle())

    def test_a_memory_cap_kill_is_attributed_to_the_cap(self):
        self.addCleanup(setattr, lp, "RETRY_AFTER", lp.RETRY_AFTER)
        lp.RETRY_AFTER = 5  # keep it in the queue where we can look at it
        self.schedule("fat", "sleep 5")
        self.run_until_running("fat")
        self.killed_by("cap")
        self.assertIn("killed by the memory cap (1 of 3)", self.sched.queue[0]["note"])
        self.sched.cancel("fat")

    def test_a_kill_from_anywhere_else_is_final(self):
        self.schedule("shot", "sleep 5")
        self.run_until_running("shot")
        self.killed_by("someone")
        self.assertEqual(self.results(), [("shot", "killed", -9)])
        self.assertEqual(self.sched.done[0]["note"], "killed by signal 9")

    # -- recovery and the read side ---------------------------------------- #
    def test_a_new_scheduler_requeues_what_the_old_one_was_running(self):
        self.schedule("orphan", f"echo run >> {self.out}; sleep 5")
        self.run_until_running("orphan")
        old_pid = self.sched.pid
        self.sched.save()
        self.sched = lp.Scheduler(self.root)  # as after a crash or restart
        os.waitpid(old_pid, 0)  # the new one killed it; reap it ourselves
        self.assertEqual([t["name"] for t in self.sched.queue], ["orphan"])
        self.assertEqual(self.sched.queue[0]["note"], "restarted after the scheduler stopped")
        self.run_until_running("orphan")
        self.sched.cancel("orphan")

    def test_waitfor_reports_the_result_and_exit_status(self):
        self.schedule("ok", "true")
        self.schedule("bad", "exit 4")
        self.run_until_idle()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(lp.main(["--root", str(self.root), "waitfor", "ok"]), 0)
            self.assertEqual(lp.main(["--root", str(self.root), "waitfor", "ok", "bad"]), 4)
            self.assertEqual(lp.main(["--root", str(self.root), "waitfor"]), 0)  # nothing pending
        self.assertIn("bad: failed (exit status 4)", out.getvalue())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(lp.main(["--root", str(self.root), "waitfor", "ghost"]), 1)

    def test_queue_lists_running_queued_and_recent(self):
        self.schedule("first", "sleep 0.5")
        self.schedule("second", "true", preemptable=True)
        self.run_until_running("first")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(lp.main(["--root", str(self.root), "queue"]), 0)
        text = out.getvalue()
        self.assertIn("first            running", text)
        self.assertIn("1. second           queued", text)
        self.assertIn("preemptable", text)
        self.run_until_idle()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lp.main(["--root", str(self.root), "queue"])
        self.assertIn("recent:", out.getvalue())
        self.assertIn("second           done", out.getvalue())


if __name__ == "__main__":
    unittest.main()
