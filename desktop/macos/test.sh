#!/bin/sh
set -eu
umask 077
ulimit -c 0
if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != '--views' ]; }; then
    echo '用法 / Usage: desktop/macos/test.sh [--views]' >&2
    exit 2
fi

cd "$(dirname "$0")"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
trap 'exit 1' HUP INT TERM
mkdir "$scratch/home" "$scratch/tmp" "$scratch/collector"
isolated() {
    env -i HOME="$scratch/home" CFFIXED_USER_HOME="$scratch/home" TMPDIR="$scratch/tmp" \
        PATH="$(getconf PATH)" "$@"
}
compile() {
    isolated swiftc -target "$(uname -m)-apple-macosx13.0" \
        -module-cache-path "$scratch/modules" -swift-version 6 -strict-concurrency=complete \
        -warnings-as-errors -parse-as-library "$@"
}

compile Tests/Fixture.swift -o "$scratch/collector/shiwen-client"
# Intel toolchains can emit an unsigned Mach-O. Sign only this disposable fixture.
isolated codesign --force --sign - --timestamp=none "$scratch/collector/shiwen-client"
isolated codesign --verify --strict "$scratch/collector/shiwen-client"
./build.sh "$scratch/collector" "$scratch/output"
cp ../../web/public/mark.svg "$scratch"
compile Sources/CodexCLI.swift Sources/Collector.swift Sources/Copy.swift Sources/Desktop.swift Sources/MenuController.swift \
    Sources/NamedControls.swift Sources/Platform.swift Sources/Settings.swift Sources/Snapshot.swift \
    Sources/SnapshotView.swift Sources/Wire.swift Tests/Suite.swift Tests/Snapshots.swift Tests/Views.swift Tests/Controls.swift \
    -o "$scratch/spec"
(cd "$scratch" && isolated SHIWEN_TEST_SENTINEL=1 ./spec "$scratch" "$scratch/collector/shiwen-client" \
    --bundle "$scratch/output/Shiwen.app" "$@")
