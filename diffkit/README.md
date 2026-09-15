# diffkit — structured Git diffs you can filter and render

Three small, composable CLI tools for turning a Git diff into something you can
machine-filter before reading it:

```
structured-diff main feature \
  | filter-diff --exclude "lorem ipsum" \
  | render-diff out.html
```

- **`structured-diff`** runs `git diff` and emits it as one JSON document.
- **`filter-diff`** selects files by path and keeps or removes changed lines
  by pattern. It removes empty hunks and files after line filters.
- **`render-diff`** renders that JSON into a self-contained, unified-view HTML
  page.

The motivating case: two branches differ mostly by the same trivial insertion
(say `lorem ipsum`, with assorted leading/trailing whitespace), and you only
want to see the *interesting* changes. Exclude the noise in the middle and
render the rest.

They're self-contained Python 3.11+ scripts — no third-party packages. The
three scripts share `_diffcommon.py` (the JSON schema and the `git diff`
parser); each resolves its own real directory to import it, so symlinking the
scripts onto your `PATH` works fine.

## Install

Run the bundled script, which adds this directory to your `PATH` via `~/.bashrc`
(idempotent — it won't add a duplicate line if already present). Because all
three tools live here, that exposes them all at once:

```sh
./install.sh
source ~/.bashrc   # or open a new shell
```

Or symlink the scripts onto your `PATH` yourself:

```sh
# from the repo root
for t in structured-diff filter-diff render-diff; do
  ln -s "$PWD/diffkit/$t" ~/.local/bin/$t
done
```

Requirement: `git` (only `structured-diff` shells out to it).

## `structured-diff`

```
structured-diff [-C DIR] [-U N] [--no-renames] [--pretty] [REVS...]
```

Everything after the options is passed straight through to `git diff`, so the
full revision/pathspec surface is available:

```sh
structured-diff main feature          # diff main..feature
structured-diff main..feature         # range form
structured-diff --cached              # staged changes
structured-diff -C ~/proj HEAD~3 HEAD -- src/   # restrict to a pathspec
```

| Option | Meaning |
| --- | --- |
| `-C, --directory DIR` | run git in `DIR` (default: cwd) |
| `-U, --unified N` | context lines per hunk (default: 3) |
| `--no-renames` | disable rename detection (on by default, via `-M`) |
| `--pretty` | indent the JSON (default: compact, one line) |

Output goes to stdout. Rename detection is on by default; renames appear with
`status: "renamed"` and a `similarity` percentage.

## `filter-diff`

```
filter-diff [--include-path PATH] [--exclude-path PATH] [OPTIONS] [PATTERN]
```

### Path filters

Use `--include-path` to restrict the diff to a file or directory.
Use `--exclude-path` to remove a file or directory.
Repeat either option to select multiple paths.

```sh
# Keep only changes under src/.
filter-diff --include-path src/

# Keep src/ and tests/, except generated files and snapshots.
filter-diff --include-path src/ --include-path tests/ \
  --exclude-path src/generated/ --exclude-path '*.snap'

# Exclude a directory and a specific file.
filter-diff --exclude-path vendor/ --exclude-path package-lock.json

# Combine path filters with the existing line filter.
filter-diff --include-path src/ --exclude 'lorem ipsum'
```

Paths are relative to the repository root, independent of the current directory.
Both `src` and `src/` match every file under `src`, but not `src-old`.
An optional `./` prefix is accepted. The path `.` selects all files.

Path filters also accept shell-style glob patterns: `*`, `?`, and `[abc]`.
Quote glob patterns to prevent shell expansion.
Matching is case-sensitive and covers the full path or a directory ancestor.
Wildcards can match `/`, so `*.py` matches Python files at any depth.
Line options such as `-i` and `-E` do not affect path filters.

A file must match at least one include when includes are present.
Excludes take precedence, regardless of option order or `--keep-empty-files`.
For renames and copies, either the old or new path can match.
Added files use their new path. Deleted files use their old path.

Without `PATTERN`, selected files retain all content and metadata, including binary files, renames, and mode changes.
With `PATTERN`, path filters run first, then the line filter applies to selected files.
At least one path filter or `PATTERN` is required. Line-matching options require `PATTERN`.

### Line filters

Reads a diff document on stdin, tests `PATTERN` against **changed**
(added/removed) lines, and writes the filtered document to stdout. Context
lines are always retained; a hunk with no remaining changes is dropped, and a
file that *had* changes but no longer does is dropped too.

A structural-only change (a rename, mode change, or binary file) has no changed
lines to test, so it counts as **not matching** the pattern: it is dropped in
the default keep-matching mode and kept under `--exclude` — the same disposition
a non-matching line gets. (`--keep-empty-files` keeps these regardless.)

Matching defaults to a **literal, whole-line** comparison with surrounding
**whitespace ignored** — paste a line and it matches that line. Opt out of each:

| Option | Meaning |
| --- | --- |
| *(default)* | lines that **match** are kept |
| `-v, --exclude` | invert: drop the matches instead (like `grep -v`) |
| `-E, --regexp` | treat `PATTERN` as a regular expression (default: literal string) |
| `--substring` | match anywhere in the line (default: the whole line must match) |
| `-i, --ignore-case` | case-insensitive |
| `--no-trim` | compare the raw line (default: ignore leading/trailing whitespace) |
| `--side {both,added,removed}` | which changed lines to test (default: both) |
| `--keep-empty-files` | keep files even after all their changes are removed |
| `--pretty` | indent the JSON output |

So the headline example — *"hide insertions that are just `lorem ipsum`"* (the
default already ignores surrounding whitespace and matches the whole line) — is:

```sh
filter-diff --exclude "lorem ipsum"
```

To match anything that merely *mentions* `lorem ipsum`, add `--substring`.

> Note: filtering removes individual changed lines, so the result is meant for
> *viewing*, not for `git apply`. `filter-diff` recomputes each hunk's `@@`
> line counts to match the lines it kept.

## `render-diff`

```
render-diff [OUTPUT]      # or: render-diff -o OUTPUT
```

Reads a diff document on stdin and writes a unified-view HTML page (embedded
CSS, no external assets). With no argument it writes to stdout; otherwise it
writes the file and prints a one-line summary to stderr. Each file is a
collapsible section with status badge; added lines are green, removed red,
context plain. HTML in the diff content is escaped, and a missing trailing
newline is flagged inline.

## The JSON schema (`diffkit.diff/v1`)

A single object: `{schema, old, new, files[]}`. Each file has
`old_path`/`new_path` (null against `/dev/null`), a `status`
(`added`/`deleted`/`modified`/`renamed`/`copied`/`mode`), modes, a `similarity`
percent for renames/copies, a `binary` flag, and `hunks[]`. Each hunk carries
its `@@` line numbers, the section heading, and `lines[]`; each line has a
`kind` (`context`/`add`/`del`), the `text` (no leading `+`/`-`/space), and the
`old_lineno`/`new_lineno` it sits at. See the docstring in `_diffcommon.py` for
the full shape — any tool that emits this schema can feed `filter-diff` and
`render-diff`.

## Tests

A stdlib `unittest` suite (no third-party packages) covers the parser, the
`filter-diff` matching/dropping rules, the `render-diff` output, and a couple of
`structured-diff` integration cases against a throwaway git repo:

```sh
python3 test_diffkit.py        # or: python3 -m unittest -v
```

The structured-diff tests are skipped if `git` isn't on the `PATH`.
