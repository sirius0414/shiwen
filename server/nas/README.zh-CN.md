# 拾问 NAS 服务端

[English](README.md)

安装包包含 Web 应用、服务端和基础 Python 依赖。需要 Linux x86-64 或 ARM64、普通本机 Docker Engine、sh、tar、sha256sum、grep、flock。使用 Docker 默认本地磁盘数据卷，避免网络共享和同步盘。首次构建时 Docker 需要取得 Dockerfile 固定摘要的 Python 3.12 基础镜像。仅当本机已有该镜像时才可能全程离线。

## 首次安装

从可信渠道核对整个压缩包的 SHA-256 后解压到新目录。进入内层目录，审阅脚本。以下示例适用于通过 sudo 使用 Docker 的账户。不要把密码、设置码、令牌或密钥放进命令行。

~~~sh
sha256sum -c SHA256SUMS
sudo ./deploy.sh check
sudo ./deploy.sh install
sudo ./deploy.sh status
sudo ./deploy.sh setup-code
~~~

check 校验本机 Docker、处理器、文件和命名冲突。install 先在无外网、无个人数据卷的临时容器中自检，再确认端口并初始化空库。脚本固定使用本机 Docker socket。它不会改动 SSH、防火墙或反向代理。同版本已运行时重复执行 install 会检查服务并保留数据。脚本拒绝覆盖其他版本、陌生容器和已有数据卷。

服务使用宿主机网络，仅监听 127.0.0.1 的 8765 端口，不使用端口映射。请在可信的独享主机上运行。服务进程使用 UID 65532，根文件系统只读，持久数据存放在名为 shiwen-library 的卷中。Docker 管理员可以访问数据卷。请加密磁盘并限制管理员权限。

## 首次登录

在电脑的 SSH 客户端为 NAS 连接添加本地端口转发。本地地址和远端目标均填 127.0.0.1，端口均填 8765。使用 OpenSSH 时，把 NAS_ALIAS 换成可登录的主机别名，在电脑上执行并保持连接。

~~~sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 NAS_ALIAS
~~~

在该电脑打开 [本机入口](http://127.0.0.1:8765/)，输入交互终端显示的设置码，设置 12 至 256 个字符的独立密码。设置码仅首次有效，请勿截屏或转发。未完成初始设置时可重新运行 setup-code。关闭浏览器、SSH 窗口或采集器不会停止 NAS 服务。重新访问时需要重新建立隧道。

## 运行、故障恢复与备份

~~~sh
sudo ./deploy.sh status
sudo ./deploy.sh stop
sudo ./deploy.sh start
sudo ./deploy.sh backup
~~~

容器名为 shiwen-server，按 unless-stopped 策略重启。backup 交互式收取独立密语，在卷内创建已加密并校验的备份。按终端提示将加密文件另存到受保护的异机位置。备份不会自动清理，须检查剩余容量。密语分开保存。恢复时用同版本 Linux 服务端的 backup verify 和 backup --db NEW_LIBRARY restore ARCHIVE，在新位置恢复、检查并重新授权。不要覆盖在线库。程序版本迁移需先核验异机备份，脚本不会自动升级。

若 SSH 中断，请先执行 status。已有容器但停止时用 start。若同版本容器丢失而卷已初始化且没有关联容器，使用以下命令。它会在只读挂载下核对库和版本，确认后才重建容器。未知卷、空卷、损坏的卷或被占用的卷应保留并人工检查。切勿用删除卷、清理 Docker 或新建空库排错。

~~~sh
sudo ./deploy.sh attach
~~~

## 可选的 HTTPS 网关

需要手机或远程设备访问时，先完成本机设密。准备独立域名、可信证书和受信任的网关到 NAS 的专用 SSH 隧道。按单独提供的网关说明操作，将下列示例域名替换为实际小写域名。

~~~sh
sudo ./deploy.sh proxy library.example.invalid
~~~

此时服务仍只监听本机，要求匹配的 Host 和 HTTPS 转发头。原本机 HTTP 入口将不可用。该模式信任 NAS 回环接口，不能将原始 HTTP 端口、转发端口或 Docker socket 对外暴露。先在网关停用站点和隧道，再用 local 恢复本机入口。若切换中断，可用 rollback 撤销最近一次入口切换。该命令不回退数据库。

~~~sh
sudo ./deploy.sh local
sudo ./deploy.sh rollback
~~~

两条命令按故障情况二选一。服务器初始为空库，不含私人资料、模型凭据、付费调用、订阅账户和可选向量推理模型。基础流程可以独立运行。新对话还需单独授权和配置采集来源。需要操作系统凭据库的功能在该容器内未配置。

## 从源码制包

先用 server/linux/build.py 构建同架构 CPython 3.12 归档，独立核对其摘要。以下命令从 server/nas 运行，输出目录内不能包含同名文件。

~~~sh
python3 -I -B build.py --server LINUX_ARCHIVE --sha256 EXPECTED_SHA256 --arch amd64 --output OUTPUT
python3 -I -B build.py --gateway --output OUTPUT
~~~

ARM64 使用 arm64。打包脚本只收录列出的程序和说明文件。
