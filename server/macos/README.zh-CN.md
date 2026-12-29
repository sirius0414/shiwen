# 拾问服务端 · Apple 芯片 Mac

[English](README.md)

适用于 Apple 芯片 Mac。内置二进制组件的编译目标为 macOS 11 或更高版本。建议使用仍在接收安全更新的系统。请用访达把完整 ZIP 解压到本人可写的独立目录。保留完整目录结构。无需另装 Python、数据库服务或常驻程序。

这是本机开发包，使用临时签名，尚无 Developer ID 签名和公证。运行前请核对归档来源。若 macOS 阻止运行，请先停止并联系构建者。

## 体验样例

双击 **Demo.command**。等服务启动后，在浏览器中打开终端显示的本机地址。样例使用虚构数据、临时目录和可用的回环端口，不会打开浏览器、选择个人资料库或注册系统服务。按 Control-C 停止。样例仅供临时体验，请勿输入私人资料。

也可在终端进入解压目录，执行 `./shiwen demo --port 0`，由系统分配可用端口。如需自行指定端口，把 0 换成所需端口号。

## 检查安装包

在解压目录运行 `./shiwen --check-installation`。程序核对包内文件及相对链接，用临时回环服务检查网页资源、HTTPS、虚构资料同步、练习和重启。该命令需要完整的程序目录和本机回环访问权限。文件校验用于发现变化，归档来源需另行核实。

## 启动个人资料库

将数据、凭据和备份放在程序目录之外，使用本人独享且不受同步服务管理的本地文件夹。在解压目录中执行下列命令，将示例文件名换成选定的位置。

~~~sh
./shiwen init --db ../example-library.sqlite3
./shiwen serve --db ../example-library.sqlite3
~~~

首次初始化一次。后续启动只需第二条命令。在浏览器打开终端显示的地址，完成首次设置。按 Control-C 停止。常规服务必须明确指定已存在的资料库。默认只在本机监听。如需跨设备访问，请先查看 `./shiwen serve --help`，配置 HTTPS 和对外主机名。

| 命令 | 用途 |
| --- | --- |
| `./shiwen --help` | 查看可用命令 |
| `./shiwen backup --help` | 加密备份、恢复与定期备份 |
| `./shiwen gateway --help` | 模型接入和凭据管理 |
| `./shiwen gateway --config ../routes.json --lang zh-CN check` | 离线核对指定的模型目录文件 |

请将 `../routes.json` 换成自己的目录文件。离线检查不会读取凭据或调用模型，无法确认实际连通性、模型可用性和费率。通过后，可在服务启动命令末尾添加 `--model-config ../routes.json` 加载该文件。

服务端和桌面采集器是独立应用。基础包内含网页和服务运行环境，不含模型权重或可选本地推理库。本地推理需使用 wheel 与对应的可选依赖。

许可证见 SHIWEN-LICENSE.txt 和 licenses 目录。WHEEL-SHA256 标明来源 wheel。SHA256SUMS 记录包内常规文件的摘要，SYMLINKS.json 列出相对链接。
