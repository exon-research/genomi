"""Reads against the GWAS Catalog API: one fetch contract, and a variant's associations."""

from __future__ import annotations

import json
import urllib.error
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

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
