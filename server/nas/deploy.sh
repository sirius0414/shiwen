#!/bin/sh
# Linux Docker Engine, one local instance. Never remove or reinitialize a volume.
set -eu
umask 077
export LC_ALL=C
unset DOCKER_HOST DOCKER_CONTEXT DOCKER_TLS_VERIFY DOCKER_CERT_PATH
cd -P "$(dirname "$0")"
name=shiwen-server
volume=shiwen-library
owner=org.shiwen.nas
marker=local-v1
db=/state/private/library/library.sqlite3
server=/opt/shiwen/shiwen

fail() { printf '%s\n' "$1" >&2; exit 1; }
usage() {
    cat <<'EOF'
拾问 NAS · Shiwen NAS
  ./deploy.sh check                 环境与校验和 · Check prerequisites and integrity
  ./deploy.sh install               首次部署 · Install once
  ./deploy.sh attach                重新挂载同版本旧库 · Reattach this release's detached library
  ./deploy.sh status                查看状态 · Show status
  ./deploy.sh setup-code            终端查看初次设置码 · Show initial code in a TTY
  ./deploy.sh start | stop          启动或停止 · Start or stop
  ./deploy.sh backup                加密备份 · Encrypted backup
  ./deploy.sh update-check          预检同结构更新 · Preflight a compatible update
  ./deploy.sh update CURRENT BACKUP SHA256   交互式恢复检查与换版 · Test recovery and update in a TTY
  ./deploy.sh undo-update           恢复旧程序 · Restore the previous program
  ./deploy.sh finalize-update       确认并移除旧容器 · Finalize and remove the stopped container
  ./deploy.sh proxy DOMAIN          切换到 HTTPS 反代 · Require a trusted TLS proxy
  ./deploy.sh local                 恢复本机访问 · Restore local mode
  ./deploy.sh rollback              撤销上次入口切换 · Undo the last access-mode change
EOF
}

action=${1:-help}
case "$action" in
    help|-h|--help) usage; exit 0 ;;
    update) [ "$#" -eq 4 ] || { usage; exit 2; } ;;
    proxy) [ "$#" -eq 2 ] && [ "$2" != local ] || { usage; exit 2; } ;;
    check|install|attach|status|setup-code|start|stop|backup|local|rollback|update-check|undo-update|finalize-update) [ "$#" -eq 1 ] || exit 2 ;;
    *) usage; exit 2 ;;
esac

engine() { docker -H unix:///var/run/docker.sock "$@"; }
if [ "$(uname -s)" != Linux ] || [ ! -S /var/run/docker.sock ] || ! command -v docker >/dev/null; then
    fail '需要 Linux 和本机 Docker Engine。 Local Linux Docker Engine required.'
fi
for tool in tar flock grep sha256sum; do
    command -v "$tool" >/dev/null || fail "缺少工具 · Missing utility   $tool"
done
case "$action" in
    check|status) ;;
    *)
        # Serialize across unpacked releases of this application on a root-managed host.
        if [ "$(id -u)" = 0 ]; then
            lockdir=/run/shiwen-nas
            [ -d "$lockdir" ] || mkdir -m 700 "$lockdir" || exit 1
            [ ! -L "$lockdir" ] && [ "$(stat -c '%u:%a' "$lockdir")" = 0:700 ] ||
                fail '锁目录不可用。 Unsafe lock directory.'
            exec 9<"$lockdir"
        else
            exec 9<deploy.sh
        fi
        flock -n 9 || fail '部署操作正在进行。 Another operation is in progress.' ;;
esac
system=$(engine info --format '{{.OSType}}/{{.Architecture}}') ||
    fail '无法使用 Docker，请检查服务和权限。 Check Docker Engine and permissions.'
case "$system" in
    linux/x86_64|linux/amd64) arch=amd64 ;;
    linux/aarch64|linux/arm64) arch=arm64 ;;
    *) fail '需要 x86-64 或 ARM64。 Requires x86-64 or ARM64.' ;;
esac
security=$(engine info --format '{{json .SecurityOptions}}')
case "$security" in *rootless*) fail '不支持无根网络。 Rootless networking is unsupported.' ;; esac
[ "$(uname -m)" = "x86_64" ] && [ "$arch" = amd64 ] ||
    { [ "$(uname -m)" = "aarch64" ] && [ "$arch" = arm64 ]; } ||
    fail '请使用本机原生架构。 Use the native host architecture.'

