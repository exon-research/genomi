"""Where the keys of sealed stores are kept.

A key never sits beside the store it opens. On a machine with an operating
system keyring the key lives there. On a machine without one it lives in a
private key file under Genomi's data root, so a copy of the store alone still
cannot be read.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import os
import secrets
import sys
import threading
from pathlib import Path
from typing import Any

from .paths import genomi_data_root
from .private_storage import PRIVATE_FILE_MODE, ensure_private_directory, refuse_symlink

KEY_BYTES = 32
OS_KEYRING = "os_keyring"
KEY_FILE = "key_file"

_KEYRING_SERVICE = "org.genomi.sealed-store"
_KEY_DIRECTORY = "store-keys"
# Keyrings the operating system itself protects. A plaintext or null keyring is not one.
_NATIVE_KEYRINGS = {
    "darwin": ("keyring.backends.macOS",),
    "win32": ("keyring.backends.Windows",),
}
_OTHER_NATIVE_KEYRINGS = ("keyring.backends.SecretService", "keyring.backends.kwallet")
_KNOWN: dict[str, tuple[bytes, str]] = {}
_GUARD = threading.Lock()


def find_key(key_id: str) -> tuple[bytes, str] | None:
    """The key with this id and where it is kept, or nothing when this machine does not hold it."""
    with _GUARD:
        known = _KNOWN.get(key_id)
        if known is None:
            known = _from_keyring(key_id) or _from_key_file(key_id)
            if known is not None:
                _KNOWN[key_id] = known
        return known


def create_key(key_id: str | None = None) -> tuple[str, bytes, str]:
    """A new key, under a new id unless one is given, kept in the keyring when the machine has one."""
    key_id, key = key_id or secrets.token_hex(16), secrets.token_bytes(KEY_BYTES)
    with _GUARD:
        storage = OS_KEYRING if _to_keyring(key_id, key) else _to_key_file(key_id, key)
        _KNOWN[key_id] = (key, storage)
    return key_id, key, storage


def forget_key(key_id: str) -> None:
    """Remove a key whose store is gone."""
    with _GUARD:
        _KNOWN.pop(key_id, None)
        backend = _native_keyring()
        if backend is not None:
            with contextlib.suppress(Exception):
                backend.delete_password(_KEYRING_SERVICE, key_id)
        with contextlib.suppress(OSError):
            _key_file(key_id).unlink()


def _native_keyring() -> Any | None:
    try:
        import keyring
    except ImportError:
        return None
    try:
        backend = keyring.get_keyring()
    except Exception:
        return None
    native = _NATIVE_KEYRINGS.get(sys.platform, _OTHER_NATIVE_KEYRINGS)
    return backend if type(backend).__module__ in native else None


def _from_keyring(key_id: str) -> tuple[bytes, str] | None:
    backend = _native_keyring()
    if backend is None:
        return None
    try:
        key = _decoded(backend.get_password(_KEYRING_SERVICE, key_id))
    except Exception:
        return None
    return (key, OS_KEYRING) if key else None


def _to_keyring(key_id: str, key: bytes) -> bool:
    """Whether the keyring took the key and gives it back."""
    backend = _native_keyring()
    if backend is None:
        return False
    try:
        backend.set_password(_KEYRING_SERVICE, key_id, base64.urlsafe_b64encode(key).decode("ascii"))
        return _decoded(backend.get_password(_KEYRING_SERVICE, key_id)) == key
    except Exception:
        return False


def _key_file(key_id: str) -> Path:
    return genomi_data_root() / _KEY_DIRECTORY / f"{key_id}.key"


def _from_key_file(key_id: str) -> tuple[bytes, str] | None:
    path = _key_file(key_id)
    try:
        refuse_symlink(path)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except (OSError, ValueError):
        return None
    with os.fdopen(descriptor, "rb") as handle:
        key = _decoded(handle.read(128).decode("ascii", "replace"))
    return (key, KEY_FILE) if key else None


def _to_key_file(key_id: str, key: bytes) -> str:
    path = _key_file(key_id)
    ensure_private_directory(path.parent, private_root=genomi_data_root())
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, PRIVATE_FILE_MODE), "wb") as handle:
        handle.write(base64.urlsafe_b64encode(key))
        handle.flush()
        os.fsync(handle.fileno())
    # The key must outlast a power cut at least as surely as the store it opens.
    with contextlib.suppress(OSError):
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    return KEY_FILE


def _decoded(value: object) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        key = base64.urlsafe_b64decode(value.encode("ascii"))
    except (binascii.Error, ValueError):
        return None
    return key if len(key) == KEY_BYTES else None
