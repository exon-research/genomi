"""Optional public-only Atlas SDK adapter. Never read a genome or persist credentials."""

from __future__ import annotations

import math
import os
from urllib.parse import urlsplit

from ....runtime.libraries import manager
from ....runtime.libraries.registry import ATLAS_API_ID
from .avi_source import AviScore

Allele = tuple[str, int, str, str]


class AtlasUnavailable(RuntimeError):
    """A safe reason code without exception contents from the remote service."""


def _request(alleles: list[Allele], key: str, timeout: int):
    try:
        from alphagenome.atlas import atlas
        from alphagenome.data import genome
    except ImportError:
        raise AtlasUnavailable("alphagenome_sdk_unavailable") from None

    host = urlsplit(manager.api_base(ATLAS_API_ID)).hostname
    client = atlas.create(key, timeout=timeout, address=f"dns:///{host}:443")
    variants = [
        genome.Variant(chromosome=chrom, position=pos, reference_bases=ref, alternate_bases=alt)
        for chrom, pos, ref, alt in alleles
    ]
    return client.query_variants(variants, requested_scorers=["AVI_SCORE"], progress_bar=False)["AVI_SCORE"]


def fetch(alleles: list[Allele], timeout: int) -> dict[Allele, AviScore]:
    key = os.environ.get("ALPHAGENOME_API_KEY", "").strip()
    if not key:
        raise AtlasUnavailable("alphagenome_api_key_missing")
    try:
        result = _request(alleles, key, timeout)
        scores = {}
        # SDK returns concurrent requests in completion order.
        for i, variant in enumerate(result.obs["variant"]):
            allele = (variant.chromosome, int(variant.position), variant.reference_bases, variant.alternate_bases)
            raw = float(result.X[i, 0])
            cdf = float(result.layers["quantiles"][i, 0])
            if allele not in alleles or allele in scores or not math.isfinite(raw) or not 0 <= cdf <= 1:
                raise AtlasUnavailable("invalid_atlas_response")
            # Match DeepMind's AVI skill for float32 CDFs that saturate at 1.
            scores[allele] = AviScore(*allele, raw, -10 * math.log10(max(1e-7, 1.0 - cdf)))
        if len(scores) != len(alleles):
            raise AtlasUnavailable("incomplete_atlas_response")
        return scores
    except AtlasUnavailable:
        raise
    except Exception:
        raise AtlasUnavailable("atlas_query_failed") from None
