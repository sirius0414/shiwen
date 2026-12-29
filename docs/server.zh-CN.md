# 运行拾问服务端和网页

[English](server.md) · [项目首页](../README.zh-CN.md)

每个资料库只启动一个服务进程。服务端保存数据、处理新问题并提供完整网页。它可以单独运行，桌面客户端、Codex、Node.js 和模型服务都可以不安装在这台电脑上。以下命令适用于有 Python 3.11 及以上版本和 SQLite FTS5 的 macOS、Windows 或 Linux。命令中的大写文件名、示例域名和监听地址均为占位，请用自己的设置替换。

## 安装

在构建机按照[首页](../README.zh-CN.md)构建网页和 wheel。将 wheel 复制到服务端。在服务端新建一个私有工作目录，把 wheel 放在此目录下。安装时需要访问 Python 包源或已有的依赖缓存。

macOS、Linux 终端可使用以下命令。

```sh
python3 -m venv runtime
. runtime/bin/activate
python -m pip install ./shiwen-0.1.0-py3-none-any.whl
python -m shiwen demo
```

Windows PowerShell 可直接使用虚拟环境中的解释器，无需修改脚本执行策略。

```powershell
py -3 -m venv runtime
.\runtime\Scripts\python.exe -m pip install .\shiwen-0.1.0-py3-none-any.whl
.\runtime\Scripts\python.exe -m shiwen demo
```

打开终端显示的 `/demo/` 地址。浏览器访问临时样例时没有用户密码，请勿填写私人内容。按 Ctrl+C 停止。以下示例中的 `python` 均指新环境里的解释器。直接从源码运行时也可以将 `python` 换成 `uv run --locked python`。

## 创建并启动主库

服务端和恢复命令会在库文件旁保留后缀为 `.shiwen-lock` 的空文件，由操作系统管理占用状态。请保留该文件。文件存在不代表程序仍在运行。恢复前请停止服务端，用唯一文件路径访问主库，避免建立硬链接。运行中仍可创建备份。

先选择一个只有服务账户可读写的本机磁盘位置。使用本机受保护的目录和磁盘加密。在线主库保存的是脱敏后的可读资料。不要将在线数据库放入同步目录、网络共享或 Git 仓库。NAS 上运行服务时，由 NAS 进程访问本地卷，其他设备连接 HTTPS。

```sh
python -m shiwen init --db LIBRARY
python -m shiwen serve --db LIBRARY
```

`init` 仅初始化新文件。以后启动只运行 `serve`。服务端找不到原库时会停止。首次打开终端显示的网址，设置至少 12 个字符的独立密码。浏览器默认保持登录 14 天，可在设置中撤销其他浏览器。桌面设备须单独授权和撤销。共享电脑上建议在第一次启动时另加 `--setup-file FIRST_CODE_FILE`。该文件应只有服务账户可读，内容为独立随机生成的 16 到 256 个字符。完成首次设置后请从启动参数中移除该选项并妥善销毁临时文件。

- `--port PORT` 设置端口，默认 8765。
- `--demo` 可在本机服务旁另开一个独立的临时样例。退出样例可回到个人库。仅在回环直连下可用。
- `--model-config MODELS_FILE` 读取[服务端模型配置](models.zh-CN.md)。请在同一服务账户下管理模型凭据。
- `GET /health` 仅检查服务和主库能否读取。采集和提炼状态见网页。
- 学习日和同步日使用北京时间。服务主机应保持时钟准确。

## 从其他设备访问

选用可信 HTTPS 和受控网络，避免将登录入口直接开放到公共网络。先用本机回环模式完成密码设置并停止服务，也可在第一次远程启动时按提示输入设置码。无人值守的初次远程启动需要 `--setup-file FIRST_CODE_FILE`。

**服务端直接提供 HTTPS** 时，请指定本机监听 IPv4、证书对应的单个主机名、完整证书链和私钥文件。

```sh
python -m shiwen serve --db LIBRARY --host BIND_IPV4 --public-host library.invalid --cert CERTIFICATE_FILE --key PRIVATE_KEY_FILE
```

浏览器和客户端须信任证书颁发机构，访问同一个完整主机名和实际端口。请勿在参数中填写任何口令或私钥内容。

**同机反向代理终止 HTTPS** 时，仅将后端绑定到回环地址。

```sh
python -m shiwen serve --db LIBRARY --public-host library.invalid --proxy-loopback
```

代理须使用独立主机名的根路径，验证站点与 TLS，保持原始 `Host`（含非默认端口），覆盖 `X-Forwarded-Proto` 为 `https`，拒绝客户端自行指定转发信息。只信任受控的同机代理。关闭缓存，避免记录路径参数、正文、Cookie、授权头和配对码。限制请求大小和连接时间。采集批次最大 8 MiB，认证和配对最大 8 KiB，其他 JSON 请求最大 256 KiB。服务端读取请求体的时限为 60 秒。

## 持续运行和升级

用操作系统的服务管理器运行同一条 `serve` 命令。固定工作目录、解释器路径和主库位置，使用权限最小的服务账户，异常退出后有界重启。不要给同一主库启动多个进程或自动热重载。需要系统凭据库的功能必须在该账户实际可用的安全存储后端中配置。

升级前[创建加密备份并验证恢复](backup.zh-CN.md)。停止旧服务，在新环境试用新包并核验同一版本的网页。启动时会检查应用标识和模式版本并升级受支持的旧库。回退时使用升级前备份在空位置恢复。勿用旧程序强行打开更新后的主库。

网络不可达时先查服务是否运行、监听地址、端口、证书信任和代理设置。采集失败则另查[桌面连接和本机授权](client.zh-CN.md)。网页断开后，请重新连接并检查最后一次操作的保存结果。
