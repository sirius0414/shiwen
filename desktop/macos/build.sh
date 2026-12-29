#!/bin/sh
set -eu
umask 077

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo '用法 / Usage: desktop/macos/build.sh COLLECTOR_DIR [OUTPUT_DIR]' >&2
    exit 2
fi
project=$(cd "$(dirname "$0")" && pwd -P)
collector=$(cd "$1" && pwd -P)
output=${2:-"$project/../../build/macos"}
mkdir -p "$output"
output=$(cd "$output" && pwd -P)
if [ ! -x "$collector/shiwen-client" ] || [ ! -f "$collector/shiwen-client" ] || [ -L "$collector/shiwen-client" ]; then
    echo '缺少独立采集工具 / Missing standalone shiwen-client' >&2
    exit 2
fi
case "$output/" in
    "$collector/"*) echo '请分开输入与输出目录 / Keep the output outside the collector directory' >&2; exit 2 ;;
esac

stage=$(mktemp -d "$output/.stage.XXXXXXXX")
scratch=$(mktemp -d)
trap 'rm -rf "$stage" "$scratch"' EXIT
trap 'exit 1' HUP INT TERM
mkdir -p "$scratch/home" "$scratch/tmp"
isolated() {
    env -i HOME="$scratch/home" CFFIXED_USER_HOME="$scratch/home" TMPDIR="$scratch/tmp" \
        PATH="$(getconf PATH)" "$@"
}
compile() {
    isolated swiftc -target "$(uname -m)-apple-macosx13.0" \
        -module-cache-path "$scratch/modules" -swift-version 6 -strict-concurrency=complete \
        -warnings-as-errors -parse-as-library -O "$@"
}

app="$scratch/Shiwen.app"
res="$app/Contents/Resources"
mkdir -p "$res" "$app/Contents/MacOS"
cd "$project"
compile -o "$app/Contents/MacOS/Shiwen" Sources/*.swift
compile -o "$scratch/icon" Tools/Icon.swift
isolated "$scratch/icon" ../../web/public/mark.svg "$res/Shiwen.icns"
isolated plutil -lint -s Resources/Info.plist Resources/*.lproj/InfoPlist.strings
cp Resources/Info.plist "$app/Contents/Info.plist"
cp ../../web/public/mark.svg "$res"
COPYFILE_DISABLE=1 cp -R Resources/*.lproj "$res"
COPYFILE_DISABLE=1 cp -R "$collector" "$res/collector"
# The helper lives under Resources. Check nested code independently of the outer app seal.
verify_collector() {
    bundle=$1
    isolated codesign --verify --strict "$bundle/shiwen-client"
    if [ -d "$bundle/_internal/Python.framework" ]; then
        isolated codesign --verify --strict "$bundle/_internal/Python.framework"
    fi
    isolated find "$bundle" -type f \( -name '*.so' -o -name '*.dylib' \) \
        -exec codesign --verify --strict {} +
}
# Strip only signing-incompatible Finder metadata in the temporary copy, without following symlinks.
for key in com.apple.FinderInfo com.apple.ResourceFork; do
    isolated xattr -drs "$key" "$app" 2>/dev/null || true
done
# Ad-hoc signing uses no signing identity. Distribution requires separate signing and notarization.
verify_collector "$res/collector"
(cd "$scratch" && isolated codesign --force --sign - --timestamp=none Shiwen.app &&
    isolated codesign --verify --deep --strict Shiwen.app)
# File providers can attach Finder metadata to unpacked bundles at any time.
# Verify an archive round trip outside the destination before replacing build output.
isolated ditto -c -k --norsrc --noextattr --noacl --keepParent "$app" "$stage/Shiwen.zip"
isolated unzip -Z1 "$stage/Shiwen.zip" >"$scratch/entries"
if isolated grep -Eq '(^|/)(__MACOSX(/|$)|\._)' "$scratch/entries"; then
    echo '归档含多余的系统元数据 / Unexpected metadata in the archive' >&2
    exit 1
fi
isolated ditto -x -k "$stage/Shiwen.zip" "$scratch/restored"
(cd "$scratch/restored" && isolated codesign --verify --deep --strict Shiwen.app)
[ -x "$scratch/restored/Shiwen.app/Contents/MacOS/Shiwen" ]
[ -x "$scratch/restored/Shiwen.app/Contents/Resources/collector/shiwen-client" ]
verify_collector "$scratch/restored/Shiwen.app/Contents/Resources/collector"
cp -R "$app" "$stage/Shiwen.app"
(cd "$stage" && isolated codesign --verify --deep Shiwen.app)

dest="$output/Shiwen.app"
archive="$output/Shiwen.zip"
if [ -L "$dest" ] || [ -L "$archive" ] || [ -d "$archive" ]; then exit 2; fi
if [ -e "$dest" ]; then
    if [ "$(isolated plutil -extract CFBundleIdentifier raw "$dest/Contents/Info.plist")" != org.shiwen.desktop ]; then
        echo '输出位置已有其他应用 / Another app already exists here' >&2
        exit 2
    fi
    mv "$dest" "$stage/previous"
fi
if ! mv "$stage/Shiwen.app" "$dest" || ! mv "$stage/Shiwen.zip" "$archive"; then
    if [ -d "$dest" ]; then mv "$dest" "$stage/failed"; fi
    if [ -d "$stage/previous" ]; then mv "$stage/previous" "$dest"; fi
    exit 1
fi
echo '已构建本机开发包 / Built Shiwen.app and Shiwen.zip for local development'
