# 构建 Apple 芯片开发包

[English](BUILD.md)

在 Apple 芯片 Mac 上安装支持 `--python-downloads-json-url` 的 [uv](https://docs.astral.sh/uv/) 和 Apple 命令行开发工具。构建桌面客户端还需 Swift 6 和 SwiftUI SDK。以下命令均在仓库根目录执行。

## 准备输入

构建服务端时，先构建网页，再用 [build_wheel.py](../../scripts/build_wheel.py) 生成拾问 wheel。请确保 wheel、启动工具、依赖锁文件和安装检查脚本来自同一次修订。

构建任一开发包都需要 [Astral 官方发行版](https://github.com/astral-sh/python-build-standalone/releases/tag/20261215)中的 [Apple 芯片版完整 Python 归档](https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-aarch64-apple-darwin-pgo%2Blto-full.tar.zst)。下载后原样保存为 `build/runtime.tar.zst`，无需解压。打包脚本核对 SHA-256，只读取其中的发行信息和第三方许可。

## 构建开发包

~~~sh
./server/macos/package.sh server build/runtime.tar.zst build/dist/shiwen-0.1.0-py3-none-any.whl --check
./server/macos/package.sh desktop build/runtime.tar.zst
~~~

可单独执行任一命令。请替换示例 wheel 文件名。脚本在独立临时目录下载[指定版本的解释器](standalone-versions.json)和锁定依赖，退出时清理临时环境。不向系统注册 Python 启动器或后台进程。如需保留旧包，请在替换产物前另行保存。

| 目标 | 输出 | 编译目标 |
| --- | --- | --- |
| 服务端 | `build/server/shiwen-server-macos-arm64.zip` | macOS 11 |
| 桌面端 | `build/macos/Shiwen.zip` | macOS 13 |

编译目标来自二进制设置，分发前仍需逐个验证支持的系统版本。这些本机开发包使用临时签名。公开分发还需单独签名和公证。

## 验证

可以用 Python 3.11 或更高版本运行 `python3 -IB -m unittest discover -s server/macos/tests`，离线检查包清单逻辑。此步骤无需先构建应用。

服务端逐一比对已安装的程序、SQL 和网页文件与来源 wheel。替换归档前会单独解压一份，核对清单、各原生组件的签名和动态库依赖，检查内嵌模块并执行命令帮助。

可选的 `--check` 通过 [test.py](test.py) 检查解压后的 ZIP，覆盖启动、本机回环样例、HTTPS、虚构资料同步、练习、重启和隔离伪终端中的手动备份与恢复。不打开浏览器，不使用钥匙串或真实账号。没有开发工具时，可在解压目录运行 `./shiwen --check-installation` 进行简短检查。

桌面外壳和离屏测试见[客户端说明](../../desktop/macos/README.zh-CN.md)。服务端用法见[服务端说明](README.zh-CN.md)。
