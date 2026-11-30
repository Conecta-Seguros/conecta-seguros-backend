#!/bin/sh
# Prepare the host bind mount for DAST helpers that run as UID/GID 1000.
set -eu

reports_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)/reports
required_uid=1000
required_gid=1000

if [ -L "$reports_dir" ]; then
  printf '%s\n' "Refusing reports setup: $reports_dir must not be a symlink." >&2
  exit 1
fi

if [ ! -d "$reports_dir" ]; then
  if [ "$(id -u)" -ne "$required_uid" ] || [ "$(id -g)" -ne "$required_gid" ]; then
    printf '%s\n' "Refusing reports setup: create $reports_dir as UID/GID $required_uid:$required_gid (use sudo install -d -o $required_uid -g $required_gid -m 0700 $reports_dir)." >&2
    exit 1
  fi
  umask 077
  mkdir "$reports_dir"
fi

owner=$(stat -c '%u:%g' "$reports_dir")
mode=$(stat -c '%a' "$reports_dir")
if [ "$owner" != "$required_uid:$required_gid" ] || [ "$mode" != "700" ]; then
  printf '%s\n' "Refusing reports setup: $reports_dir is $owner mode $mode; require UID/GID $required_uid:$required_gid mode 0700. Repair with: sudo install -d -o $required_uid -g $required_gid -m 0700 $reports_dir" >&2
  exit 1
fi

printf '%s\n' "DAST reports bind mount is ready: $reports_dir ($owner, mode 0700)."
