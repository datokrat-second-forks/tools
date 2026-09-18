# cimgr — helpers for complex Lean 4 CI tasks

`cimgr` collects facts you need when working on Lean 4 CI, straight from the
GitHub API — no local clones of the involved repositories required.

## Commands

### `cimgr stats lean4 [commit] [--json]`

Given a commit of [leanprover/lean4](https://github.com/leanprover/lean4)
(hash or any ref; defaults to the HEAD of the Git repository in the current
directory, which is assumed to be a lean4 checkout), reports:

- **merge base** with `master`, plus how far the commit is ahead/behind;
- **nightly**: the most recent nightly release the commit is based on, i.e.
  the newest `nightly-YYYY-MM-DD` tag of
  [leanprover/lean4-nightly](https://github.com/leanprover/lean4-nightly)
  whose commit is an ancestor of the merge base;
- **nightly w/ downstream**: the most recent such nightly whose toolchain went
  green in [leanprover/downstream-lean4](https://github.com/leanprover/downstream-lean4),
  with the head of the corresponding `green-nightly-YYYY-MM-DD` branch. That
  is the downstream revision the commit corresponds to: downstream's `green`
  branch pointed there while lean4's `downstream-green` pointed at that
  nightly, and it stays frozen after both have moved on. If the commit belongs
  to an open lean4 PR that has an adaptation branch (`adaptation-<PR>`) in
  downstream-lean4, that branch's head is reported too.

```
$ cimgr stats lean4 a54dcb99ae99
commit:                a54dcb99ae99  test: Robin's verified algorithm (2026-09-17)
merge base:            e12fac8c6894  (8 ahead, 10 behind master)
nightly:               nightly-2026-09-17  e12fac8c6894
nightly w/ downstream: nightly-2026-09-17  e12fac8c6894  (same)
  downstream-lean4: green-nightly-2026-09-17  71641eca1f87
  adaptation branch: adaptation-15210  00e5f728250b  (PR #15210)
```

`--json` emits the same data as a JSON object for scripting.

## How it works

Nightly tags in `lean4-nightly` point at the very commit objects of
`leanprover/lean4`, so everything reduces to GitHub `compare` calls against
that one repo: `master...<commit>` yields the merge base, and a tag is "based
on" when comparing shows it zero commits ahead of the merge base. The nightly
search walks tag dates backward from the merge base's commit date (skipping
days without a release), then forward again to catch later nightlies that
re-tag the same history.

For downstream-lean4, the `green-nightly-YYYY-MM-DD` branches do the work.
Its `master` follows the nightlies; whenever a `master` commit with toolchain
`nightly-D` passes CI, downstream's CI moves `green-nightly-D` and `green` to
it and lean4's `downstream-green` to the commit of `nightly-D`. Once the
toolchain moves past `D`, `green-nightly-D` no longer changes. Adaptation
branches start from `green` and get `green` merged in once the lean4 PR
contains `downstream-green`, so `green-nightly-D` is the state an adaptation
branch for a PR based on `nightly-D` was (or would have been) synced to. Open
PRs containing the commit are found through the search API, since the
commits-to-pulls endpoint ignores PRs whose head branch lives in a fork.

## Install

```sh
./install.sh    # appends this directory to PATH in ~/.bashrc
```

Requires Python 3 (stdlib only). Unauthenticated GitHub API access allows 60
requests/hour — a single `stats` run needs roughly ten — so set
`GITHUB_TOKEN` (or `GH_TOKEN`) for frequent use.

## Tests

```sh
python3 test_cimgr.py
```

The tests stub the GitHub client with a small fake history, so they run
offline.
