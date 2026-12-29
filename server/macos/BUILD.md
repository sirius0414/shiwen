# Build the Apple silicon development packages

[简体中文](BUILD.zh-CN.md)

Use an Apple silicon Mac with [uv](https://docs.astral.sh/uv/) supporting `--python-downloads-json-url` and the Apple command-line tools. Building the desktop app also requires Swift 6 and the SwiftUI SDK. Run the commands from the repository root.

## Prepare the inputs

For the server, build the web app and use [build_wheel.py](../../scripts/build_wheel.py) to generate the Shiwen wheel. Use the wheel from the same revision as the launcher, lockfile and installation check.

For either package, download the [full Apple silicon Python runtime archive](https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-aarch64-apple-darwin-pgo%2Blto-full.tar.zst) from [Astral's release](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215) and save it as `build/runtime.tar.zst`. Keep it compressed. The packager checks its SHA-256 and reads the original third-party notices without executing the archive.

## Build one or both packages

~~~sh
./server/macos/package.sh server build/runtime.tar.zst build/dist/shiwen-0.1.0-py3-none-any.whl --check
./server/macos/package.sh desktop build/runtime.tar.zst
~~~

Replace the example wheel name with the one you built. The script uses a fresh temporary environment, fetches the [pinned interpreter](standalone-versions.json) and locked dependencies, then removes the environment on exit. No Python launcher or background process is registered. Keep a copy of any previous build that you need before replacing the output.

| Target | Output | Deployment target |
| --- | --- | --- |
| Server | `build/server/shiwen-server-macos-arm64.zip` | macOS 11 |
| Desktop | `build/macos/Shiwen.zip` | macOS 13 |

The deployment target is a binary setting. Test on each supported system before distribution. These are local builds with ad-hoc signatures. Public distribution requires separate signing and notarization.

## Verify

Run `python3 -IB -m unittest discover -s server/macos/tests` with Python 3.11 or later for the offline manifest tests. These tests need no built application.

The server build checks the installed modules, SQL and web assets against the provided wheel. Before replacing the archive it extracts a separate copy, verifies the file manifest, checks the signatures and dependencies of the native code, inspects the embedded modules and runs command help.

The optional `--check` runs [test.py](test.py) against the extracted ZIP. It tests startup, a temporary sample on loopback, HTTPS, synthetic sync, practice, restart, and manual backup and recovery through an isolated pseudo-terminal. No browser, Keychain or live account is used. Run `./shiwen --check-installation` in the extracted folder for a shorter check without the build tools.

For the app shell and offscreen tests, see [desktop instructions](../../desktop/macos/README.md). For server use, see [server instructions](README.md).
