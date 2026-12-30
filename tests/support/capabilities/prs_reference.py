"""A small synthetic world for reference-distribution tests.

One set of reference samples in three population groups appears in both places
the capability reads: the ancestry PCA panel and a bgzip+tabix genotype panel
at a score's variants. Group allele frequencies differ, so scores depend on
ancestry the way real ones do. Everything is generated from a fixed seed and
read from local files; no network is involved.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path
from unittest import mock

import numpy as np
import pysam

from genomi.active_genome_index.active_genome_index import create_active_genome_index
from genomi.capabilities.ancestry import reference_panels
from genomi.capabilities.prs import scoring_files
from genomi.runtime.libraries import reference_genotypes as panel_genotypes
from tests.support.capabilities.ancestry_panel import write_synthetic_panel

PGS_ID = "PGS900002"
GROUPS = (("EUR", "CEU"), ("AFR", "YRI"), ("EAS", "CHB"))
SAMPLES_PER_GROUP = 40
ANCESTRY_MARKER_COUNT = 24
ANCESTRY_CHROM = "3"

# chrom, pos, ref, alt, effect allele, other allele, weight, ALT frequency per group
SCORE_VARIANTS = (
    ("1", 100, "A", "C", "C", "A", 0.5, (0.20, 0.70, 0.40)),
    ("1", 200, "G", "T", "G", "T", 1.0, (0.50, 0.15, 0.80)),
    ("1", 300, "A", "G", "G", "A", -0.25, (0.30, 0.30, 0.60)),
    ("1", 400, "C", "T", "T", "C", 2.0, (0.10, 0.45, 0.25)),
    ("1", 20000, "G", "A", "A", "G", 0.75, (0.60, 0.20, 0.35)),
    ("1", 50000, "T", "C", "C", "T", -0.5, (0.40, 0.85, 0.50)),
    ("2", 500, "C", "G", "G", "C", 1.25, (0.25, 0.55, 0.10)),
    ("2", 70000, "A", "T", "T", "A", 0.4, (0.70, 0.30, 0.50)),
)
# In the scoring file and the genome, absent from the reference panel.
VARIANT_NOT_IN_PANEL = ("2", 900, "G", "A", "A", "G", 0.3)
# On a chromosome the reference panel does not cover.
VARIANT_OUTSIDE_PANEL = ("X", 5000, "C", "T", "T", "C", 0.2)
PERSON_ALT_COUNTS = {100: 2, 200: 1, 300: 0, 400: 0, 20000: 1, 50000: 2, 500: 0, 70000: 1, 900: 1}


class ReferenceWorld:
    """Reference samples with ancestry markers and score-variant genotypes, written under ``directory``."""

    def __init__(self, directory: Path, *, seed: int = 20221) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        rng = np.random.default_rng(seed)
        self.samples = [
            {"sample_id": f"{group}{index:03d}", "population": population, "superpopulation": group, "sex": ""}
            for group, population in GROUPS
            for index in range(SAMPLES_PER_GROUP)
        ]
        self.group_index = np.repeat(np.arange(len(GROUPS)), SAMPLES_PER_GROUP)
        self.markers = [
            {"marker_id": f"m{index}", "chrom": ANCESTRY_CHROM, "pos": 1000 * (index + 1), "ref": "A", "alt": "C"}
            for index in range(ANCESTRY_MARKER_COUNT)
        ]
        self.marker_frequencies = rng.uniform(0.05, 0.95, size=(ANCESTRY_MARKER_COUNT, len(GROUPS)))
        self.marker_genotypes = rng.binomial(2, self.marker_frequencies[:, self.group_index])
        self.score_genotypes = np.vstack(
            [rng.binomial(2, np.asarray(variant[7])[self.group_index]) for variant in SCORE_VARIANTS]
        )
        self._rng = rng

    @property
    def sample_ids(self) -> list[str]:
        return [str(sample["sample_id"]) for sample in self.samples]

    def install_ancestry_panel(self, *, genome_build: str = "GRCh38") -> None:
        from genomi.capabilities.ancestry import source_context as ancestry_source_context

        write_synthetic_panel(
            reference_panels.panel_dir(genome_build=genome_build),
            samples=self.samples,
            markers=self.markers,
            genotype_rows=[[float(value) for value in row] for row in self.marker_genotypes],
            component_count=2,
            genome_build=genome_build,
            panel_id=ancestry_source_context.panel_id_for_build(genome_build),
            panel_library=ancestry_source_context.panel_library_for_build(genome_build),
        )

    def write_reference_panel_files(self) -> dict[str, Path]:
        """One bgzip+tabix VCF per chromosome, shaped like the public phased panel."""

        paths: dict[str, Path] = {}
        for chrom in sorted({variant[0] for variant in SCORE_VARIANTS}):
            lines = [
                "##fileformat=VCFv4.2",
                f"##contig=<ID=chr{chrom}>",
                '##ALT=<ID=DUP,Description="Duplication">',
                '##FORMAT=<ID=GT,Number=1,Type=String,Description="Phased genotype">',
                "\t".join(["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT", *self.sample_ids]),
            ]
            for row, variant in enumerate(SCORE_VARIANTS):
                variant_chrom, pos, ref, alt = variant[:4]
                if variant_chrom != chrom:
                    continue
                genotypes = ["1|1" if count == 2 else "0|1" if count == 1 else "0|0" for count in self.score_genotypes[row]]
                lines.append("\t".join([f"chr{chrom}", str(pos), f"{chrom}:{pos}:{ref}:{alt}", ref, alt, ".", "PASS", ".", "GT", *genotypes]))
                if pos == 300:
                    # A structural-variant record sharing the position must not be read as the SNV.
                    lines.append(
                        "\t".join(
                            [f"chr{chrom}", str(pos), "DUP_1", ref, "<DUP>", ".", "PASS", ".", "GT", *(["1|0"] * len(self.samples))]
                        )
                    )
            plain = self.directory / f"panel.chr{chrom}.vcf"
            plain.write_text("\n".join(lines) + "\n", encoding="utf-8")
            compressed = Path(pysam.tabix_index(str(plain), preset="vcf", force=True))
            paths[chrom] = compressed
        return paths

    def replace_panel_sites(self, replacements: dict[int, list[tuple[str, list[str]]]]) -> None:
        panel = self.directory / "panel.chr1.vcf"
        with gzip.open(f"{panel}.gz", "rt") as handle:
            lines = handle.read().splitlines()
        with panel.open("w") as out:
            for line in lines:
                fields = line.split("\t")
                if line.startswith("#") or int(fields[1]) not in replacements:
                    out.write(line + "\n")
                    continue
                for alt, genotypes in replacements[int(fields[1])]:
                    fields[4] = alt
                    fields[9:] = genotypes
                    out.write("\t".join(fields) + "\n")
        pysam.tabix_index(str(panel), preset="vcf", force=True)

    def use_local_reference_panel(self):
        """Patch the panel source so genotype retrieval reads the local fixture files."""

        paths = self.write_reference_panel_files()

        def source(chrom: str) -> str:
            path = paths.get(str(chrom))
            return str(path if path is not None else self.directory / f"panel.chr{chrom}.vcf.gz")

        return mock.patch.object(panel_genotypes, "panel_file_source", side_effect=source)

    def write_scoring_file(self, *, pgs_id: str = PGS_ID) -> Path:
        path = self.directory / f"{pgs_id}_hmPOS_GRCh38.txt"
        rows = [
            f"{chrom}\t{pos}\trs{index + 1}\t{effect}\t{other}\t{weight}"
            for index, (chrom, pos, _ref, _alt, effect, other, weight, *_rest) in enumerate(
                [*SCORE_VARIANTS, VARIANT_NOT_IN_PANEL, VARIANT_OUTSIDE_PANEL]
            )
        ]
        path.write_text(
            "\n".join(
                [
                    f"#pgs_id={pgs_id}",
                    "#pgs_name=SYNTHETIC_REFERENCE",
                    "#reported_trait=Synthetic common trait",
                    "hm_chr\thm_pos\trsID\teffect_allele\tother_allele\teffect_weight",
                    *rows,
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        return path

    def write_person_vcf(
        self,
        name: str,
        *,
        like_group: str = "EUR",
        reference_calls: bool = True,
        ancestry_marker_count: int = ANCESTRY_MARKER_COUNT,
        genotype_overrides: dict[tuple[str, int], str] | None = None,
    ) -> Path:
        """A genome whose ancestry markers follow one group; ``reference_calls=False`` omits 0/0 rows."""

        group = [label for label, _population in GROUPS].index(like_group)
        marker_counts = np.rint(2 * self.marker_frequencies[:, group]).astype(int)
        rows: list[tuple[str, int, str, str, int]] = [
            (ANCESTRY_CHROM, int(marker["pos"]), "A", "C", int(marker_counts[index]))
            for index, marker in enumerate(self.markers[:ancestry_marker_count])
        ]
        for chrom, pos, ref, alt, *_rest in [*SCORE_VARIANTS, VARIANT_NOT_IN_PANEL]:
            rows.append((chrom, pos, ref, alt, PERSON_ALT_COUNTS[pos]))
        lines = [
            "##fileformat=VCFv4.2",
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE",
        ]
        for chrom, pos, ref, alt, count in sorted(rows, key=lambda row: (int(row[0]), row[1])):
            if count == 0 and not reference_calls:
                continue
            genotype = "1/1" if count == 2 else "0/1" if count == 1 else "0/0"
            if genotype_overrides:
                genotype = genotype_overrides.get((chrom, pos), genotype)
            lines.append(f"{chrom}\t{pos}\t.\t{ref}\t{alt}\t.\tPASS\t.\tGT\t{genotype}")
        vcf = self.directory / name
        vcf.write_text("\n".join(lines) + "\n", encoding="utf-8")
        create_active_genome_index(vcf, parallel_workers=1, reuse_existing=False)
        return vcf

    def expected_reference_scores(self) -> np.ndarray:
        """Each reference sample's score on the panel variants, computed from the generated genotypes."""

        scores = np.zeros(len(self.samples), dtype=float)
        for row, (_chrom, _pos, _ref, alt, effect, _other, weight, _freq) in enumerate(SCORE_VARIANTS):
            alt_counts = self.score_genotypes[row]
            scores += weight * (alt_counts if effect == alt else 2 - alt_counts)
        return scores

    def expected_person_score(self) -> float:
        total = 0.0
        for _chrom, pos, _ref, alt, effect, _other, weight, _freq in SCORE_VARIANTS:
            count = PERSON_ALT_COUNTS[pos]
            total += weight * (count if effect == alt else 2 - count)
        return total


def set_development_ancestry(score_dir: str | Path, *, development: list[dict], training: list[dict] | None = None) -> None:
    """Record PGS Catalog development-sample ancestry on an imported score, as a catalog import does."""

    manifest_path = scoring_files.manifest_path(score_dir)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["pgs_catalog_metadata"] = {
        **(manifest.get("pgs_catalog_metadata") or {}),
        "ancestry_distribution": {"development": development, "training": training or [], "evaluation": []},
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
