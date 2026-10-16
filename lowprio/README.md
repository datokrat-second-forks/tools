# lowprio — cap the memory a group of unimportant processes may use

A memory-hungry but unimportant job — a `lake build`, a batch script — can
freeze a machine long before anything is OOM-killed: memory runs out, reclaim
thrashes, and everything stalls while nothing dies. `lowprio` runs such jobs
inside one cgroup v2 group with a hard `memory.max` ceiling, by default 70% of
what the machine or container is allowed. Everything started this way shares a
single budget, so three concurrent builds together cannot cross it. When the
group does cross it the kernel kills all of it at once, in milliseconds, and
nothing outside the group is affected.

That kill only happens when the kernel has nothing left to reclaim, and a
build whose memory is mostly memory-mapped files always leaves it something:
the group can sit at its ceiling for hours, re-reading the same pages from
disk, with the whole machine stalled behind that disk. A small watchdog
daemon, `lowprio-watch`, closes this loophole from user space by watching the
kernel's refault counter and killing the group when the rate stays high. It is
started automatically; see **The watchdog** below.

Two heavy jobs at once are worse than two in a row, so `lowprio schedule`
queues commands for a scheduler that runs them one at a time inside the
group, and `lowprio waitfor` blocks until they are done. A task marked
preemptable is killed and requeued whenever a normal task arrives. See
**The scheduler** below.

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

### `lowprio watch [--rate N] [--hold S] [--dry-run] [--stop]`

Start the thrash watchdog if it is not running, restart it with new settings
if any are given, or stop it. `run` and `setup` start it with the defaults
whenever it is missing (pass `--no-watchdog` to skip that), so this is only
needed to tune or inspect it.

- `--rate N` — refaulted pages per second that count as thrashing. Default
  25000, about 100 MB/s of re-reads.
- `--hold S` — how many seconds the rate must persist before the group is
  killed. Default 5.
- `--dry-run` — only log what would have been killed.

`lowprio status` shows whether it is running and its last kills; the full log
is in `/var/log/lowprio-watch.log`.

### `lowprio schedule [--preemptable] NAME <cmd>...`

Queue a command and return at once. The scheduler runs queued tasks one after
the other inside the capped group, each in the directory and with the
environment of the shell that scheduled it, and writes its output to
`/var/log/lowprio/NAME.log`. Names may contain letters, digits, `.`, `_` and
`-`, and must be unique among the tasks that are queued or running.

```
$ lowprio schedule mathlib lake build Mathlib
scheduled task mathlib: lake build Mathlib
0 task(s) ahead of it; log: /var/log/lowprio/mathlib.log; wait with: lowprio waitfor mathlib
$ lowprio schedule --preemptable nightly lake build --no-cache
```

`--preemptable` marks a task the scheduler may kill and restart at its own
discretion. It does so whenever a normal task is waiting: the preemptable task
is killed, the normal task runs, and the preemptable task starts again from
scratch afterwards (an incremental build loses little). Normal tasks also
overtake preemptable ones that are still queued. Use it for long, low-urgency
work that must not hold up anything else.

### `lowprio retag NAME --preemptable|--no-preemptable`

Add or remove the `--preemptable` mark of a task that is queued or running.
The change takes effect on the scheduler's next round: a running task that
becomes preemptable is preempted at once if a normal task is waiting, and a
queued task that loses the mark moves ahead of the preemptable ones.

```
$ lowprio retag nightly --no-preemptable
marking nightly as not preemptable
```

### `lowprio pause`, `lowprio resume`

`pause` holds the queue, for instance to free the machine for interactive
work. No queued task starts, including tasks scheduled while paused. A
running preemptable task is stopped and requeued with the note `stopped by
pause`, so it starts again from scratch after `resume`. A running normal task
is left to finish. `queue` shows the pause, and `waitfor` says once that it is
waiting on a paused queue. The pause lasts until `resume`, also across
scheduler restarts, but not across a reboot.

```
$ lowprio pause
paused; stopping nightly, which restarts on resume
$ lowprio resume
resumed
```

### `lowprio waitfor [-f] [NAME...]`

Block until the named tasks have finished, or until the whole queue is empty
when no name is given. Prints each task's outcome and exits with the worst
exit status among them (cancelled or killed tasks count as failures). `-f`
prints the task's log as it grows while waiting, for a single task.

### `lowprio queue [--recent N]`

Show the scheduler, the running task, the queue and the last `N` finished
tasks, with when they ran, how long, and any note such as `preempted by
urgent` or `killed by the watchdog 3 times; giving up`.

```
$ lowprio queue
scheduler: running (pid 3562889)
running:
      urgent           running   since 10:39:12 (1 s)  lake build Foo
queued:
   1. slow             queued    scheduled 10:39:09  lake build Mathlib  [preemptable, restarted 1x, preempted by urgent]
recent:
      lint             done      10:31:02 - 10:35:40 (4 min)  lake exe lint
```

### `lowprio cancel NAME`

Drop a queued task, or kill a running one. A cancelled task is not restarted.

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
is also when the process migration happens. The watchdog is a process and
vanishes with a reboot too; `run` restarts it the same way.

## The watchdog

