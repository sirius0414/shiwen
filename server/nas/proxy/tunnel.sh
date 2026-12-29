#!/bin/sh
# Run on the gateway. Use a dedicated SSH alias, validated by the operator.
set -eu
umask 077
export LC_ALL=C

usage() {
    cat <<'EOF'
反代主机 · Reverse proxy host
  ./tunnel.sh run SSH_ALIAS       前台连接 · Connect in foreground
  ./tunnel.sh unit SSH_ALIAS      输出用户服务模板 · Print a systemd user unit
  ./tunnel.sh install SSH_ALIAS   安装用户服务 · Install a user service
  ./tunnel.sh status              服务状态 · Show service status
  ./tunnel.sh stop                停用用户服务 · Stop and disable the user service
EOF
}
fail() { printf '%s\n' "$1" >&2; exit 1; }
file=shiwen-tunnel.service
options='-NT -o BatchMode=yes -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes -o IdentitiesOnly=yes -o PermitLocalCommand=no -o ForwardAgent=no -o ForwardX11=no -o ControlMaster=no -o ControlPath=none -o UpdateHostKeys=no -o ConnectTimeout=10 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -L 127.0.0.1:18765:127.0.0.1:8765'
action=${1:-help}
case "$action" in
    help|--help|-h) usage; exit 0 ;;
    run|unit|install)
        [ "$#" -eq 2 ] || { usage; exit 2; }
        case "$2" in ''|-*|*[!a-zA-Z0-9_.-]*) fail '需要独立 SSH 别名。 Use a dedicated SSH alias.' ;; esac
        alias_name=$2 ;;
    stop|status) [ "$#" -eq 1 ] || exit 2 ;;
    *) usage; exit 2 ;;
esac

unit() {
    cat <<EOF
# Managed by Shiwen tunnel v1
[Unit]
Description=Shiwen private SSH tunnel
StartLimitIntervalSec=0

[Service]
ExecStart=/usr/bin/ssh $options $alias_name
Restart=always
RestartSec=15s
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=default.target
EOF
}
case "$action" in
    unit) unit; exit 0 ;;
    run)
        # shellcheck disable=SC2086
        exec /usr/bin/ssh $options "$alias_name" ;;
esac

[ "$(id -u)" != 0 ] || fail '请以普通用户运行。 Use an unprivileged account.'
[ -x /usr/bin/ssh ] || fail '需要 OpenSSH 客户端。 OpenSSH client required.'
dir=${XDG_CONFIG_HOME:-"$HOME/.config"}/systemd/user
path=$dir/$file
systemctl --user show --property=Version >/dev/null 2>&1 ||
    fail '需要 systemd 用户会话。 A systemd user manager is required.'
case "$action" in
    install)
        mkdir -p "$dir"
        if [ -e "$path" ] || [ -L "$path" ]; then
            if [ -L "$path" ] || ! unit | cmp -s - "$path"; then
                fail '同名文件已存在。 Refusing to overwrite a different unit.'
            fi
        else
            if systemctl --user cat "$file" >/dev/null 2>&1; then
                fail '已有同名服务。 A unit already exists.'
            fi
            (set -C; unit > "$path")
        fi
        systemctl --user daemon-reload
        systemctl --user enable --now "$file"
        printf '%s\n' '接下来检查 HTTPS 上游。 Check the HTTPS upstream next.' ;;
    status|stop)
        if [ ! -f "$path" ] || [ -L "$path" ] ||
            ! grep -Fqx '# Managed by Shiwen tunnel v1' "$path"; then
            fail '未找到本脚本管理的服务。 Managed unit not found.'
        fi
        if [ "$action" = stop ]; then
            systemctl --user disable --now "$file"
        else
            systemctl --user is-active "$file"
        fi ;;
esac
