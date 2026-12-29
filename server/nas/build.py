"""Package a verified CPython 3.12 Linux build or the standalone gateway helpers."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import tarfile
from pathlib import Path, PurePosixPath

HERE = Path(__file__).resolve().parent
ARCH = {"amd64": "x86_64", "arm64": "aarch64"}
GUIDES = ("README.md", "README.zh-CN.md")
SERVICE = ("Dockerfile", "deploy.sh", "runner.py", "update.py", *GUIDES)
GATEWAY = ("nginx_site.py", "tunnel.sh", "start", "gateway_local.py", *GUIDES)
RELAY = (
    "nginx_site.py",
    "gateway_local.py",
    "frp_origin.py",
    "frp_gateway.py",
    "RELAY.md",
    "RELAY.zh-CN.md",
)


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source(root: Path, names: tuple[str, ...]) -> dict[str, bytes]:
    items = {}
    for name in names:
        path = root / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Expected a regular input file")
        items[name] = path.read_bytes()
    return items


def service(archive: Path, checksum: str, arch: str) -> dict[str, bytes]:
    if not archive.is_file() or archive.is_symlink() or arch not in ARCH:
        raise ValueError("Invalid input")
    data = archive.read_bytes()
    if digest(data) != checksum:
        raise ValueError("Linux archive checksum mismatch")
    prefix = f"shiwen-server-linux-{ARCH[arch]}-cp312/"
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for info in tar:
            name = info.name.removeprefix(prefix)
            if (
                name == info.name
                or not name
                or not info.isfile()
                or "\\" in name
                or name.startswith("/")
                or ".." in PurePosixPath(name).parts
                or PurePosixPath(name).as_posix() != name
                or name.casefold() in seen
                or info.mode & 0o7000
            ):
                raise ValueError("Unexpected Linux package entry")
            seen.add(name.casefold())
    if not {"sha256sums", "shiwen", "runtime/target.json", "runtime/start.py"} <= seen:
        raise ValueError("Incomplete Linux package")
    return {**source(HERE, SERVICE), "ARCH": (arch + "\n").encode("ascii"), "server.tar.gz": data}


def package(folder: Path, name: str, files: dict[str, bytes]) -> Path:
    contents = dict(files)
    contents["SHA256SUMS"] = "".join(
        f"{digest(body)}  {key}\n" for key, body in sorted(files.items())
    ).encode("ascii")
    output = folder / f"{name}.tar.gz"
    with (
        output.open("xb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as gz,
        tarfile.open(fileobj=gz, mode="w|", format=tarfile.USTAR_FORMAT) as tar,
    ):
        root = tarfile.TarInfo(name)
        root.type = tarfile.DIRTYPE
        root.mode = 0o700
        tar.addfile(root)
        for key, data in sorted(contents.items()):
            info = tarfile.TarInfo(f"{name}/{key}")
            info.size = len(data)
            executable = key.endswith(".sh") or key in {
                "nginx_site.py",
                "start",
                "frp_origin.py",
                "frp_gateway.py",
            }
            info.mode = 0o700 if executable else 0o600
            tar.addfile(info, io.BytesIO(data))
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--arch", choices=sorted(ARCH))
    parser.add_argument("--server", type=Path)
    parser.add_argument("--sha256")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gateway", action="store_true")
    mode.add_argument("--relay", action="store_true")
    args = parser.parse_args()
    if args.gateway or args.relay:
        if args.arch or args.server or args.sha256:
            parser.error("Gateway and server packages are separate")
        files = source(HERE / "proxy", RELAY if args.relay else GATEWAY)
        name = "shiwen-gateway-frp" if args.relay else "shiwen-gateway"
    else:
        if not (args.arch and args.server and args.sha256):
            parser.error("Pass --server --sha256 --arch or --gateway")
        files = service(args.server, args.sha256, args.arch)
        name = "shiwen-nas-" + args.arch
    args.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    output = package(args.output, name, files)
    print(f"{digest(output.read_bytes())}  {output.name}")


if __name__ == "__main__":
    main()
