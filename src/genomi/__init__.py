"""Genomi provides genome evidence through MCP and a local Python library.

When `import genomi` works locally, `genomi.Callsets` joins authorized indexed
VCFs and BED masks. `Callsets.base_calls` streams flat genotype, dosage and
reference-block rows for pandas.
`GenotypePanel.batches` reads selected VCF samples and positions into NumPy.
`project_haplotypes` applies diploid calls to supplied reference sequence.
These work without a registered genome. `GenomeTables` needs an approved
genome in its own session. See Python `help` for signatures and examples.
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
