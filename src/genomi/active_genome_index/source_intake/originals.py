"""Coordinate managed imports and relocation of their original files."""

from contextlib import ExitStack, contextmanager
import hashlib
import os
from pathlib import Path

from ...runtime.paths import genomi_data_root
from ...runtime.private_storage import ensure_private_directory
from .._agi_schema import _active_genome_index_build_lock


@contextmanager
def hold_originals(paths):
    """Acquire in deterministic order before project or registry locks.

    The same input may participate in multiple different projects. Lock
    privately by path so a move cannot race another project's publication.
    """
    home = genomi_data_root().resolve()
    folder = ensure_private_directory(home / ".intake-locks", private_root=home)
    keys = {hashlib.sha256(os.fsencode(Path(path).resolve())).hexdigest() for path in paths}
    with ExitStack() as locks:
        for key in sorted(keys):
            locks.enter_context(_active_genome_index_build_lock(folder / key))
        yield
