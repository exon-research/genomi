"""Validate GWAS Catalog v2 records before attributing them to a requested candidate."""

from __future__ import annotations

from typing import Any

from ....coordinates import is_rsid
from .parsing import _association_pvalue


def catalog_error(obj: dict[str, Any]) -> bool:
    status = obj.get("status")
    if type(status) is int and status >= 400:
        return True
    return any(value for key, value in obj.items() if key.casefold() in {"error", "errors", "errorlist"})


def _record_error(row: dict[str, Any]) -> bool:
    # Inspect one record at a time so a failed nested field does not hide
    # independently readable siblings on the page.
    pending: list[Any] = [row]
    while pending:
        item = pending.pop()
        if isinstance(item, dict) and catalog_error(item):
            return True
        children = item.values() if isinstance(item, dict) else item
        pending.extend(child for child in children if isinstance(child, (dict, list)))
    return False


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _variant_identity(row: dict[str, Any], variant: str) -> bool:
    # A joint association can include several variants. Each supplied set of
    # identifiers must include the requested one, including in allele labels.
    structured = row.get("snp_allele")
    identities = []
    if structured:
        identities.append({item["rs_id"].strip().lower() for item in structured})
    if row.get("rs_id") is not None:
        if not _text(row["rs_id"]):
            return False
        identities.append({row["rs_id"].strip().lower()})
    alleles = {
        label.partition("-")[0].strip().lower()
        for label in row.get("snp_effect_allele") or []
        if label.strip().lower().startswith("rs")
    }
    if alleles:
        identities.append(alleles)
    return bool(identities) and all(variant in ids and all(map(is_rsid, ids)) for ids in identities)


def usable_catalog_row(row: Any, collection: str, *, variant: str | None, gene: str | None) -> bool:
    if not isinstance(row, dict) or _record_error(row):
        return False
    if collection == "efo_traits":
        return _text(row.get("efo_id")) and _text(row.get("efo_trait"))
    identifier = row.get("association_id")
    if not (type(identifier) is int and identifier >= 0 or _text(identifier)):
        return False
    if _association_pvalue(row) is None:
        return False
    for key in ("reported_trait", "mapped_genes", "snp_effect_allele", "locations"):
        values = row.get(key)
        if values is not None and (not isinstance(values, list) or not all(map(_text, values))):
            return False
    for key, label in (("efo_traits", "efo_trait"), ("snp_allele", "rs_id")):
        entries = row.get(key)
        if entries is not None and (not isinstance(entries, list) or any(
            not isinstance(entry, dict) or not _text(entry.get(label)) for entry in entries
        )):
            return False
    for key, field in (("loci", "authorReportedGenes"), ("snps", "genomicContexts")):
        entries = row.get(key)
        if entries is not None and (not isinstance(entries, list) or any(
            not isinstance(entry, dict) or not isinstance(entry.get(field, []), list) for entry in entries
        )):
            return False
    embedded = row.get("_embedded")
    if embedded is not None and (not isinstance(embedded, dict) or not isinstance(embedded.get("efoTraits", []), list)):
        return False
    if not row.get("reported_trait") and not row.get("efo_traits"):
        return False
    if gene and gene not in {symbol.strip().upper() for symbol in row.get("mapped_genes") or []}:
        return False
    return not variant or _variant_identity(row, variant)
