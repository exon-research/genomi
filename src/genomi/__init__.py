"""Genomi for local genome analysis.

Callsets compares indexed VCFs and BED masks directly in Python. GenomeTables
joins sites and exports annotation and score evidence for one approved genome.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .callsets import Callsets
    from .tables import GenomeTables

__all__ = ["Callsets", "GenomeTables", "__version__"]
__version__ = "0.1.0"


def __getattr__(name: str):
    if name == "Callsets":
        from .callsets import Callsets

        return Callsets
    if name == "GenomeTables":
        from .tables import GenomeTables

        return GenomeTables
    raise AttributeError(name)


def __dir__():
    return sorted({*globals(), *__all__})
