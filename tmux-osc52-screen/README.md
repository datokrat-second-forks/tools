# tmux-osc52-screen

If tmux runs inside GNU screen, this tool lets you copy text from tmux to the
local clipboard.

tmux copies to the clipboard of your local terminal with OSC 52 (an escape
sequence that carries base64 text to the terminal). Inside screen, this does
not work. tmux sends the sequence as one long passthrough string, and screen
only forwards short DCS strings (device control strings, `ESC P ... ESC \`).
screen drops the long string, so nothing arrives at the clipboard.

`tmux-osc52-screen` sends the sequence in pieces of 76 characters. Each piece
goes in its own DCS string. screen forwards each piece and removes the DCS
wrapper, so the outer terminal receives one complete OSC 52.

## Install

```
$ ~/tools/tmux-osc52-screen/install.sh
```

The installer:

1. Copies `~/.tmux.conf` to `.tmux.conf.bak-<timestamp>`.
2. Removes an earlier block of this installer. It also removes the three lines
   of the original copy-paste recipe that pointed to
   `~/.local/bin/tmux-osc52-screen`.
3. Appends this block:
   ```
   # BEGIN tmux-osc52-screen (managed by .../install.sh)
   set -as terminal-overrides ',screen*:Ms@'
   set-hook -g after-load-buffer 'run-shell -b ".../tmux-osc52-screen"'
   # END tmux-osc52-screen
   ```
   It writes the new file to a temp file and renames it over the old one.
4. If a tmux server is running, applies the two settings to that server.

You can run the installer again. The result stays the same.

The hook calls the script in this directory, not a copy. After you change the
script here, tmux uses the new version at the next copy.

After the install, detach and reattach each tmux client inside screen. When a
client attaches, tmux reads the terminal override. It does not read it later.

## How it works

- `Ms@` removes the `Ms` capability (the template for OSC 52) for terminals of
  type `screen*`. Then tmux does not send its own one-piece OSC 52.
- tmux runs the hook after each `load-buffer` command.
- The script reads the newest buffer with `tmux save-buffer -`. It writes the
  split sequence directly to the tty of each attached tmux client.

If the buffer is empty, the script writes nothing.

## Test

```
$ python3 test_tmux_osc52_screen.py
```

The tests use a fake `tmux` and a temporary `HOME`. They do not touch your
tmux server or your `~/.tmux.conf`.

## Uninstall

Delete the block between `# BEGIN tmux-osc52-screen` and
`# END tmux-osc52-screen` from `~/.tmux.conf`, or restore one of the
`.tmux.conf.bak-*` files. Then restart the tmux server.
