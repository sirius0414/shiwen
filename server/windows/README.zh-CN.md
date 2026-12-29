# 拾问 Windows x64 服务端

[English](README.md)

## 启动临时样例

解压前请通过可信渠道核对 ZIP 的 SHA-256。将完整的 `Shiwen-Server` 目录解压到一个新的私人目录中，保留可执行文件和随附的运行时。无需系统 Python、管理员权限、托盘应用或注册 Windows 服务。

在 PowerShell 中进入解压后的目录，执行以下命令。

```powershell
.\shiwen.exe --check-installation
.\shiwen.exe demo
```

第一条命令会核对文件清单，启动回环样例，再用短期证书和合成数据通过 HTTPS 检查临时库。退出码 0 表示这些检查通过。包内清单可以检查文件完整性，无法证明发布者身份。请将个人文件保存在程序目录之外。

第二条命令启动临时样例。请在浏览器打开命令显示的地址。若默认端口已被占用，运行 `.\shiwen.exe demo --port 0` 自动选择空闲端口。按 Ctrl+C 停止前台服务，关闭时会清除样例。

## 使用个人资料库

请选择可靠、可写的独立私人目录保存数据库。下例创建同级目录。请使用尚未占用的位置，`init` 只在首次创建时执行一次。

```powershell
New-Item -ItemType Directory -Path ..\ShiwenData
.\shiwen.exe init --db ..\ShiwenData\library.sqlite3
.\shiwen.exe serve --db ..\ShiwenData\library.sqlite3
```

在浏览器打开显示的地址，完成初次设置。默认仅监听本机回环接口。重启时用 `serve` 指向同一文件，若文件丢失，服务会停止启动。每个库只运行一个服务端。迁移或升级前，请先创建并核验加密备份，再停止旧进程，将新版解压到另一目录。

使用 `serve --help` 查看 TLS、反向代理与模型配置选项。远程访问需要 HTTPS 和预期的公开主机名。不要向其他设备开放数据库文件或明文 HTTP 监听。设备配对需另行完成。此服务端包不会采集本机对话。

```powershell
.\shiwen.exe serve --help
.\shiwen.exe backup --lang zh-CN --help
.\shiwen.exe gateway --help
```

这些命令分别对应 `python -m shiwen`、`python -m shiwen.backup` 与 `python -m shiwen.gateway`。仅在隐藏输入提示中填写密语和密钥。便携包包含服务端默认依赖。如需可选的 NumPy 加速或本机 ONNX 编码器，请另行安装带对应扩展的 wheel。

### 重启与离线运行

提供服务期间请保持 PowerShell 会话开启。关闭浏览器或退出采集器后，前台服务端会继续运行。要停止服务，按 Ctrl+C 并等待进程退出。电脑重启后，回到程序目录重新执行原来的 `serve` 命令，保留证书或模型配置等选项。便携版不会自行注册登录启动项。

没有采集器连接时，服务端仍可对已收到的对话执行排队中的本地规则、重建 Wiki、提供检索和复习。调用远端模型或传输新内容仍需连接对应的服务。断线电脑上尚未送达的资料不会进入服务端备份。

如果启动失败，请确认本机数据卷已就绪，当前账号对资料库目录有写入权限，再检查其他进程是否已打开此库提供服务或占用了端口。请保留 SQLite 配套文件和空白的 `.shiwen-lock` 文件。遇到原库无法访问的情况，请勿重新执行 `init`。

## 创建备份和演练恢复

迁移前先停止写入。在程序目录执行以下命令，将加密副本存到私有资料目录，再演练恢复。每份备份使用新的文件名，密语请单独保存。

```powershell
.\shiwen.exe backup --lang zh-CN --db ..\ShiwenData\library.sqlite3 create ..\ShiwenData\copy.swb
.\shiwen.exe backup --lang zh-CN verify ..\ShiwenData\copy.swb
```

默认在内存中演练。资料库较大时可在 verify 命令后追加 `--scratch PRIVATE_DIR`。请使用本机加密磁盘上已有的私有目录并事先核对 Windows 安全权限。此选项会临时写入**未加密**资料。意外中断后请检查有无遗留的 `.shiwen-verify-` 目录。

恢复前请停止服务端，选择一个新的目标文件。请保留资料库旁的空白 `.shiwen-lock` 文件。恢复后需重新设置登录、授权来源并配对设备。

```powershell
.\shiwen.exe backup --lang zh-CN --db ..\ShiwenData\restored.sqlite3 restore ..\ShiwenData\copy.swb
```

升级时请先暂停新传输，记下待补传项。核实备份后停止旧服务。在新目录中运行新版安装自检，再启动原库。核对目录、自评历史和设备权限后，再升级采集器并恢复传输。如需回退，请用旧版程序将升级前的备份恢复到新的文件，保留升级后的资料库。恢复副本不含备份以后的变更。

## 从源码构建

使用 Python 3.11+、[uv](https://docs.astral.sh/uv/concepts/projects/sync/) 和 [Zig](https://ziglang.org/download/)。参考工具版本为 uv 0.9.27 和 Zig 0.15.2。在仓库根目录执行，使用对应当前源码版本的可信发行 wheel。将 `WHEEL` 替换为路径，`SHA256` 替换为摘要，输出路径应尚未使用。

```sh
python server/windows/build.py build --wheel WHEEL --wheel-sha256 SHA256 --output build/server/windows-x64 --zip build/server/shiwen-server-windows-x64.zip
python server/windows/build.py verify build/server/windows-x64
```

构建脚本核对 wheel 的记录，从 wheel 获取服务端代码、SQL 和编译后的网页资源，验证[官方 CPython 3.14.11 嵌入式发行包](https://www.python.org/downloads/release/python-31411/)，安装由哈希锁定的 Windows wheel。原生启动器使用固定的[隔离搜索路径](https://docs.python.org/3.14/library/sys_path_init.html#pth-files)。如需离线复现，先准备对应版本的依赖缓存，再追加 `--offline --python-zip PYTHON_ZIP`，指定官方嵌入式压缩包。

交叉构建检查包内文件、目标架构、摘要和网页静态资源引用。在 Windows 上构建还会执行安装自检。在 Windows 下给 verify 命令添加 `--smoke` 可重复此项测试。
