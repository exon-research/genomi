"""Build a disposable synthetic case shared by CI and paired host evaluations."""

from __future__ import annotations

import argparse
import gzip
import tempfile
from pathlib import Path

from tests.test_health_markers import _variant_row
from tests.test_rare_variants import SINGLE, VCF_HEADER, _clinvar_row


def write_case(
    source: Path, home: Path, *, count: int = 150, installed: bool = True, risk_label: str = "Risk_factor"
) -> None:
    labels = ["Pathogenic", "Conflicting_classifications_of_pathogenicity", risk_label]
    records = [
        _clinvar_row("2", 1000 + i, i + 1, "A", "G", labels[i % 3], SINGLE, f"TEST{i}", "SO:0001583|missense_variant")
        for i in range(count)
    ]
    records.append(
        _clinvar_row("19", 45411941, 900, "T", "C", labels[1], SINGLE, "APOE", "SO:0001583|missense_variant")
    )
    if installed:
        path = home / "resources/clinvar/GRCh37/clinvar.vcf.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wt") as handle:
            handle.write(
                "##fileformat=VCFv4.2\n##fileDate=2026-01-01\n##source=ClinVar\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            )
            handle.write("\n".join(records) + "\n")
    source.write_text(
        VCF_HEADER
        + _variant_row("1", 169519049, "T", "C", "1/1")
        + "".join(_variant_row("2", 1000 + i, "A", "G", "0/1") for i in range(count))
        + _variant_row("9", 22125503, "G", "C", "1/1")
        + _variant_row("10", 114758349, "C", "T", "0/1")
        + _variant_row("19", 45411941, "T", "C", "1/1")
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--without-clinvar", action="store_true")
    options = parser.parse_args()
    directory = Path(tempfile.mkdtemp(prefix="genomi-synthetic-"))
    home = directory / "home"
    home.mkdir()
    write_case(directory / "fixture.vcf", home, installed=not options.without_clinvar)
    print(directory)
