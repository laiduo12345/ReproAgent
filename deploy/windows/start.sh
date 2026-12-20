#!/bin/bash
set -euo pipefail
# WSL itself uses UTF-16 on stderr. Keep Linux diagnostics on the UTF-8 pipe.
if [ "$RA_COMMAND" != loopback ]; then exec 2>&1; fi
umask 077
export PATH="$PATH:/usr/local/bin:/usr/bin:/bin:/mnt/c/Windows/System32"
if [ "$(uname -m)" != x86_64 ]; then
    echo "此发行包需要 x86-64 版 WSL 2 Ubuntu。"
    exit 1
fi
for cmd in sha256sum tar gzip mktemp; do
    if ! command -v "$cmd" >/dev/null; then
        echo "发行版缺少 $cmd，请在 Ubuntu 中安装 coreutils、tar 和 gzip 后重新检测。"
        exit 1
    fi
done
if [ "$RA_COMMAND" = preflight ] && { ! command -v wsl.exe >/dev/null || [ ! -x "$REPROAGENT_WINDOWS_VAULT_PYTHON" ]; }; then
    echo "WSL 无法访问 Windows 程序。请确认 Windows 盘已挂载，并在 /etc/wsl.conf 中启用 [interop] enabled=true。保存工作并重启该发行版后重新检测。"
    exit 1
fi
if [ "$RA_COMMAND" = preflight ] && ! "$(dirname "$REPROAGENT_WINDOWS_VAULT_PYTHON")/ModelProxy.exe" --check >/dev/null 2>&1; then
    echo "无法读取 Windows 系统代理。请检查安装文件和 WSL 互操作后重新检测。"
    exit 1
fi
base="$HOME/.local/share/reproagent-host"
cache="$HOME/.cache/reproagent-host"
if [ "$RA_CHECK" != 0 ]; then
    [[ "$RA_CHECK" =~ ^[a-f0-9]{32}$ ]]
    base="$HOME/.cache/reproagent-host-check/$RA_CHECK"
fi
dir="$cache/$RA_BUILD"
if [ "$RA_COMMAND" = loopback ]; then
    exec "$dir/reproagent/runtime/bin/python3" -I -B -m reproagent.launcher.loopback "$base" "$RA_PORT"
fi
mkdir -p "$cache"
if [ ! -x "$dir/reproagent/reproagent" ]; then
    if [ "$(sha256sum "$RA_BUNDLE" | cut -d' ' -f1)" != "$RA_BUILD" ]; then
        echo "无法读取发行包或校验失败。请核对 Windows 驱动器挂载与安装包 SHA-256。"
        exit 1
    fi
    tmp=$(mktemp -d "$cache/stage.XXXXXXXX")
    if ! tar -xzf "$RA_BUNDLE" -C "$tmp"; then
        echo "解压失败，请检查 Linux 用户目录空间，并重新下载完整包。"
        exit 1
    fi
    mv -T "$tmp" "$dir"
fi
cli="$dir/reproagent/reproagent"
case "$RA_COMMAND" in
    enable)
        args=(remote enable --windows-relay --yes --password-stdin)
        if [ -n "${RA_LAN:-}" ]; then args+=(--lan "$RA_LAN"); fi ;;
    disable) args=(remote disable --yes) ;;
    preflight|up|stop|restart|doctor|logs|status|uninstall) args=("$RA_COMMAND") ;;
    *) exit 2 ;;
esac
format=()
if [[ "$RA_COMMAND" == status || "$RA_COMMAND" == preflight ]]; then format=(--json); fi
"$cli" --home "$base" "${format[@]}" "${args[@]}"
if [ "$RA_CHECK" = 0 ] && [ -e "$base/active.json" ] && [ "$RA_COMMAND" != logs ] && [ "$RA_COMMAND" != preflight ]; then
    python="$dir/reproagent/runtime/bin/python3"
    "$python" -I -B -c '
import json, pathlib, sys, shutil
base = pathlib.Path(sys.argv[1])
cert = json.loads((base / "active.json").read_text())["tls"]
if cert:
    shutil.copyfile(base/"tls"/cert/"root.crt", sys.argv[2])
' "$base" "$RA_CERT"
fi
