"""Recipient-encrypted, index-only copies of a portable AGI.

The sender pins the ciphertext digest out of band. age authenticates the
contents to the receiver but anyone with the public recipient can send.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import tempfile
from typing import BinaryIO, ContextManager

from pyrage import DecryptError, EncryptError, IdentityError, RecipientError, decrypt_io, encrypt_io, x25519

from ...runtime.file_digests import fingerprint
from ...runtime.private_storage import _fsync_directory, ensure_private_directory
from . import Backup, export, verify
from .container import BackupError, _regular_file, digest, require


def _identity(home: Path, *, create: bool = False) -> x25519.Identity:
    directory = ensure_private_directory(home / "transfer", private_root=home)
    path = directory / "identity.agekey"
    if create and not os.path.lexists(path):
        # Concurrent requests must return the same recipient. Never replace
        # an existing identity, even if unreadable or malformed.
        with tempfile.NamedTemporaryFile(dir=directory) as key:
            key.write(str(x25519.Identity.generate()).encode("ascii"))
            key.flush()
            os.fsync(key.fileno())
            try:
                os.link(key.name, path)
                _fsync_directory(directory)
            except FileExistsError:
                pass
    require(os.path.lexists(path), "transfer_identity_required")
    try:
        with _regular_file(path) as key:
            info = os.fstat(key.fileno())
            require(stat.S_IMODE(info.st_mode) == 0o600 and info.st_size <= 128, "invalid_transfer_identity")
            return x25519.Identity.from_str(key.read(128).decode("ascii"))
    except (IdentityError, UnicodeError, OSError) as exc:
        raise BackupError("invalid_transfer_identity") from exc


def prepare(home: Path) -> dict:
    return {"status": "completed", "recipient": str(_identity(home, create=True).to_public())}


class _HashedReader:
    """Pin exactly the bytes consumed by the decryptor, even on shared storage."""

    def __init__(self, handle: BinaryIO):
        self.handle = handle
        self.checksum = hashlib.sha256()

    def read(self, count: int) -> bytes:
        block = self.handle.read(count)
        self.checksum.update(block)
        return block


def _overwrite_target(path: Path) -> tuple[int, ...]:
    try:
        stamp = fingerprint(path)
    except FileNotFoundError as exc:
        raise BackupError("overwrite_target_missing") from exc
    require(stat.S_ISREG(stamp[2]), "regular_file_required")
    return stamp


def seal(run: dict, destination: Path, recipient: str, staging: Path, *,
         publication: ContextManager[None], overwrite: bool = False) -> dict:
    require(destination.name.endswith(".agi.age"), "encrypted_transfer_file_required")
    target = _overwrite_target(destination) if overwrite else None
    require(target is not None or not os.path.lexists(destination), "destination_exists")
    try:
        public = x25519.Recipient.from_str(recipient)
    except RecipientError as exc:
        raise BackupError("invalid_transfer_recipient") from exc

    # Remove the archive pin before minting the new revision. No original
    # objects are opened or published, even for a complete local archive.
    detached = dict(run)
    detached.pop("agi_archive_sha256", None)
    package = staging / "transfer.agi"
    result = export(detached, package, staging)
    require(not result["includes_archive"], "index_only_required")
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        pending = Path(directory) / "encrypted"
        checksum, size = _encrypt(package, pending, public)
        with publication:
            if target is not None:
                require(_overwrite_target(destination) == target, "overwrite_target_changed")
                os.replace(pending, destination)
            else:
                try:
                    os.link(pending, destination)
                except FileExistsError as exc:
                    raise BackupError("destination_exists") from exc
            _fsync_directory(destination.parent)
    return {**result, "sha256": checksum, "size_bytes": size}


def _encrypt(package: Path, pending: Path, public: x25519.Recipient) -> tuple[str, int]:
    with pending.open("xb+") as encrypted, package.open("rb") as plain:
        os.fchmod(encrypted.fileno(), 0o600)
        try:
            encrypt_io(plain, encrypted, [public])
        except EncryptError as exc:
            raise BackupError("transfer_encryption_failed") from exc
        encrypted.flush()
        os.fsync(encrypted.fileno())
        size = encrypted.tell()
        encrypted.seek(0)
        checksum = hashlib.sha256()
        for block in iter(lambda: encrypted.read(1024 * 1024), b""):
            checksum.update(block)
        return checksum.hexdigest(), size


def unseal(path: Path, expected: str, home: Path, staging: Path) -> tuple[Backup, int]:
    digest(expected)
    require(path.name.endswith(".agi.age"), "encrypted_transfer_file_required")
    identity = _identity(home)
    package = staging / "transfer.agi"
    with _regular_file(path) as encrypted, package.open("xb") as plain:
        os.fchmod(plain.fileno(), 0o600)
        stream = _HashedReader(encrypted)
        try:
            decrypt_io(stream, plain, [identity])
        except DecryptError as exc:
            raise BackupError("transfer_decryption_failed") from exc
        require(not encrypted.read(1) and stream.checksum.hexdigest() == expected, "transfer_sha256_mismatch")
        size = encrypted.tell()
    verified = verify(package, None, staging)
    require(not verified.metadata.get("agi_archive_sha256"), "index_only_required")
    return verified, size
