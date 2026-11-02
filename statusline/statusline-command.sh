#!/bin/bash
# Status line derived from PS1 in ~/.bashrc:
#   PS1='${debian_chroot:+($debian_chroot)}\[\033[01;32m\]\u@\h\[\033[00m\]:\[\033[01;34m\]\w\[\033[00m\]\$ '
# plus a weekly (7-day) rate-limit usage indicator.

input=$(cat)

# Claude Code feeds this script a JSON blob on stdin. Pull out the cwd and the
# seven_day rate-limit block; rate_limits is absent on API-key/non-subscription
# auth, so the fields are emitted as empty strings when missing.
IFS=$'\t' read -r cwd week_pct week_reset <<<"$(printf '%s' "$input" | python3 -c '
import json, sys
d = json.load(sys.stdin)
w = d.get("rate_limits", {}).get("seven_day") or {}
print("\t".join(str(x) for x in (
    d.get("workspace", {}).get("current_dir", ""),
    w.get("used_percentage", ""),
    w.get("resets_at", ""))))
')"

if [ -z "$debian_chroot" ] && [ -r /etc/debian_chroot ]; then
    debian_chroot=$(cat /etc/debian_chroot)
fi

user=$(whoami)
host=$(hostname -s)

chroot_part=""
[ -n "$debian_chroot" ] && chroot_part="($debian_chroot)"

# \w in PS1 abbreviates $HOME as ~
case "$cwd" in
    "$HOME") cwd="~" ;;
    "$HOME"/*) cwd="~${cwd#$HOME}" ;;
esac

printf '%s\033[01;32m%s@%s\033[00m:\033[01;34m%s\033[00m' \
    "$chroot_part" "$user" "$host" "$cwd"

if [ -n "$week_pct" ]; then
    pct=${week_pct%%.*}                       # used_percentage is a float
    [ -z "$pct" ] && pct=0

    if   [ "$pct" -ge 80 ]; then color='01;31' # red
    elif [ "$pct" -ge 50 ]; then color='01;33' # yellow
    else                        color='01;32'  # green
    fi

    # Time until the weekly window resets (resets_at is epoch seconds).
    left=""
    if [ -n "$week_reset" ]; then
        secs=$(( week_reset - $(date +%s) ))
        if   [ "$secs" -le 0 ];    then left=""
        elif [ "$secs" -ge 86400 ]; then left=" $(( secs / 86400 ))d"
        elif [ "$secs" -ge 3600 ];  then left=" $(( secs / 3600 ))h"
        else                             left=" $(( secs / 60 ))m"
        fi
    fi

    printf ' \033[00;90m|\033[00m \033[%sm7d %s%%\033[00m\033[00;90m%s\033[00m' \
        "$color" "$pct" "$left"
fi
