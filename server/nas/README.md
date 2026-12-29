# Shiwen NAS server

[简体中文](README.zh-CN.md)

The package includes the Web app, server and base Python dependencies. Use a dedicated Linux x86-64 or ARM64 machine with a local Docker Engine, sh, tar, sha256sum, grep and flock. Use Docker's local disk volume driver and keep live data off network shares and synchronized folders. Docker needs the digest-pinned Python 3.12 image for the first build. An offline build requires that image in the local cache.

## Install

Verify the outer archive against a trusted SHA-256, extract it into a new directory, review the scripts and enter the extracted folder. These examples assume Docker requires sudo. Keep passwords, setup codes, tokens and keys off command lines.

~~~sh
sha256sum -c SHA256SUMS
sudo ./deploy.sh check
sudo ./deploy.sh install
sudo ./deploy.sh status
sudo ./deploy.sh setup-code
~~~

The check inspects local Docker access, CPU, files and name collisions. Installation runs a self-test with external networking disabled and no personal volume, checks the port and initializes an empty library. The script targets the local Docker socket. SSH, firewall and reverse proxy configuration remain unchanged. Running install again for a running instance of the same release checks status and preserves the instance. The installer refuses to overwrite unrelated containers, different releases and existing volumes.

On a trusted dedicated host the service uses host networking and binds only to 127.0.0.1 on port 8765. There are no published Docker ports. The server runs as UID 65532 with a read-only root filesystem. Its persistent volume is shiwen-library. Docker administrators have access to this volume. Encrypt the disk and limit administrative access.

## First sign-in

Add a local port forward to the NAS connection on your computer. Set both addresses to 127.0.0.1 and both ports to 8765. With OpenSSH replace NAS_ALIAS with a working SSH alias and keep the following command running on your computer.

~~~sh
ssh -NT -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 NAS_ALIAS
~~~

Open the [local entrance](http://127.0.0.1:8765/) on that computer. Enter the setup code shown in the interactive terminal and set a unique password of 12 to 256 characters. Keep the code out of screenshots and messages. It works only for initial setup. To see it again before setup, run setup-code. Closing SSH, the browser or the collector leaves the NAS service running. Reconnect the tunnel to access it again.

## Operation, recovery and backups

~~~sh
sudo ./deploy.sh status
sudo ./deploy.sh stop
sudo ./deploy.sh start
sudo ./deploy.sh backup
~~~

The shiwen-server container uses the unless-stopped restart policy. The backup command prompts for a separate passphrase and writes a verified encrypted backup to the volume. Follow the printed instructions to copy that file to protected off-host storage. Keep the passphrase separately. Monitor capacity as backups accumulate. For recovery, use backup verify and backup --db NEW_LIBRARY restore ARCHIVE in a matching Linux release. Restore into a fresh location, verify and reauthorize access. Keep the live library intact. Verify an off-host backup before migrations. There is no automatic upgrade.

After an interruption, first check status. Use start for a stopped container. If the container is missing and its initialized volume is detached, run the command below with the same release. It checks the library on a read-only mount before rebuilding the container. Keep unknown, empty, damaged or busy volumes for inspection. Avoid volume deletion, Docker pruning and reinitialization during recovery.

~~~sh
sudo ./deploy.sh attach
~~~

## Optional HTTPS gateway

Finish setup locally before enabling access from phones or remote devices. Prepare a dedicated DNS name, trusted certificate and dedicated SSH tunnel from a trusted gateway to the NAS. Follow the separate gateway instructions. Replace the example domain with your lowercase DNS name.

~~~sh
sudo ./deploy.sh proxy library.example.invalid
~~~

The server still listens on loopback. It requires the matching Host and HTTPS forwarding header. The original HTTP entry point stops working. This mode trusts local processes. Never expose the raw HTTP or forwarded ports or the Docker socket. Disable the site and tunnel on the gateway before switching back to local. To undo an interrupted mode change, use rollback. This does not roll back data.

~~~sh
sudo ./deploy.sh local
sudo ./deploy.sh rollback
~~~

Use only the command appropriate to your situation. The initial library is empty. Personal data, model credentials, paid calls, subscription accounts and optional vector inference models are excluded. The core service runs independently. Authorize and configure collection sources separately. Features requiring OS credential storage are unconfigured in this container.

## Build from source

Build a matching CPython 3.12 archive using server/linux/build.py and verify its digest independently. From server/nas run the following commands with unused output filenames.

~~~sh
python3 -I -B build.py --server LINUX_ARCHIVE --sha256 EXPECTED_SHA256 --arch amd64 --output OUTPUT
python3 -I -B build.py --gateway --output OUTPUT
~~~

Use arm64 on ARM64. Only listed program and guide files enter the package.
