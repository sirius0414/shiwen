# Shiwen over an existing frp connection

Run this command once in each preconfigured host's ordinary user terminal. Start on the NAS, wait until ready and repeat on the gateway.

~~~sh
~/shiwen-gateway/start
~~~

Only the NAS prompts for the Shiwen setup code and a new password. A sudo prompt asks for the local system password on that host. The gateway uses its existing HTTPS certificate and prints the browser address. A systemd user service on the NAS maintains the relay. The gateway needs no SSH login to the NAS.

Use start check to check prerequisites and start status for runtime checks. To turn off external access use start stop first on the gateway and then on the NAS. Use the full path above. Stopping only one side may interrupt external access. Keep the library, setup code and private key off the gateway.

## Changing the gateway HTTPS port

Set the integer `https_port` in the gateway's private link.json. It defaults to 443. You can also choose a free port from 1024 through 65535 distinct from the relay port. Preserve the existing `port` on both hosts. Verify `tool_hash` when updating the scripts. Run the command above only on the gateway. It can migrate an exact match for its managed 443 site and restores the previous configuration on verification failure. For a switch between two custom ports, first run start stop with the existing gateway settings.

Allow inbound TCP for the selected port from the intended sources. After the gateway's local check, open the printed HTTPS URL from another network. Include the custom port and update your bookmarks and client server address.

## Provisioning and migration

This package contains software and documentation. Retain machine settings and manage keys securely during migration. Extracting the package does not publish the service.

- Both hosts require Linux, Python 3.11+ and frp 0.68.x. Select a free TCP port permitted by frps. Bind proxies only to 127.0.0.1, require TLS transport and keep internal ports off public interfaces.
- Install Shiwen and run the existing frpc service on the NAS. Use top-level dotted TOML connection settings, token authentication and explicit TLS. A separate process reuses connection settings at startup through an anonymous memory file. It leaves the original configuration intact. The service operator must have authorized access to these settings. Persistent operation requires a systemd user manager that remains available after sign-out.
- On the NAS point start to frp_origin.py. Place gateway_local.py next to the original deploy.sh. Provision a dedicated TLS server certificate for origin.shiwen.invalid. Keep origin.key on the NAS with mode 0600. Provision origin.crt on both hosts via a trusted channel. Coordinate rotation before expiration.
- On the gateway point start to frp_gateway.py and keep nginx_site.py in the same directory. Use a unique existing certificate and address combination, an Nginx http block including conf.d and an available HTTPS port. The certificate must cover the actual browser address. Reuse an address only if services on its other ports are trusted. Firewalls and cloud access rules affect external reachability.
- Use mode 0700 for program directories. Each private link.json supplies port and the SHA-256 digest of the origin certificate file as pin. On the NAS supply folder relative to the login home and helper_hash for gateway_local.py. On the gateway supply tool_hash for nginx_site.py and host_hash for the public hostname or IPv4 text. Use lowercase hexadecimal SHA-256. Keep machine settings, certificates and keys out of source control.
