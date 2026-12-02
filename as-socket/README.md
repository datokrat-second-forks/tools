# as-socket — expose a command's TCP port on a Unix socket while it runs

Many servers can only listen on a TCP port, while a reverse proxy or sandbox
setup wants a Unix socket. `as-socket` runs the server and bridges the two for
exactly as long as the server is running:

```
$ as-socket 8083 ~/.local/share/static.sock -- python3 -m http.server -b 127.0.0.1 -d ~/static 8083
$ curl --unix-socket ~/.local/share/static.sock http://localhost/
```

Every connection to the socket is forwarded to `localhost:8083`. When the
command exits, the socket is removed and `as-socket` exits with the command's
status.

## Usage

```
as-socket [HOST:]PORT SOCKET -- COMMAND [ARG...]
```

- `PORT` or `HOST:PORT` — where the command listens. The host defaults to
  `localhost`; IPv6 literals go in brackets, e.g. `[::1]:8083`.
- `SOCKET` — the Unix socket to create. It gets the usual permissions from
  your umask.
- `COMMAND` — run as a child, with stdin, stdout and stderr inherited.

## Behaviour

- **Startup.** The socket exists before the command is listening. A connection
  that arrives too early waits, retrying for up to 30 seconds, instead of being
  refused.
- **Exit status.** The command's own status, or `128+N` if a signal `N`
  killed it. `2` for usage errors and socket conflicts.
- **Signals.** `SIGTERM` and `SIGHUP` are passed on to the command. `SIGINT`
  is not, because Ctrl-C at a terminal already reaches the command through the
  process group, and passing it on would deliver it twice. If `as-socket` is
  killed outright (`SIGKILL`), the kernel sends the command `SIGTERM`
  (`PR_SET_PDEATHSIG`), so it does not run on without its bridge.
- **Existing paths.** A leftover socket that nobody listens on (for example
  after a crash) is replaced. A socket another process is listening on, or a
  path that is not a socket, is an error and is left alone.

Linux only (for `PR_SET_PDEATHSIG`).

## Install

```sh
./install.sh    # appends this directory to PATH in ~/.bashrc
```

Requires Python 3 (stdlib only).

## Tests

```sh
python3 test_as_socket.py
```

The tests run the real script with `python3 -m http.server` or shell
one-liners as the command, on a free port and a socket in a temporary
directory.
