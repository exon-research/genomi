"""Reads against the GWAS Catalog API: one fetch contract, and a variant's associations."""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

from ....evidence.candidate_evidence import EXACT_TRAIT_MATCH, NEARBY_TRAIT_MATCH
from ....retrieval.trait_terms import names_same_trait, spelled_out_trait
from .text_utils import _embedded_list

# A variant's full association list is read in at most this many requests.
_FULL_READ_PAGE_LIMIT = 50


def _fetch_gwas_response(
    url: str,
    *,
    fetch: Callable[[str], dict[str, Any]],
    errors: list[dict[str, str]],
    variant: str | None = None,
) -> dict[str, Any]:
    """Fetch one catalog URL; a failure is recorded in ``errors`` and reads as empty."""

    try:
        response = fetch(url)
    except urllib.error.HTTPError as exc:
        error = f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        error = str(exc.reason)
    except TimeoutError as exc:
        error = str(exc)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        error = f"parse error: {exc}"
    except OSError as exc:
        error = f"I/O error: {exc}"
    else:
        return response if isinstance(response, dict) else {}
    errors.append(({"variant": variant} if variant else {}) | {"url": url, "error": error})
    return {}


def resolve_catalog_traits(
    phenotype_queries: Iterable[str],
    *,
    api_base: str,
    fetch: Callable[[str], dict[str, Any]],
    errors: list[dict[str, str]],
) -> list[dict[str, str]]:
    """The catalog's trait entries for a phenotype, the entries naming it first.

    The catalog's trait search answers short lab wording with narrower entries
    ("LDL cholesterol" finds an LDL:HDL ratio and a VLDL amount, not the LDL
    trait), so each query is searched in its spelled-out form as well and every
    entry says whether it names the phenotype or a nearby trait.
    """

    queries = list(phenotype_queries)
    traits: dict[str, dict[str, str]] = {}
    for query in queries:
        for text in dict.fromkeys(filter(None, (query, spelled_out_trait(query)))):
            response = _fetch_gwas_response(
                f"{api_base}/efo-traits?efo_trait={quote(text)}&size=10", fetch=fetch, errors=errors
            )
            for trait in _embedded_list(response, "efo_traits"):
                efo_id = str(trait.get("efo_id") or "").strip()
                label = str(trait.get("efo_trait") or "").strip()
                if efo_id:
                    traits.setdefault(
                        efo_id,
                        {
                            "efo_id": efo_id,
                            "efo_trait": label,
                            "trait_match": (
                                EXACT_TRAIT_MATCH
                                if any(names_same_trait(item, label) for item in queries)
                                else NEARBY_TRAIT_MATCH
                            ),
                        },
                    )
    return sorted(traits.values(), key=lambda trait: trait["trait_match"] != EXACT_TRAIT_MATCH)


def read_gene_trait_associations(
    gene: str,
    *,
    api_base: str,
    traits: list[dict[str, str]],
    page_size: int,
    fetch: Callable[[str], dict[str, Any]],
    errors: list[dict[str, str]],
) -> dict[str, Any]:
    """Read the strongest associations mapped to ``gene`` for a phenotype's catalog traits.

    A well-studied gene has far more associations than one request returns, in
    no useful order, so each trait entry (with its child traits) is read for the
    gene strongest first, and the catalog's own count says how many associations
    the read stands for. A phenotype with no catalog trait entry is read from
    the gene's strongest associations across all traits.
    """

    gene_url = f"{api_base}/associations?mapped_gene={quote(gene)}&sort=p_value&direction=asc&size={page_size}"
    urls = [f"{gene_url}&efo_id={quote(trait['efo_id'])}&show_child_trait=true" for trait in traits] or [gene_url]
    by_id: dict[str, dict[str, Any]] = {}
    catalog_count = 0
    for url in urls:
        response = _fetch_gwas_response(url, fetch=fetch, errors=errors)
        associations = _embedded_list(response, "associations")
        page = response.get("page") if isinstance(response.get("page"), dict) else {}
        catalog_count += max(_count(page.get("totalElements")), len(associations))
        for association in associations:
            by_id.setdefault(str(association.get("association_id") or len(by_id)), association)
    return {
        "gene": gene,
        "queried_urls": urls,
        "associations": list(by_id.values()),
        "associations_read": len(by_id),
        "catalog_association_count": catalog_count,
    }


def read_variant_associations(
    rsid: str,
    *,
    api_base: str,
    page_size: int,
    trait_ids: Callable[[], Iterable[str]],
    matches_phenotype: Callable[[dict[str, Any]], bool],
    fetch: Callable[[str], dict[str, Any]],
    errors: list[dict[str, str]],
) -> dict[str, Any]:
    """Read the associations of ``rsid`` that decide a phenotype comparison.

    The strongest associations are read first. A heavily studied variant has
    more associations than one request returns, and the queried phenotype can
    sit below that cut, so its associations for the phenotype's catalog traits
    are read as well. When neither read holds the phenotype, the rest of the
    list is read, so a variant reported without a phenotype match was read in
    full.
    """

    first_url = f"{api_base}/associations?rs_id={quote(rsid)}&sort=p_value&direction=asc&size={page_size}"
    by_id: dict[str, dict[str, Any]] = {}

    def read(url: str) -> dict[str, Any]:
        response = _fetch_gwas_response(url, fetch=fetch, errors=errors, variant=rsid)
        for association in _embedded_list(response, "associations"):
            by_id.setdefault(str(association.get("association_id") or len(by_id)), association)
        return response

    page = read(first_url).get("page")
    page = page if isinstance(page, dict) else {}
    catalog_count = max(_count(page.get("totalElements")), len(by_id))
    if catalog_count > len(by_id):
        for trait_id in trait_ids():
            read(f"{first_url}&efo_id={quote(trait_id)}&show_child_trait=true")
        if not any(matches_phenotype(association) for association in by_id.values()):
            for number in range(1, min(_count(page.get("totalPages")), _FULL_READ_PAGE_LIMIT)):
                read(f"{first_url}&page={number}")
            if _count(page.get("totalPages")) > _FULL_READ_PAGE_LIMIT:
                errors.append(
                    {
                        "variant": rsid,
                        "url": first_url,
                        "error": f"association list exceeds {_FULL_READ_PAGE_LIMIT} requests; read in part",
                    }
                )
    return {
        "queried_url": first_url,
        "associations": list(by_id.values()),
        "catalog_association_count": catalog_count,
    }


def _count(value: Any) -> int:
    return value if isinstance(value, int) and value > 0 else 0