**Why `memory.max` alone is not enough.** The kernel invokes the OOM killer
only when reclaim fails to make progress. Anonymous memory — a process's heap —
cannot be reclaimed without swap, so a heap-hungry job at its ceiling dies at
once. File-backed memory can always be reclaimed: the kernel drops the page
and reads it back from disk when it is next touched. Lean loads every `.olean`
it imports by memory-mapping it, so a `lake build` at its ceiling is mostly
file-backed, and reclaim "succeeds" forever: the group evicts and re-reads the
same pages in a loop, the disk saturates, and everything on the machine that
needs the disk stalls behind it — including the VM's own init, which is what
makes a container VM unreachable from outside. Observed on this box before the
watchdog existed: the group had hit its ceiling 8.2 million times without a
single OOM kill, scanning 9 billion pages to free 300 million, and had read
1.1 TiB back from disk.

**The signal.** The kernel counts every such re-read as a *refault* — a page
faulted back in after having been evicted — in `workingset_refault_file`, both
machine-wide in `/proc/vmstat` and per group in `memory.stat`. A cold start
reads files for the first time and does not count; only thrash does. At idle
this machine shows a few hundred to a few thousand refaults per second; a
miniature thrash (a 32 MiB group cycling through a 128 MiB file at 200 MB/s)
shows 51 000; a real one at disk speed is several hundred thousand. The
watchdog polls the machine-wide counter once a second and acts when the rate
has stayed above `--rate` for `--hold` seconds.

**The action.** If the lowprio group produces at least a quarter of the
refaults, it is killed as a whole via `cgroup.kill`; a build at its own
ceiling produces nearly all of them. If the group is empty, or its members are
merely being squeezed by pressure from elsewhere, the thrash is coming from
something that was not started through `lowprio`, and the watchdog kills the
single process the kernel's own OOM killer would have chosen — the one with
the highest `oom_score` — because a killed session is recoverable and a
frozen VM is not. Pass `--no-escalate` to the binary to turn
that second step off. After each kill it waits another `--hold` before it will
act again.

**Why it keeps working when nothing else does.** The daemon is a static C
binary (`watch.c`) that locks itself into RAM with `mlockall`, raises its
scheduling priority, sets its own `oom_score_adj` to −1000, and touches only
procfs and cgroupfs while running, so a saturated disk cannot stall it. The
last two need `CAP_SYS_NICE` and `CAP_SYS_RESOURCE`; in a container without
them the log shows a warning at start-up and the daemon carries on, which is
fine — at one megabyte resident it is the last thing the kernel would pick.
It is started with a double fork so it belongs to init, not to the build that
`lowprio run` goes on to exec.

## The scheduler

**One at a time.** `schedule` writes the request — command, working
directory, environment, flags — into a spool directory and starts the
scheduler daemon if none is running. The daemon absorbs the spool, runs the
first eligible task, reaps it, records the outcome in a state file that
`queue` and `waitfor` read, and exits when the queue is empty. It restarts on
the next `schedule`, which also means an edited `lowprio` script takes
effect as soon as the queue has drained once.

**A cgroup per task.** Each task runs in a child cgroup `lowprio/task-NAME`.
The memory cap of the parent applies to it as before; what the child adds is
a clean way to kill exactly this task's process tree with `cgroup.kill`,
without touching the other members of the group. The cgroup is removed when
the task ends. The daemon itself lives in `main`, so a group kill by the cap
or the watchdog cannot take it down.

**Preemption.** Before each round the daemon checks whether a normal task is
waiting while a preemptable one runs. If so it kills the running task, waits
for it to be gone, and puts it back in the queue at its original position
with the note `preempted by NAME`. Normal tasks are dispatched before
preemptable ones regardless of arrival order; among tasks of the same kind
the order is first come, first served. While the queue is paused, the
daemon dispatches nothing and treats a running preemptable task as preempted
by the pause. It keeps running, so that it notices `resume` at once.

**Killed from outside.** A task can also die by a signal the scheduler did not
send. The daemon tells three cases apart. If the watchdog's log gained a kill
entry while the task ran, or the group's `memory.events` gained an OOM kill,
the task was a casualty of thrash or of the cap; that may have been bad luck
(another job in the group, pressure from elsewhere), so the task is requeued
with a note and retried after a minute. After three such kills the scheduler
gives up: the task is marked failed with `killed by the watchdog 3 times;
giving up`, the note is written to the task's log, and `waitfor` reports it.
Any other signal — `lowprio kill`, a manual `kill` — is recorded as `killed`
and not retried.

**After a crash or reboot.** The state file survives the daemon. A new daemon
finds the task the old one was running, kills whatever is left of it, and
requeues it with the note `restarted after the scheduler stopped`. Queued
tasks are kept.

## Install

```sh
./install.sh    # builds lowprio-watch, appends this directory to PATH in ~/.bashrc
```

Requires Python 3 (stdlib only), a C compiler with a static libc for the
watchdog (`make lowprio-watch`), and the privileges to write under
`/sys/fs/cgroup` — root, or a delegated subtree you own.

## Tests

```sh
python3 test_lowprio.py
```

The tests build a fake cgroup tree in a temporary directory and stub the one
kernel behaviour a plain file cannot model (writing a pid to `cgroup.procs`
removes it from the cgroup it came from), so they never touch the real
`/sys/fs/cgroup` and need no privileges. The watchdog is tested as a black
box against a fake `/proc` whose counters the test bumps while the daemon
polls them; its kills land on `sleep` processes the test started itself. The
scheduler is driven tick by tick in-process, with real `sh` children in the
fake tree, and the watchdog's kills are simulated by appending to its log.
