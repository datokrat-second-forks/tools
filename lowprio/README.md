# lowprio — cap the memory a group of unimportant processes may use

A memory-hungry but unimportant job — a `lake build`, a batch script — can
freeze a machine long before anything is OOM-killed: memory runs out, reclaim
thrashes, and everything stalls while nothing dies. `lowprio` runs such jobs
inside one cgroup v2 group with a hard `memory.max` ceiling, by default 70% of
what the machine or container is allowed. Everything started this way shares a
single budget, so three concurrent builds together cannot cross it. When the
group does cross it the kernel kills all of it at once, in milliseconds, and
nothing outside the group is affected.

Needs Linux with cgroup v2 and the memory controller delegated to you.

## Commands

### `lowprio run <cmd>...`, or just `lowprio <cmd>...`

Run a command inside the capped group. Child processes inherit the group, so
one invocation covers a whole build tree.

```
$ lowprio lake build Mathlib
$ lowprio run --percent 50 -- python3 hungry.py
```

A bare first word that is not a subcommand is taken as the command to run;
use the explicit `run` when the program shares a subcommand's name.

The group is created on demand, so there is nothing to set up first and
nothing to re-run after a reboot.

### `lowprio setup [--percent N] [--high N] [--cpu-weight N]`

Create the group, or change the limits of an existing one. `run` accepts the
same options and applies them the same way.

- `--percent N` — the hard ceiling, as a percentage of total memory. Crossing
  it kills the group.
- `--high N` — additionally throttle at N percent, `0` to switch it off; see
  **How it works**.
- `--cpu-weight N` — CPU weight of the group, 100 being normal, so the jobs
  also yield CPU to everything else.

Only the limits you actually pass are written, so a plain `lowprio <cmd>`
never resets a ceiling an earlier `setup` established. A group created without
any of them gets 70% / no throttle / weight 50.

### `lowprio status`

The ceiling, current and peak usage, kill and stall counts, and every process
in the group with its RSS.

```
$ lowprio status
limit:    11468 MiB of 16384 MiB
in use:   304 MiB (2% of the limit)
peak:     304 MiB
events:   0 kill(s), 0 group kill(s), 0 throttle stall(s)
members:  1
   2301475    309 MiB  python3
```

### `lowprio kill`

Kill every process in the group at once, via `cgroup.kill`.

## How it works

**Why `memory.high` is off by default.** cgroup v2 offers two ceilings.
`memory.high` throttles: the group is stalled until reclaim frees pages.
`memory.max` kills. `memory.high` looks like the friendlier choice, and on a
machine without swap it is a trap — anonymous memory cannot be reclaimed
without somewhere to put it, so a runaway process stalls at `memory.high`
forever and never reaches `memory.max`. Measured on such a box: the group sat
at the limit with `pgscan 3314 / pgsteal 1`, making no progress and never
dying, which is exactly the freeze the tool exists to prevent. With
`memory.max` alone the same process was killed in 0.26 s. `--high` is there
for machines that do have swap, and warns when they do not.

**Why processes get moved into a `main` cgroup.** cgroup v2 enforces a
no-internal-process rule: a cgroup may either contain processes or distribute
resources to child cgroups, never both — a loose process and a whole child
cgroup are not comparable, so a controller could not weigh them against each
other. The real root cgroup is exempt, but a container usually runs in a
cgroup namespace where the *visible* root is an ordinary cgroup wearing a `/`
costume. (You can tell: `cgroup.type`, `cgroup.freeze` and `memory.max` are
marked `CFTYPE_NOT_ON_ROOT` in the kernel and never exist on the true root, so
if you can see them, you are not at it.) Enabling a controller there therefore
fails with `EBUSY` while processes are still resident. `lowprio` moves them
into a `main` child, leaving the visible root a pure distributor with two
leaves, `main` (unlimited) and `lowprio` (capped). Migration sends no signals:
nothing is stopped, killed or restarted.

The rule is symmetric, so once this is done the arrangement protects itself —
moving a process back into the visible root fails with `EBUSY` too.

**Persistence.** Cgroups are in-kernel state with no on-disk form, so the
group is gone after a reboot. `run` recreates it whenever it is missing, which
is also when the process migration happens.

## Install

```sh
./install.sh    # appends this directory to PATH in ~/.bashrc
```

Requires Python 3 (stdlib only) and the privileges to write under
`/sys/fs/cgroup` — root, or a delegated subtree you own.

## Tests

```sh
python3 test_lowprio.py
```

The tests build a fake cgroup tree in a temporary directory and stub the one
kernel behaviour a plain file cannot model (writing a pid to `cgroup.procs`
removes it from the cgroup it came from), so they never touch the real
`/sys/fs/cgroup` and need no privileges.
