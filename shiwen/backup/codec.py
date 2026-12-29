"""Versioned authenticated records for streaming a portable backup."""

from __future__ import annotations

import json
import secrets
import struct
import unicodedata
from collections.abc import Iterator
from typing import BinaryIO

from argon2.exceptions import HashingError
from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# The format version pins the KDF parameters, encoding and cipher suite.
_MAGIC = b"SHIWEN\x01"
_HEADER = struct.Struct(">7s16s8s")
_FRAME = struct.Struct(">cI")
_MAX_PAYLOAD = 16 * 1024 * 1024
_TAG_SIZE = 16


class BackupError(Exception):
    """A public failure code, safe to display without driver details or paths."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def check_phrase(phrase: str) -> None:
    if (
        not isinstance(phrase, str)
        or len(phrase) > 256
        or len(phrase.strip()) < 12
        or any(unicodedata.category(ch) in {"Cc", "Cs"} for ch in phrase)
    ):
        raise BackupError("backup_passphrase")


def _cipher(phrase: str, salt: bytes) -> AESGCM:
    check_phrase(phrase)
    try:
        key = hash_secret_raw(
            phrase.encode("utf-8"),
            salt,
            time_cost=3,
            memory_cost=65536,
            parallelism=4,
            hash_len=32,
            type=Type.ID,
            version=19,
        )
    except (HashingError, UnicodeError):
        raise BackupError("backup_passphrase") from None
    return AESGCM(key)


def encode(value: object) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    except (TypeError, ValueError, RecursionError):
        raise BackupError("backup_data") from None


class Writer:
    def __init__(self, stream: BinaryIO, phrase: str) -> None:
        self.stream = stream
        self.prefix = secrets.token_bytes(8)
        salt = secrets.token_bytes(16)
        self.cipher = _cipher(phrase, salt)
        self.header = _HEADER.pack(_MAGIC, salt, self.prefix)
        self.counter = 0
        stream.write(self.header)

    def write(self, kind: bytes, payload: bytes) -> None:
        if len(payload) > _MAX_PAYLOAD or self.counter >= 2**32:
            raise BackupError("backup_too_large")
        nonce = self.prefix + self.counter.to_bytes(4, "big")
        frame = _FRAME.pack(kind, len(payload) + _TAG_SIZE)
        ciphertext = self.cipher.encrypt(nonce, payload, self.header + frame)
        self.stream.write(frame)
        self.stream.write(ciphertext)
        self.counter += 1


def _read(stream: BinaryIO, length: int) -> bytes:
    data = stream.read(length)
    if len(data) != length:
        raise BackupError("backup_invalid")
    return data


def records(stream: BinaryIO, phrase: str) -> Iterator[tuple[bytes, list]]:
    """Authenticate each bounded frame before decoding it, including a mandatory footer."""
    header = _read(stream, _HEADER.size)
    magic, salt, prefix = _HEADER.unpack(header)
    if magic != _MAGIC:
        raise BackupError("backup_format")
    cipher = _cipher(phrase, salt)
    for counter in range(2**32):
        frame = _read(stream, _FRAME.size)
        kind, length = _FRAME.unpack(frame)
        if not _TAG_SIZE < length <= _MAX_PAYLOAD + _TAG_SIZE:
            raise BackupError("backup_invalid")
        if kind not in ((b"H",) if counter == 0 else (b"R", b"E")):
            raise BackupError("backup_invalid")
        nonce = prefix + counter.to_bytes(4, "big")
        try:
            clear = cipher.decrypt(nonce, _read(stream, length), header + frame)
            value = json.loads(clear.decode("utf-8"))
        except (InvalidTag, ValueError, RecursionError):
            raise BackupError("backup_invalid") from None
        if not isinstance(value, list) or (kind == b"E" and stream.read(1)):
            raise BackupError("backup_invalid")
        yield kind, value
        if kind == b"E":
            return
    raise BackupError("backup_invalid")
