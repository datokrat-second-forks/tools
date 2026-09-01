#!/usr/bin/env python3
"""Tests for lowprio. Stdlib unittest only — no third-party packages.

    python3 test_lowprio.py      # or: python3 -m unittest -v

The tests never touch the real /sys/fs/cgroup. Each one builds a fake cgroup
tree in a temporary directory and swaps `lowprio.write` for an emulator that
models the one kernel behaviour a plain file cannot: writing a pid to a
cgroup's `cgroup.procs` *removes* it from the cgroup it came from.
"""

import importlib.machinery
import importlib.util
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "lowprio"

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


if __name__ == "__main__":
    unittest.main()
