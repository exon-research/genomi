"""Genomi for local genome analysis and evidence through MCP."""

from typing import TYPE_CHECKING

from ._python_api import PYTHON_HELP as _PYTHON_HELP

__doc__ = _PYTHON_HELP

if TYPE_CHECKING:
    from .active_genome_index.haplotypes import project_haplotypes
    from .callsets import Callsets
    from .panel import GenotypePanel
    from .runtime.liftover import LocalChainPair
    from .tables import GenomeTables
    from .variant_windows import VariantWindows

__all__ = [
    "Callsets",
    "GenomeTables",
    "GenotypePanel",
    "LocalChainPair",
    "VariantWindows",
    "project_haplotypes",
    "__version__",
]
__version__ = "0.1.0"


def __getattr__(name: str):
    if name == "project_haplotypes":
        from .active_genome_index.haplotypes import project_haplotypes

        return project_haplotypes
    if name == "Callsets":
        from .callsets import Callsets

        return Callsets
    if name == "GenomeTables":
        from .tables import GenomeTables

        return GenomeTables
    if name == "GenotypePanel":
        from .panel import GenotypePanel

        return GenotypePanel
    if name == "LocalChainPair":
        from .runtime.liftover import LocalChainPair

        return LocalChainPair
    if name == "VariantWindows":
        from .variant_windows import VariantWindows

        return VariantWindows
    raise AttributeError(name)


def __dir__():
    return sorted({*globals(), *__all__})
