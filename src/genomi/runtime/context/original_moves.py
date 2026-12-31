"""Recoverable same-filesystem relocation of user-selected originals.

The authority lock serializes registry readers. An interrupted rename batch is
rolled back until the commit marker is durable, then metadata is rolled forward.
Only metadata is written to the journal. Original bytes never enter it.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path
import sys

from ..paths import ORIGINALS, genomi_data_root
from ..private_storage import atomic_write_private_json, read_private_json, _fsync_directory
from .storage import save_context_and_registry

JOURNAL = ".originals-transaction.json"


class MoveError(ValueError):
    """Safe reason codes only. Filesystem exceptions can contain personal data."""


def rename_exclusive(source: Path, destination: Path) -> None:
    """Require kernel-enforced no-replace. Never use a cross-device fallback."""
    if os.name == "nt":
        os.rename(source, destination)
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(source), os.fsencode(destination)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        status = libc.renamex_np(src, dst, 0x00000004)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        status = libc.renameat2(-100, src, -100, dst, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise MoveError("exclusive_rename_unavailable")
    if status:
        code = ctypes.get_errno()
        if code == errno.EXDEV:
            raise MoveError("cross_device_move")
        if code in (errno.EEXIST, errno.ENOTEMPTY):
            raise MoveError("destination_occupied")
        raise OSError(code, os.strerror(code))


def signature(path: Path) -> list[int]:
    stat = path.lstat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]


def recover_original_moves(root=None) -> None:
    """Called only under the registry authority lock, including after restart."""
    home = genomi_data_root(root).resolve()
    journal = home / JOURNAL
    if not journal.exists():
        return
    state = read_private_json(journal)
    for entry in reversed(state["moves"]):
        src, dst = Path(entry["src"]), Path(entry["dst"])
        if (dst.parent.resolve().parent != home / ORIGINALS or dst.name != src.name
                or dst.parent != dst.parent.resolve() or not src.is_absolute()
                or src.is_relative_to(home) or home.is_relative_to(src)):
            raise MoveError("invalid_move_journal")
        if state["committed"]:
            if signature(dst) != entry["identity"]:
                raise MoveError("moved_original_changed")
        elif os.path.lexists(dst) and signature(dst)[:2] == entry["identity"][:2]:
            if os.path.lexists(src):
                raise MoveError("move_recovery_required")
            rename_exclusive(dst, src)
            _fsync_directory(src.parent)
            _fsync_directory(dst.parent)
    if state["committed"]:
        for name, doc in state["manifests"].items():
            path = Path(name)
            if path.name != "members.json" or path.resolve().parent.parent != home:
                raise MoveError("invalid_move_journal")
            atomic_write_private_json(path, doc, private_root=home)
        # Recovery can run in a different session. Never restore the initiating
        # session's grants into the caller's context.
        from .storage import load_context
        context = load_context(root)
        registry = state["registry"]
        for key in context.get("agis", {}):
            if key in registry["agis"]:
                context["agis"][key] = registry["agis"][key]
        save_context_and_registry(context, registry, root)
    journal.unlink()
    _fsync_directory(home)


def relocate(moves, manifests, registry) -> None:
    home = genomi_data_root().resolve()
    journal = home / JOURNAL
    state = dict(moves=moves, manifests=manifests, registry=registry, committed=False)
    atomic_write_private_json(journal, state, private_root=home)
    try:
        for entry in moves:
            src, dst = Path(entry["src"]), Path(entry["dst"])
            if dst.parent.resolve() != dst.parent or src.resolve() != src or signature(src) != entry["identity"]:
                raise MoveError("original_changed")
            rename_exclusive(src, dst)
            if signature(dst) != entry["identity"]:
                raise MoveError("original_changed")
        for directory in {Path(entry[key]).parent for entry in moves for key in ("src", "dst")}:
            _fsync_directory(directory)
        state["committed"] = True
        atomic_write_private_json(journal, state, private_root=home)
    finally:
        recover_original_moves()
