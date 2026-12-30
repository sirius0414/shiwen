# Shiwen NAS server

[简体中文](README.zh-CN.md)

The package includes the Web app, server and base Python dependencies. Use a dedicated Linux x86-64 or ARM64 machine with a local Docker Engine, sh, tar, sha256sum, grep and flock. Use Docker's local disk volume driver and keep live data off network shares and synchronized folders. Docker needs the digest-pinned Python 3.12 image for the first build. An offline build requires that image in the local cache.

## Verify a prerelease

Linux x86-64 prereleases include a separate `shiwen-nas-amd64.tar.gz.sigstore.json` bundle alongside the archive. Before extracting, verify the archive with GitHub CLI against the reviewed commit, main branch and signing workflow. See `docs/builds.md` at that commit in the trusted source repository. The checksums inside the archive cover the individual files.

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

The shiwen-server container uses the unless-stopped restart policy. The backup command prompts for a separate passphrase and writes a verified encrypted backup to the volume. Follow the printed instructions to copy that file to protected off-host storage. Keep the passphrase separately. Monitor capacity as backups accumulate. For recovery, use backup verify and backup --db NEW_LIBRARY restore ARCHIVE in a matching Linux release. Restore into a fresh location, verify and reauthorize access. Keep the live library intact. Verify an off-host backup before any upgrade or migration.

After an interruption, first check status. Use start for a stopped container. If the container is missing and its initialized volume is detached, run the command below with the same release. It checks the library on a read-only mount before rebuilding the container. Keep unknown, empty, damaged or busy volumes for inspection. Avoid volume deletion, Docker pruning and reinitialization during recovery.

~~~sh
sudo ./deploy.sh attach
~~~

## Updating a managed installation

Use a fresh directory for each release. Verify the SHA-256 of the **outer archive** against a trusted release before extracting or running anything. Keep the old package available. The release ID printed by the script is the SHA-256 of the **inner SHA256SUMS file**. The image tag uses its first 20 characters.

The update commands need Python 3.8+ on the Linux host and only use its standard library. Run all deployment commands from one administrator account. A root deployment also uses a shared lock directory under /run. Keep older packages, scheduled backup jobs and other Docker operators idle during the switch.

~~~sh
sha256sum -c SHA256SUMS
sudo ./deploy.sh update-check
sudo ./deploy.sh backup
~~~

Preflight builds and self-tests the candidate without stopping the active service. It checks the managed container and volume, requires a healthy current service and compares SQL files and storage initialization code in both images. It accepts identical storage definitions and one schema 17 extension pinned to both source and target digests. That extension adds local tables, indexes and triggers for API connections and extraction trials. The previous program can still read the library after rollback. Other storage changes require a separate migration.

Export the encrypted file using the instructions printed by backup. Keep the original file in the volume. On a protected second device, verify the exported copy with `./shiwen backup verify FILE` from the current server release, then compute `sha256sum FILE` on that device. Use the full active release ID for CURRENT, the original basename for BACKUP and the exported copy's lowercase SHA-256 for SHA256. The script checks the local file's type, permissions, header, age (at most 24 hours) and digest.

Run the update in an interactive terminal. When prompted, enter the backup passphrase locally. Keep it out of commands, environment variables and logs. While the existing service stays online, the script copies the encrypted archive to a private temporary directory and checks its digest. The candidate tests a restore in memory with networking disabled. Only the checked file is mounted read-only. Allow temporary disk space for one encrypted copy and free memory for a restored library. If verification fails, the script stops before switching. Keep the encrypted off-host copy.

~~~sh
sudo ./deploy.sh update CURRENT BACKUP SHA256
sudo ./deploy.sh status
~~~

Schedule a short outage. The old server stops before a read-only database check and candidate startup. Both use the same volume, loopback port and access settings. Only one server may run. Startup or readiness failure triggers an attempt to restart the previous program. After success, check your existing Web entry point, sign-in and device synchronization. Then run **one** of these commands from the candidate directory.

~~~sh
sudo ./deploy.sh finalize-update
sudo ./deploy.sh undo-update
~~~

Finalizing removes the stopped predecessor. Undo restarts it and removes the stopped candidate. Both retain all writes to the library, gateway settings and backups. Neither restores a database snapshot. `rollback` only undoes an access-mode change.

After a disconnect, the handover may still be running. Wait for the deployment lock to clear and inspect status and container names first. When a verified pair remains, use undo-update to recover the previous version. Avoid manual starts, volume removal, pruning and concurrent changes. If the pair cannot be verified, keep the containers and volume for inspection. After finalization use the new package for attach. The volume label records its original release, and a private marker records the last confirmed version.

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
