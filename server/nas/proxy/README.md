# Optional Nginx gateway

[简体中文](README.zh-CN.md)

Use for HTTPS access from other devices. This package contains no database, credentials or certificate. Replace the invalid examples with your own names. Verify the archive origin and SHA-256 and unpack it in a new private folder on the gateway. Run the site tool only on the gateway.

## Guided start for a preconfigured SSH relay

If the gateway has a private relay.json and a pinned NAS host key, run the following as an ordinary user in an interactive gateway terminal. Confirm the displayed hostname and trust all services sharing it before enabling HTTPS. Cookies can be shared across ports. For a dedicated hostname or other certificate layout, use manual setup below.

~~~sh
./start
~~~

The wizard detects a unique HTTPS hostname or IPv4 address and certificate paths, checks port 443 and prompts for gateway sudo, the NAS SSH login and NAS sudo as needed. Only on initial setup, enter the setup code at the hidden NAS prompt and set a new password. Never pass a code, key or password in the command line. The wizard checks the existing server before it changes access mode. It does not add authorized keys or save login passwords.

Use ./start check for read-only preflight, ./start status for TLS checks and ./start stop to disable this site and return to local access. SSH forwarding runs in the background. Rerun ./start after a disconnect or reboot. This mode does not register a boot service. For IPv4, the certificate must cover the IP address itself. The gateway validates the external host and origin before using a reserved internal name over SSH. No DNS entry is needed for this internal name. Local TLS verification does not test an external firewall, DNS or cellular network. Use the manual user service below if you have a dedicated persistent identity.

The distributable contains no relay settings. Place gateway_local.py next to the existing NAS deploy.sh without changing the server volume. Provision a private relay.json on the gateway, owned by its operator and mode 0600. The fields are port (existing loopback SSH relay port), host_key (verified public Ed25519 host key, type and base64 without comment), folder (NAS package directory relative to the login home), helper_hash (SHA-256 of gateway_local.py) and site_hash (SHA-256 of nginx_site.py). Verify the host key independently. Keep machine-specific settings off source control. The wizard requires Linux, Python 3.11+, SSH access, sudo and a compatible Nginx configuration.

## Manual setup requirements

- Complete initial password setup locally first. Both hosts must be trusted. Administrators on either machine can access traffic processed there.
- Use Linux, Python 3.11 or newer, an OpenSSH client, ss, systemd and a working Nginx installation. The http block must already include /etc/nginx/conf.d/*.conf. Use the root of a dedicated hostname. Review existing hostnames, wildcards, default sites and port 443 listeners first. The script checks the certificate, hostname and service locally. Certificate issuance, renewal, firewall, DNS, IPv6, provider services and existing relay configuration are outside this script. Reload Nginx after renewing certificates.
- Configure a dedicated SSH alias NAS_ALIAS under an unprivileged gateway account. Target the NAS SSH server. If a trusted local SSH relay exists on the gateway, the alias can point to that loopback relay and its existing port. Verify the NAS host fingerprint through a trusted channel. Use a dedicated restricted non-interactive identity limited to local forwarding to 127.0.0.1 port 8765 on the NAS. Exclude other forwarding, remote commands and agent forwarding. Keep your personal administrator key off the gateway and keep strict host key checks enabled.
- Use that same account for the systemd user unit. To stay connected after signing out, the user manager must remain available. Check with loginctl show-user "$USER" -p Linger. This package leaves lingering settings unchanged.

## Enable

1. On the gateway, verify the files and test the tunnel in the foreground. Use a second terminal for other work. For persistent operation, end the foreground test before using the alternative install command. Review the unit and check its status.

~~~sh
sha256sum -c SHA256SUMS
./tunnel.sh run NAS_ALIAS
~~~

~~~sh
./tunnel.sh unit NAS_ALIAS
./tunnel.sh install NAS_ALIAS
./tunnel.sh status
~~~

2. In the NAS server package directory, switch access mode. Keep your SSH connection to the NAS open. The local HTTP entry point will stop working.

~~~sh
sudo ./deploy.sh proxy library.example.invalid
~~~

3. On the gateway substitute absolute certificate chain and private key file paths for CHAIN and KEY. Use paths only. Check the tunnel and preview the site before enabling it. The install action creates a managed site, checks configuration, reloads Nginx and verifies HTTPS over local SNI. It attempts to restore the previous configuration on failure. Keep a recovery path for the existing configuration and certificates.

~~~sh
python3 -I nginx_site.py check library.example.invalid
python3 -I nginx_site.py show library.example.invalid CHAIN KEY
sudo python3 -I nginx_site.py install library.example.invalid CHAIN KEY
python3 -I nginx_site.py verify library.example.invalid
~~~

4. Open your HTTPS home page from an authorized device. Verify sign-in and certificate validity. Local checks cannot test public DNS or external routing. Keep port 18765 on the gateway loopback only. Keep this port, NAS port 8765 and the SSH relay private. Use only protected HTTPS on port 443 for public Web access and restrict source addresses where practical.

## Disable

On the gateway disable the site first, then stop the user service. For foreground mode press Ctrl+C. Only a matching site with an intact marker and checksum can be removed. The user unit file is retained.

~~~sh
sudo python3 -I nginx_site.py disable library.example.invalid
./tunnel.sh stop
~~~

On the NAS return to local mode and check status.

~~~sh
sudo ./deploy.sh local
sudo ./deploy.sh status
~~~

Keep network controls in place when reloading or disabling sites. For upstream failures check the tunnel, bind address, hostname, certificate chain and clock. Keep raw application ports private while troubleshooting.
