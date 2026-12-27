"""Represent one source on the shared allele axis of an indexed panel comparison."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .format_projection import format_projection
from .genotype_matrix import (
    GenotypeBatch,
    complete_genotypes,
    encoded_ploidy,
)
from .indexed_vcf import FormatDeclarations
from .numeric_format import (
    AlleleField,
    NumericField,
    allele_projection,
    numeric_keys,
    numeric_projection,
)


@dataclass(frozen=True, eq=False)
class AlignedCalls:
    """One source on a common allele axis. Count records before using their calls.

    position_count includes every record starting at POS. match_count counts
    exact REF/ALT matches. Only unique matches have rows in batch, which is
    None if there are none. indices maps its rows back into the alignment.
    alt_index gives the 1-based ALT index in each original record, including
    when a multiallelic record contributes to several rows. shared_columns
    indexes this source's samples in the alignment's shared sample order.
    """

    samples: tuple[str, ...]
    shared_columns: np.ndarray
    position_count: np.ndarray
    match_count: np.ndarray
    indices: np.ndarray
    alt_index: np.ndarray
    batch: GenotypeBatch | None
    _formats: FormatDeclarations = field(repr=False)

    @property
    def biallelic(self) -> np.ndarray:
        """True for a uniquely matched source record with only one ALT.

        Check position_count == 1 separately to reject other records at this POS.
        Symbolic and spanning-deletion siblings also make a record multiallelic.
        """
        out = np.zeros(len(self.match_count), dtype=bool)
        if self.batch is not None:
            out[self.indices] = self.batch.biallelic
        return out

    @property
    def filters(self) -> np.ndarray:
        """The original FILTER column, or None for missing or duplicate matches."""
        out = np.full(len(self.match_count), None, dtype=object)
        if self.batch is not None:
            out[self.indices] = self.batch.filters
        return out

    def _shape(self, shared: bool) -> tuple[int, int]:
        if not isinstance(shared, bool):
            raise ValueError("shared must be boolean.")
        width = len(self.shared_columns) if shared else len(self.samples)
        return len(self.match_count), width

    def fields(self, *names: str, shared: bool = False) -> dict[str, np.ndarray]:
        """Return raw FORMAT text in aligned row order. Keep explicit dots.

        Use shared=True for the common columns in first-panel order. Missing
        or ambiguous record matches and absent fields produce None. Read
        match_count to distinguish them. Comma lists keep the source order.
        """
        return format_projection(
            self.batch,
            names,
            self._shape(shared),
            self.indices,
            self.shared_columns if shared else None,
        )

    def numeric_fields(
        self, *names: str, shared: bool = False, max_bytes: int = 1 << 30
    ) -> dict[str, NumericField]:
        """Return aligned FORMAT values and lengths with the same axes as dosage.

        Values are float64, with a final component axis in original source
        order. Use allele_field() to select a declared ALT component. Dot
        components and padding are NaN. Missing or ambiguous matches and
        omitted fields have length zero. max_bytes bounds output arrays.
        """
        return numeric_projection(
            names,
            max_bytes,
            self._shape(shared),
            self.batch,
            self.indices,
            self.shared_columns if shared else None,
        )

    def allele_field(
        self, name: str, *, shared: bool = False, max_bytes: int = 1 << 30
    ) -> AlleleField:
        """Select a numeric FORMAT component on dosage() axes, independent of GT.

        For Number=R, .alt and .ref hold the matched ALT and original REF.
        For Number=A, .ref is None. Missing components, omitted fields and
        nonunique matches yield NaN. Invalid declarations, vector lengths
        or numbers raise ValueError. max_bytes limits the float64 outputs.
        """
        numeric_keys((name,))
        if name not in self._formats:
            raise ValueError(f"Missing VCF header declaration for FORMAT/{name}.")
        declaration = self._formats[name]
        if declaration is None:
            raise ValueError(f"Duplicate or malformed declaration for FORMAT/{name}.")
        return allele_projection(
            name,
            declaration,
            max_bytes,
            self._shape(shared),
            self.batch,
            self.indices,
            self.alt_index,
            self.shared_columns if shared else None,
        )

    def _counts(self, ploidy: bool, shared: bool) -> np.ndarray:
        out = np.full(self._shape(shared), np.nan)
        if self.batch is not None and out.shape[1]:
            batch = self.batch
            gt = batch.gt
            if shared and (
                len(self.shared_columns) != len(self.samples)
                or not np.array_equal(self.shared_columns, np.arange(len(self.samples)))
            ):
                gt = gt[:, self.shared_columns]
            values = (
                encoded_ploidy(gt)
                if ploidy
                else (gt == self.alt_index[:, None, None]).sum(axis=2)
            )
            out[self.indices] = np.where(
                complete_genotypes(gt, batch.alt), values, np.nan
            )
        return out

    def dosage(self, *, shared: bool = False) -> np.ndarray:
        """Target ALT copies per allele and sample, NaN for ambiguous, absent or incomplete calls."""
        return self._counts(False, shared)

    def called_ploidy(self, *, shared: bool = False) -> np.ndarray:
        """Copy denominators with the same missingness and sample order as dosage()."""
        return self._counts(True, shared)
