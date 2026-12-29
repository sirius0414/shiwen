#!/bin/sh
# Recreate one build environment. No Python launcher is installed into a user directory.
set -eu
umask 077
unset CDPATH
usage() {
    echo '用法 / Usage: server/macos/package.sh server RUNTIME_ARCHIVE WHEEL [--check]' >&2
    echo '              server/macos/package.sh desktop RUNTIME_ARCHIVE' >&2
    exit 2
}
if [ "$#" -lt 2 ] || [ ! -f "$2" ] || [ -L "$2" ]; then usage; fi
case "$1" in
    server)
        if [ "$#" -lt 3 ] || [ "$#" -gt 4 ] || [ ! -f "$3" ] || [ -L "$3" ]; then usage; fi
        case "${4:-}" in ''|--check) ;; *) usage ;; esac
        ;;
    desktop) if [ "$#" -ne 2 ]; then usage; fi ;;
    *) usage ;;
esac
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ] || [ ! -f server/macos/build.py ]; then
    echo '请在 Apple 芯片 Mac 的仓库根目录运行。 Run at the repository root on Apple silicon.' >&2
    exit 2
fi

tool=$(command -v uv)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM
mkdir -p "$work/home" "$work/tmp" "$work/cache"
isolated() {
    env -i HOME="$work/home" CFFIXED_USER_HOME="$work/home" TMPDIR="$work/tmp" \
        UV_CACHE_DIR="$work/cache" UV_LINK_MODE=copy UV_NO_PROGRESS=1 \
        UV_PYTHON_INSTALL_DIR="$work/python" UV_PYTHON_BIN_DIR="$work/bin" \
        UV_PROJECT_ENVIRONMENT="$work/environment" PATH="$(getconf PATH)" "$@"
}

cp server/macos/standalone-versions.json "$work/versions.json"
isolated "$tool" python install 3.14.11 --install-dir "$work/python" --no-bin --no-registry \
    --no-config --quiet --python-downloads-json-url "file://$work/versions.json"
set_python="$work/python/cpython-3.14.11-macos-aarch64-none/bin/python3.14"
python="$work/environment/bin/python"
sync_environment() {
    isolated "$tool" sync --python "$set_python" --no-config --frozen --no-install-project \
        --no-python-downloads --quiet "$@"
}

if [ "$1" = server ]; then
    sync_environment --group server-build --no-dev
    mkdir "$work/wheel"
    wheel="$work/wheel/${3##*/}"
    cat <"$3" >"$wheel"
    sha=$(isolated "$python" -IB server/macos/build.py --check-wheel --wheel "$wheel")
    isolated "$tool" pip install --python "$python" --offline --no-config --no-index --no-deps --quiet "$wheel"
    isolated "$python" -IB server/macos/build.py --wheel "$wheel" --wheel-sha256 "$sha" --runtime "$2"
    if [ "${4:-}" = --check ]; then
        isolated "$python" -IB server/macos/test.py --wheel "$wheel" --loopback --terminal
    fi
else
    sync_environment --only-group collector
    if ! isolated "$python" -IB scripts/build_collector.py --output "$work/collector" \
        >"$work/collector-build.log" 2>&1; then
        echo '采集器构建或启动检查失败。 Collector build or startup check failed.' >&2
        exit 1
    fi
    isolated "$python" -IB server/macos/notices.py --collector "$work/collector" --runtime "$2"
    ./desktop/macos/build.sh "$work/collector"
fi