# Do not query arbitrary paths supplied by a tampered checksum manifest.
verify() {
    [ -f SHA256SUMS ] && [ ! -L SHA256SUMS ] && [ "$(wc -l < SHA256SUMS)" -eq 8 ] || fail '清单不完整。 Invalid manifest.'
    for file in ARCH deploy.sh Dockerfile runner.py update.py server.tar.gz README.md README.zh-CN.md; do
        [ -f "$file" ] && [ ! -L "$file" ] || fail '安装文件缺失或为链接。 Invalid package file.'
        line=$(sha256sum "$file")
        grep -Fqx "$line" SHA256SUMS || fail '校验失败。 Package checksum mismatch.'
    done
    [ "$(cat ARCH)" = "$arch" ] || fail '架构不符。 Use the matching CPU package.'
}

owner_of() { engine "$1" inspect -f "{{index .Config.Labels \"$owner\"}}" "$2"; }
exists() {
    containers=$(engine container ls -a --format '{{.Names}}') || exit 1
    printf '%s\n' "$containers" | grep -Fqx "$name"
}
has_volume() {
    volumes=$(engine volume ls -q) || exit 1
    printf '%s\n' "$volumes" | grep -Fqx "$volume"
}
check_volume() {
    has_volume && [ "$(engine volume inspect -f "{{index .Labels \"$owner\"}}" "$volume")" = "$marker" ] &&
        [ "$(engine volume inspect -f '{{.Driver}}/{{len .Options}}' "$volume")" = local/0 ] ||
        fail '数据卷不匹配。 Missing or unexpected data volume.'
}
check_detached() {
    check_volume
    origin=$(engine volume inspect -f '{{index .Labels "org.shiwen.release"}}' "$volume")
    [ "$action" = attach ] || [ "$origin" = "$release" ] ||
        fail '数据卷版本不符。 Volume release mismatch.'
    attached=$(engine container ls -aq --filter "volume=$volume")
    [ -z "$attached" ] || fail '数据卷仍有关联容器。 Volume is still attached.'
}
check_service() {
    exists && [ "$(owner_of container "$name")" = "$marker" ] ||
        fail '找不到本脚本管理的容器。 Managed container not found.'
    check_volume
    [ "$(engine inspect -f '{{range .Mounts}}{{if eq .Destination "/state"}}{{.Type}}/{{.Name}}{{end}}{{end}}' "$name")" = "volume/$volume" ] ||
        fail '挂载不匹配。 Mount mismatch.'
}

run_private() {
    network=$1
    shift
    engine run --rm --network "$network" --read-only --cap-drop ALL \
        --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,noexec,size=128m "$@"
}
run_in() { engine exec "$name" python3.12 -I -B /opt/runner.py "$@"; }
ready() {
    remaining=45
    while [ "$remaining" -gt 0 ]; do
        if run_in health >/dev/null 2>&1; then return 0; fi
        remaining=$((remaining - 1))
        sleep 1
    done
    return 1
}
report() {
    state=$(engine inspect -f '{{.State.Status}}' "$name")
    printf '%s\n' "$state"
    engine inspect -f '{{index .Config.Labels "org.shiwen.release"}}' "$name"
    if [ "$state" != running ] || ! run_in status; then
        fail '服务未就绪。 Service not ready.'
    fi
}

build_candidate() {
    if engine image inspect "$image" >/dev/null 2>&1; then
        [ "$(owner_of image "$image")" = "$marker" ] &&
            [ "$(engine image inspect -f '{{index .Config.Labels "org.shiwen.release"}}' "$image")" = "$release" ] ||
            fail '镜像名冲突。 Image tag conflict.'
    fi
    # The build context can contain only the three public runtime inputs.
    tar -cf - Dockerfile runner.py server.tar.gz |
        engine build --network none --label "$owner=$marker" --label "org.shiwen.release=$release" -t "$image" -
    id=$(engine image inspect -f '{{.Id}}' "$image")
    run_private none "$id" verify
}

case "$action" in
    update-check|update|undo-update|finalize-update)
        verify
        hash=$(sha256sum SHA256SUMS)
        release=${hash%% *}
        python3 -I -S -B -c 'import sys; sys.exit(sys.version_info < (3,8))' ||
            fail '需要 Python 3.8 或更高版本。 Python 3.8+ required.'
        case "$action" in
            update-check|update)
                check_service
                image="shiwen-nas:$(printf '%.20s' "$release")"
                build_candidate
                shift
                exec python3 -I -S -B update.py "$action" "$release" "$id" "$@" ;;
            *) exec python3 -I -S -B update.py "$action" "$release" ;;
        esac ;;
esac

