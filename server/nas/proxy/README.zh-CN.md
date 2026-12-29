# 可选的 Nginx 网关

[English](README.md)

仅在需要 HTTPS 跨设备访问时使用。此包不含数据库、密钥和证书。示例中的域名和别名无效，请替换。先核对压缩包来源及 SHA-256，将它解压到网关主机上新的私有目录。不要在 NAS 上执行站点脚本。

## 已预配 SSH 中转时的一键启动

若网关已放好私有 relay.json 并固定 NAS 主机公钥，在网关的普通用户交互终端执行下列命令。开放 HTTPS 前请确认显示的主机和该主机下的所有服务均可信。同一主机其他端口上的服务也可能收到会话 Cookie。需要独立域名或使用其他证书布局时，参阅下方手动模式。

~~~sh
./start
~~~

脚本自动识别现有站点共用的唯一 HTTPS 域名或 IPv4 地址及证书路径，检查 443 端口，按需提示网关 sudo、NAS SSH 登录和 NAS sudo 验证。首次设密时，在 NAS 的隐藏输入提示中填写设置码并新建密码。不要将设置码、密码或密钥作为命令行参数。脚本会核对原有服务，再切换访问方式。不会添加 SSH 授权公钥或保存登录密码。

可用 ./start check 只读预检，./start status 检查 HTTPS，./start stop 停用受管站点并恢复本机访问。转发常驻后台，断线或重启后重新运行 ./start。引导模式不会注册开机启动服务。使用 IPv4 时，证书必须直接覆盖该地址。网关在校验外部地址和请求来源后，使用保留的内部主机名访问 NAS。无须把内部名称写入 DNS。本机 HTTPS 校验不覆盖公网防火墙、DNS 或移动网络。拥有专用长期登录身份时，可使用下方的手动用户服务方案。

分发包不含机器配置。将 gateway_local.py 放在 NAS 上已有的 deploy.sh 旁边，保留原数据卷。网关的 relay.json 归操作账户所有，权限为 0600。字段包括 port（现有 SSH 中转回环端口）、host_key（已核验的 Ed25519 主机公钥类型和 Base64 文本，不带备注）、folder（相对 NAS 登录用户主目录的安装目录）、helper_hash（gateway_local.py 的 SHA-256）和 site_hash（nginx_site.py 的 SHA-256）。请经独立渠道核对主机公钥，机器配置不进源码库。引导模式需要 Linux、Python 3.11 或更高版本、SSH 访问权限、sudo 和兼容的 Nginx 配置。

## 手动模式前提

- NAS 已在本机模式完成初次设密。网关和 NAS 均须可信。具有主机管理权限的人员能接触流经该主机的数据。
- 网关运行 Linux、Python 3.11 或更新版本、OpenSSH 客户端、ss、systemd 和已工作的 Nginx。主配置的 http 区块须已加载 /etc/nginx/conf.d/*.conf。站点使用独立域名根路径。先检查站点名称、通配符、默认站点和现有 443 监听兼容性。脚本会在本机验证证书、域名和服务。脚本不会申请证书、修改防火墙、变更 DNS、启用 IPv6、开通新服务或调整已有转发。请自行维护证书续期和 Nginx 重载。
- 为网关上的普通账户准备一个专用 SSH 别名 NAS_ALIAS。它的目标是 NAS 的 SSH 服务。如果网关已有可信的本机 SSH 中转，可让别名连接中转的回环地址及既有端口。必须通过可信渠道核对 NAS 主机指纹。仅使用可无人值守登录的专用受限身份，允许的目标限于 NAS 本机 127.0.0.1 的 8765 端口。禁止附加转发、远程命令和代理转发。不要把自己的管理员私钥复制到网关。不要关闭主机指纹检查。
- 用同一账户维护用户服务。长期后台运行需要退出 SSH 后仍可用的 systemd 用户管理器。先用 loginctl show-user "$USER" -p Linger 核实。脚本不会修改用户驻留设置。

## 启用顺序

1. 在网关运行以下命令。run 会保持前台连接，适合先验证。在另一个终端继续操作。需要托管时，先结束前台连接，再用 install 替代 run。用户服务启用后以 status 检查。

~~~sh
sha256sum -c SHA256SUMS
./tunnel.sh run NAS_ALIAS
~~~

~~~sh
./tunnel.sh unit NAS_ALIAS
./tunnel.sh install NAS_ALIAS
./tunnel.sh status
~~~

2. 在 NAS 的服务端安装目录切换模式。此时本机 HTTP 入口停用。请保留 NAS 的 SSH 终端。

~~~sh
sudo ./deploy.sh proxy library.example.invalid
~~~

3. 回到网关。用实际证书链及私钥的绝对路径替换 CHAIN 和 KEY。命令只接受文件路径。先检查，再预览。install 会新建受管站点，检查 Nginx 配置，重载并通过本机 SNI 验证 HTTPS。变更失败时尝试恢复。保留原有域名、证书配置和服务的恢复方式。

~~~sh
python3 -I nginx_site.py check library.example.invalid
python3 -I nginx_site.py show library.example.invalid CHAIN KEY
sudo python3 -I nginx_site.py install library.example.invalid CHAIN KEY
python3 -I nginx_site.py verify library.example.invalid
~~~

4. 通过获准设备打开实际域名的 HTTPS 首页，确认登录和证书有效。服务器本机验证不会检查公网 DNS 或外部路由。网关本机转发仅限 127.0.0.1 的 18765 端口。请勿公开该端口、NAS 的 8765 端口或 NAS 的 SSH 中转端口。公网入口仅需受保护的 HTTPS 443，优先限制来源。

## 停用

在网关先停用站点，再停止用户服务。前台运行时用 Ctrl+C。站点脚本仅删除匹配域名、标记和摘要的受管文件。服务脚本保留用户服务文件。

~~~sh
sudo python3 -I nginx_site.py disable library.example.invalid
./tunnel.sh stop
~~~

在 NAS 恢复本机模式并检查服务。

~~~sh
sudo ./deploy.sh local
sudo ./deploy.sh status
~~~

站点的停用与重载不可替代网络层隔离。上游异常时先核对隧道、监听地址、域名、证书链及时间。不要将源端口开放到公网排障。
