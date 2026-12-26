"""Bind gnomAD variant identifiers, which do not contain an assembly, to the correct dataset."""

from __future__ import annotations

from ..runtime.liftover import normalize_build

# https://github.com/broadinstitute/gnomad-browser/discussions/1061
# https://gnomad.broadinstitute.org/news/2023-11-gnomad-v4-0/
DEFAULT_DATASETS = {"GRCh37": "gnomad_r2_1", "GRCh38": "gnomad_r4"}
DATASET_BUILDS = {"gnomad_r2_1": "GRCh37", "gnomad_r3": "GRCh38", "gnomad_r4": "GRCh38"}


def population_dataset(build: str, requested: str | None = None) -> str:
    assembly = normalize_build(build)
    if requested is None:
        return DEFAULT_DATASETS[assembly]
    for dataset, supported in DATASET_BUILDS.items():
        if requested == dataset or requested.startswith(dataset + "_"):
            if supported != assembly:
                raise ValueError(f"Dataset {requested} requires {supported} coordinates.")
            break
    return requested


def compatible_frequency_sql(build: str) -> str:
    """Ignore legacy API rows fetched for a different assembly, before ranking or LIMIT.

    Only constants from the registry above enter SQL. File imports and custom
    sources may carry similar names, so check the stored provenance first.
    """
    try:
        assembly = normalize_build(build)
    except ValueError:
        return "1"  # Other assemblies can have caller-supplied file imports.
    incompatible = [
        f"(source_version = '{name}' or source_version glob '{name}_*')"
        for name, supported in DATASET_BUILDS.items() if supported != assembly
    ]
    return f"""case
        when not json_valid(raw_info_json) then 1
        when json_extract(raw_info_json, '$.api') is not 'gnomad_browser_graphql' then 1
        else not ({" or ".join(incompatible)}) end"""
