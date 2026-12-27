"""Genomi for local genome analysis.

GenotypePanel streams multi-sample VCFs or shares temporary NumPy arrays.
Callsets compares indexed VCFs and BED masks directly in Python. GenomeTables
joins sites and exports annotation and score evidence for one approved genome.
project_haplotypes applies diploid VCF observations to a supplied reference.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .active_genome_index.haplotypes import project_haplotypes
    from .callsets import Callsets
    from .panel import GenotypePanel
    from .tables import GenomeTables

__all__ = [
    "Callsets",
    "GenomeTables",
    "GenotypePanel",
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
    raise AttributeError(name)


def __dir__():
    return sorted({*globals(), *__all__})
