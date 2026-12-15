"""Internal API for the opt-in, lossless Active Genome Index archive.

The caller owns session approval and registration of the returned manifest
digest. Nothing in this package runs during ordinary lightweight indexing.
"""

from .intake import capture
from .maintenance import collect, ensure_lease
from .objects import ArchiveError
from .recovery import import_objects, iter_objects, restore
from .streams import audit, iter_bytes

__all__ = [
    "ArchiveError",
    "audit",
    "capture",
    "collect",
    "ensure_lease",
    "import_objects",
    "iter_bytes",
    "iter_objects",
    "restore",
]