if [ "$action" = check ] || [ "$action" = install ] || [ "$action" = attach ]; then
    verify
    hash=$(sha256sum SHA256SUMS)
    release=${hash%% *}
    image="shiwen-nas:$(printf '%.20s' "$release")"
    printf '校验通过 · Verified (%s)\n' "$arch"
    if exists; then
        check_service
        [ "$(engine inspect -f '{{index .Config.Labels "org.shiwen.release"}}' "$name")" = "$release" ] ||
            fail '已有不同版本，请先备份并规划迁移。 Different release present. Back up before upgrading.'
        printf '%s\n' '已安装，保留原服务。 Existing installation preserved.'
        report
        exit 0
    fi
    if [ "$action" = attach ]; then
        check_detached
    elif has_volume; then
        fail '已有数据卷，拒绝初始化。请核对后使用 attach。 Existing volume. Check before using attach.'
    fi
    if command -v ss >/dev/null && ss -H -ltn | grep -Eq '[:.]8765[[:space:]]'; then
        fail '端口 8765 已占用。 Port 8765 is busy.'
    fi
    if [ "$action" = check ]; then
        printf '%s\n' '未进行安装。 No changes made.'
        exit 0
    fi
    build_candidate
    run_private host "$id" port || fail '端口 8765 不可用。 Port 8765 unavailable.'
    if exists; then fail '名称冲突。 Name conflict.'; fi
    if [ "$action" = install ]; then
        if has_volume; then fail '数据卷冲突。 Volume conflict.'; fi
        engine volume create --driver local --label "$owner=$marker" \
            --label "org.shiwen.release=$release" "$volume" >/dev/null
        check_detached
        run_private none --mount "type=volume,src=$volume,dst=/state" "$id" init
    else
        check_detached
        run_private none --mount "type=volume,src=$volume,dst=/state,readonly,volume-nocopy" "$id" validate "$release" "$origin" ||
            fail '原库校验失败，已停止。 Existing library check failed. Stopping.'
    fi
    engine run -d --name "$name" --network host --label "$owner=$marker" \
        --label "org.shiwen.release=$release" --restart unless-stopped --stop-timeout 40 \
        --read-only --cap-drop ALL --security-opt no-new-privileges \
        --tmpfs /tmp:rw,nosuid,nodev,noexec,size=128m --mount "type=volume,src=$volume,dst=/state" \
        --log-driver json-file --log-opt max-size=4m --log-opt max-file=3 "$id" >/dev/null
    check_service
    ready || fail '启动失败，数据卷已保留。 Startup failed. Volume retained.'
    report
    if [ "$action" = install ]; then printf '%s\n' '下一步 · Next   ./deploy.sh setup-code'; fi
    exit 0
fi

check_service
case "$action" in
    status) report ;;
    setup-code)
        [ -t 0 ] && [ -t 1 ] || fail '请使用交互终端。 Interactive terminal required.'
        engine exec -it "$name" python3.12 -I -B /opt/runner.py setup-code ;;
    stop) engine stop "$name" ;;
    start)
        engine start "$name" >/dev/null
        ready || fail '未就绪。 Service not ready.'
        report ;;
    backup)
        [ -t 0 ] && [ -t 1 ] || fail '请使用交互终端。 Interactive terminal required.'
        file=shiwen-$(date -u +%Y%m%dT%H%M%SZ).backup
        case "${LANG:-}" in zh*|ZH*) language=zh-CN ;; *) language=en ;; esac
        engine exec -it "$name" "$server" backup --lang "$language" --db "$db" create "/state/private/$file"
        printf '导出加密备份 · Copy encrypted backup\n(umask 077; set -C; sudo docker -H unix:///var/run/docker.sock exec %s cat /state/private/%s > ./%s)\n' "$name" "$file" "$file" ;;
    rollback)
        id=$(engine inspect -f '{{.Image}}' "$name")
        run_private none --mount "type=volume,src=$volume,dst=/state,volume-nocopy" "$id" rollback
        engine restart "$name" >/dev/null
        ready || fail '请检查服务状态。 Check service state.'
        report ;;
    proxy|local)
        target=${2:-local}
        [ "$action" = local ] || [ "$target" != local ] || exit 2
        id=$(engine inspect -f '{{.Image}}' "$name")
        run_in configure "$target" || fail '请先完成初次设置并核对域名。 Complete setup and check domain.'
        if engine restart "$name" >/dev/null && ready; then
            report
        else
            engine stop "$name" >/dev/null
            check_volume
            run_private none --mount "type=volume,src=$volume,dst=/state" "$id" rollback
            engine start "$name" >/dev/null
            ready || fail '请检查服务状态。 Check service state.'
            fail '切换失败，已恢复。 Change failed and was rolled back.'
        fi ;;
esac
