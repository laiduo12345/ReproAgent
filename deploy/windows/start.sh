#!/bin/bash
set -euo pipefail
umask 077
base="$HOME/.local/share/reproagent-host"
cache="$HOME/.cache/reproagent-host"
if [ "$RA_CHECK" != 0 ]; then
    [[ "$RA_CHECK" =~ ^[a-f0-9]{32}$ ]]
    base="$HOME/.cache/reproagent-host-check/$RA_CHECK"
fi
dir="$cache/$RA_BUILD"
mkdir -p "$cache"
if [ ! -x "$dir/reproagent/reproagent" ]; then
    test "$(sha256sum "$RA_BUNDLE" | cut -d' ' -f1)" = "$RA_BUILD"
    tmp=$(mktemp -d "$cache/stage.XXXXXXXX")
    tar -xzf "$RA_BUNDLE" -C "$tmp"
    mv -T "$tmp" "$dir"
fi
cli="$dir/reproagent/reproagent"
case "$RA_COMMAND" in
    enable)
        args=(remote enable --windows-relay --yes --password-stdin)
        if [ -n "${RA_LAN:-}" ]; then args+=(--lan "$RA_LAN"); fi ;;
    disable) args=(remote disable --yes) ;;
    up|stop|restart|doctor|logs|status|uninstall) args=("$RA_COMMAND") ;;
    *) exit 2 ;;
esac
"$cli" --home "$base" --json "${args[@]}"
if [ "$RA_CHECK" = 0 ] && [ -e "$base/active.json" ] && [ "$RA_COMMAND" != logs ]; then
    python="$dir/reproagent/runtime/bin/python3"
    "$python" -I -B -c '
import json, pathlib, sys, shutil
base = pathlib.Path(sys.argv[1])
cert = json.loads((base / "active.json").read_text())["tls"]
if cert:
    shutil.copyfile(base/"tls"/cert/"root.crt", sys.argv[2])
' "$base" "$RA_CERT"
fi
