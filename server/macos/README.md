# Shiwen server for Apple silicon

[简体中文](README.zh-CN.md)

Use an Apple silicon Mac. The bundled binaries target macOS 11 or later. Use a current system with security updates. Extract the full ZIP in Finder to a private, writable location. Keep the folder together. The included command runs without installing Python, a database service or a background agent.

This is a local development build with ad-hoc signatures. It has no Developer ID or notarization. Verify the archive's origin before running it. If macOS blocks the package, stop and contact the person who built it.

## Try the sample

Double-click **Demo.command**. Wait for the server to start, then open the displayed local address in your browser. The sample uses synthetic data, a temporary folder and an available loopback port. It does not open a browser, select a personal library or register a service. Press Control-C in the terminal to stop. The sample is temporary. Do not enter private data.

You can also run `./shiwen demo --port 0` in Terminal from the extracted folder. The operating system chooses an available port. To request a specific port, replace 0 with that number.

## Check the package

Run `./shiwen --check-installation` from the extracted folder. This checks the bundled files and relative links, starts temporary loopback servers and verifies web assets, HTTPS, synthetic sync, practice and restart. It requires an intact package and local loopback access. File checks detect changes. Verify the archive's origin separately.

## Start your own library

Keep data, secrets and backups outside the program directory. Use a private local folder which is not synchronized. From the extracted folder, replace the example name with your chosen file.

~~~sh
./shiwen init --db ../example-library.sqlite3
./shiwen serve --db ../example-library.sqlite3
~~~

Initialize once. For subsequent launches, use only the second command. Open the address printed in Terminal and complete setup. Stop with Control-C. The ordinary server requires an explicit existing database. The default listener is local. For network access, read `./shiwen serve --help` and configure HTTPS and a public hostname first.

| Command | Purpose |
| --- | --- |
| `./shiwen --help` | List available commands |
| `./shiwen backup --help` | Encrypted backup, recovery and schedules |
| `./shiwen gateway --help` | Model access and credentials |
| `./shiwen gateway --config ../routes.json --lang en check` | Validate a model catalog offline |

Replace `../routes.json` with your catalog file. This check reads no credentials and makes no model calls. Connectivity, model availability and rates remain unverified. To load the validated catalog, add `--model-config ../routes.json` to the server command.

The server and desktop collector are separate applications. This base package includes the web interface and server runtime. It contains no model weights or optional local inference libraries. Use the wheel with the appropriate optional dependencies for local inference.

See SHIWEN-LICENSE.txt and the licenses folder. WHEEL-SHA256 identifies the source wheel. SHA256SUMS covers regular package files and SYMLINKS.json lists relative links.
