#!/usr/bin/env bash
# Stage source and user units only. No sudo, network, activation, or credential collection.
set -euo pipefail
umask 077
src="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
if [[ ! -x /usr/bin/python3 ]]; then printf '%s\n' 'Install /usr/bin/python3 3.11+ first.' >&2; exit 1; fi
/usr/bin/python3 -c 'import sys, sqlite3; assert sys.version_info >= (3, 11), "Python 3.11+ required"'
: "${HOME:?HOME must be set}"
data="$HOME/.local/share/nudge"
state="$HOME/.local/state/nudge"
config="$HOME/.config/nudge"
units="$HOME/.config/systemd/user"
for dir in "$data" "$data/releases" "$state" "$state/oauth" "$state/backups" "$config"; do
    if [[ -L "$dir" ]]; then printf 'Refusing symlink directory: %s\n' "$dir" >&2; exit 1; fi
    mkdir -p -- "$dir"
    if [[ ! -O "$dir" ]]; then printf 'Directory is not owned by you: %s\n' "$dir" >&2; exit 1; fi
    chmod 700 -- "$dir"
done
mkdir -p -- "$units"
if [[ -L "$config/.env" || ( -e "$config/.env" && ! -f "$config/.env" ) ]]; then
    printf '%s\n' 'Refusing a symlink or non-regular .env.' >&2; exit 1
fi
if [[ ! -e "$config/.env" ]]; then
    install -m 600 -- "$src/.env.example" "$config/.env"
else
    if [[ ! -O "$config/.env" ]]; then printf '%s\n' 'The private .env is not owned by you.' >&2; exit 1; fi
    chmod 600 -- "$config/.env"
fi
if [[ -e "$data/app" && ! -L "$data/app" ]]; then
    printf '%s\n' 'Existing app path is not a release symlink. Resolve it manually.' >&2; exit 1
fi
release="$(mktemp -d "$data/releases/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXXXX")"
mkdir -p -- "$release/nudge"
find "$src/nudge" -maxdepth 1 -type f -name '*.py' -exec install -m 600 -t "$release/nudge" -- {} +
install -m 600 -- "$src/README.md" "$release/README.md"
ln -s -- "$config/.env" "$release/.env"
(
    cd -- "$release"
    /usr/bin/python3 -m nudge.ops --help >/dev/null
    /usr/bin/python3 -m compileall -q nudge
)
for file in nudge.service nudge-backup.service nudge-backup.timer nudge-health.service nudge-health.timer; do
    tempunit="$(mktemp "$units/.nudge-unit-XXXXXXXX")"
    install -m 644 -- "$src/deploy/$file" "$tempunit"
    mv -T -- "$tempunit" "$units/$file"
done
ln -s -- "$release" "$data/.app-${release##*/}"
mv -T -- "$data/.app-${release##*/}" "$data/app"
printf '%s\n' 'Nudge staged without starting any service.' \
  'Set your own bot token and owner ID privately in ~/.config/nudge/.env.' \
  'See docs/PRODUCTION-OPS.md for deliberate service activation, backups, and rollback.'
