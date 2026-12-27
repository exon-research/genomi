"""Project called nucleotides while retaining evidence needed for a quality policy."""

import gzip
from pathlib import Path

import pysam
import pytest

import genomi
from genomi import Callsets
from genomi.interfaces.cli import build_parser
from genomi.interfaces.mcp import handle_request
from tests.test_callsets import indexed


@pytest.fixture(params=(False, True))
def sources(tmp_path, request):
    paths = {
        "full": indexed(
            tmp_path,
            "full",
            [
                "chr1 2 block A <NON_REF> . PASS END=7 GT:DP:MIN_DP 0/0:18:13",
                "chr1 8 mixed G A,C,<NON_REF> 23 q10 . GT:DP:FT 2|1:12:q2",
                "chr1 9 missed C T . PASS . GT:DP:FT 0/.:.:.",
                "chr1 10 unresolved A G,<NON_REF> . PASS . GT 0/2",
            ],
            csi=request.param,
        ),
        "other": indexed(
            tmp_path,
            "other",
            [
                "1 8 one G A 16 PASS . GT:DP:FT 0/1:5",
            ],
            csi=request.param,
        ),
    }
    bed = tmp_path / "sites.bed"
    bed.write_text("1\t2\t7\n")
    return paths, {"other": bed, "full": bed}


def site(pos, ref, alt):
    return {"chrom": 1, "pos": pos, "ref": ref, "alt": alt}


def reference(chrom, start, stop):
    assert chrom == "1" and start >= 0
    return "GATCTCTGCA"[start:stop]


def test_flat_calls_match_the_public_python_and_mcp_entry_points(sources):
    paths, beds = sources
    response = handle_request(
        {"method": "initialize", "params": {}, "jsonrpc": "2.0", "id": 2}
    )
    guidance = response["result"]["instructions"]
    help_text = " ".join(build_parser().format_help().split())
    for name in ("Callsets", "GenotypePanel", "GenomeTables", "project_haplotypes"):
        assert callable(getattr(genomi, name))
        assert name in guidance and name in help_text
    with genomi.Callsets(paths, genome_build="GRCh38", beds=beds) as calls:
        rows = list(
            calls.base_calls(
                [site(7, "T", "A"), site(8, "G", "A")],
                reference=reference,
                fields=["DP", "MIN_DP", "FT"],
            )
        )
    assert [(x["site_number"], x["label"], x["bases"]) for x in rows] == [
        (1, "full", "T/T"),
        (1, "other", None),
        (2, "full", "C|A"),
        (2, "other", "G/A"),
    ]
    full, miss, mixed, other = rows
    assert full["status"] == "reference_block"
    assert (
        full["record_pos"],
        full["record_end"],
        full["record_ref"],
        full["fasta_base"],
    ) == (2, 7, "A", "T")
    assert (
        full["ref_copies"] == 2
        and full["alt_copies"] == 0
        and full["format_MIN_DP"] == "13"
    )
    assert full["mask_overlap"] == "full" and full["record_mask_overlap"] == "partial"
    assert miss["status"] == "no_record" and miss["coverage_state"] == "in_scope_empty"
    assert miss["mask_overlap"] == "full" and miss["alt_copies"] is None
    assert mixed["record_chrom"] == "chr1" and mixed["record_alt"] == "A,C,<NON_REF>"
    assert mixed["filter"] == "q10" and mixed["format_FT"] == "q2"
    assert (mixed["gt"], mixed["alt_copies"], mixed["other_copies"]) == ("2|1", 1, 1)
    assert (
        other["format_DP"] == "5"
        and other["format_FT"] == ""
        and other["format_MIN_DP"] is None
    )
    assert all(r.keys() == full.keys() for r in rows)
    assert all(isinstance(x, (str, int)) or x is None for r in rows for x in r.values())


def test_reference_checked_at_both_ends_no_assumptions(sources):
    paths, beds = sources
    with Callsets(paths, genome_build="GRCh38", beds=beds) as panel:

        def read(pos, ref, fetch=None):
            rows = list(panel.base_calls([site(pos, ref, "G")], reference=fetch))
            return rows[0]

        assert read(2, "A")["bases"] == "A/A"
        assert read(7, "T")["status"] == "reference_required"
        assert read(7, "C", reference)["status"] == "reference_mismatch"
        for seq, status in [
            ("GCTCTCT", "reference_mismatch"),
            ("GATCTCA", "reference_mismatch"),
            ("GATCTCN", "ambiguous_reference"),
            ("GAT", "ambiguous_reference"),
        ]:

            def fetch(chrom, start, stop, seq=seq):
                return seq[start:stop]

            row = read(7, "T", fetch)
            assert row["status"] == status
            assert row["bases"] is row["ref_copies"] is row["alt_copies"] is None
        assert read(9, "C", reference)["status"] == "no_call"
        assert read(10, "A", reference)["status"] == "no_call"
        assert read(2, "T")["status"] == "reference_mismatch"


def test_actual_fasta_and_sites_vcf_mapping_and_misses(sources, tmp_path):
    paths, beds = sources
    fa = tmp_path / "slice.fa"
    fa.write_text(">1\nGATCTCTGCA\n")
    pysam.faidx(str(fa))
    table = tmp_path / "table.vcf.gz"
    with gzip.open(table, "wt") as f:
        f.write(
            "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n1\t5\t.\tT\tC\t.\t.\t.\n"
        )
    with (
        Callsets(paths, genome_build="GRCh38", beds=beds) as calls,
        pysam.FastaFile(str(fa)) as r,
    ):
        assert next(calls.base_calls(table, reference=r.fetch))["bases"] == "T/T"
        mapped = [
            {"c": "1", "bp": 8},
            {"c": "1", "bp": "."},
            {"c": "9", "bp": 4},
            {"c": "1", "bp": 8},
        ]
        rows = list(calls.base_calls(mapped, columns={"chrom": "c", "pos": "bp"}))
        assert [r["status"] for r in rows[::2]] == [
            "literal",
            "missing_coordinates",
            "contig_not_indexed",
            "literal",
        ]
        assert rows[0]["bases"] == "C|A" and rows[0]["alt_copies"] is None
        assert rows[6]["site_number"] == 4
        assert rows[2]["pos"] is None and rows[2]["record_count"] == 0
        assert list(calls.base_calls([])) == []


def test_keep_disagreements_and_censor_ambiguous_counts(tmp_path):
    path = indexed(
        tmp_path,
        "conflict",
        [
            "1 3 one T C . PASS . GT 0/0",
            "1 3 two T C . PASS . GT 1/1",
            "1 6 hap C A . . . GT 1",
            "1 7 p T CG . PASS . GT 0/1",
            "1 8 mn GC TA . PASS . GT |0|1/1",
            "1 10 star A * . PASS . GT 0/1",
        ],
    )
    sites = [
        site(3, "T", "C"),
        site(6, "C", "A"),
        site(7, "T", "A"),
        site(9, "C", "A"),
        site(10, "A", "C"),
    ]
    with Callsets({"a": path}, genome_build="GRCh38") as calls:
        rows = list(calls.base_calls(sites, reference=reference))
    assert [
        (r["record_count"], r["record_number"], r["bases"], r["alt_copies"])
        for r in rows[:2]
    ] == [(2, 1, "T/T", None), (2, 2, "C/C", None)]
    assert (rows[2]["bases"], rows[2]["alt_copies"]) == ("A", 1)
    assert rows[3]["status"] == "unresolved_overlap" and rows[3]["bases"] is None
    assert (rows[4]["bases"], rows[4]["alt_copies"]) == ("|C|A/A", 2)
    assert rows[5]["status"] == "unresolved_overlap" and rows[5]["ref_copies"] is None


def test_mixed_sample_len_and_shared_file(tmp_path):
    path = indexed(
        tmp_path,
        "shared",
        [
            "1 2 mix A G,<NON_REF> . PASS END=7 GT:LEN 0/0:5 0/1:.",
        ],
        names=("A", "B"),
    )
    with Callsets(
        {"first": path, "second": path},
        genome_build="GRCh38",
        samples={"first": "B", "second": "A"},
    ) as calls:
        rows = list(
            calls.base_calls(
                [site(6, "C", "G"), site(7, "T", "A")], reference=reference
            )
        )
        assert [(r["sample_name"], r["status"], r["bases"]) for r in rows] == [
            ("B", "no_record", None),
            ("A", "reference_block", "C/C"),
            ("B", "no_record", None),
            ("A", "no_record", None),
        ]


def test_invalid_input_and_early_exit(sources, tmp_path):
    paths, _ = sources
    with Callsets(paths, genome_build="GRCh38") as calls:
        for item in [
            site(8, "G", "G"),
            site(8, "GC", "G"),
            site(8, "G", "A,C"),
            {"chrom": "1", "pos": 2, "end": 7},
        ]:
            with pytest.raises(ValueError, match="point"):
                list(calls.base_calls([item]))
        for fields in ["DP", ["DP", "DP"], [""], ["not valid"]]:
            with pytest.raises(ValueError, match="FORMAT"):
                next(calls.base_calls([site(8, "G", "A")], fields=fields))
        with pytest.raises(ValueError, match="reference"):
            next(calls.base_calls([site(8, "G", "A")], reference=Path("fasta")))
        table = tmp_path / "sites.tsv"
        table.write_text("chrom\tpos\n1\t7\n1\t8\n")
        stream = calls.base_calls(table)
        assert next(stream)["status"] == "reference_required"
    assert list(stream) == []


def test_format_keys_are_disjoint_from_source_identifiers(tmp_path):
    path = indexed(
        tmp_path,
        "fields",
        [
            "1 3 ab T C . PASS . GT:name:depth.read 1/0:alias:12",
        ],
        names=("original",),
    )
    with Callsets({"sample": path}, genome_build="GRCh38") as calls:
        hit, miss = calls.base_calls(
            [site(3, "T", "C"), site(4, "C", "T")], fields=["name", "depth.read"]
        )
        assert hit["sample_name"] == miss["sample_name"] == "original"
        assert hit["format_name"] == "alias" and hit["format_depth.read"] == "12"
        assert miss["format_name"] is None and miss["format_depth.read"] is None


@pytest.mark.parametrize("csi", [True, False])
def test_unknown_carried_symbolic_calls_preserve_possible_conflict(tmp_path, csi):
    path = indexed(
        tmp_path,
        "repeat",
        [
            "1 10 repeat A C,<STR7>,<STR8> . PASS END=22;SVTYPE=STR GT 2/3 0/1",
            "1 15 snv A C . PASS . GT 1/1 1/1",
        ],
        names=("repeat", "literal"),
        csi=csi,
    )
    samples = {x: x for x in ("repeat", "literal")}
    with Callsets(
        dict.fromkeys(samples, path), genome_build="GRCh38", samples=samples
    ) as calls:
        rows = list(calls.base_calls([site(15, "A", "C")]))
        assert [
            (r["label"], r["status"], r["record_count"], r["alt_copies"]) for r in rows
        ] == [
            ("repeat", "unresolved_overlap", 2, None),
            ("repeat", "literal", 2, None),
            ("literal", "literal", 1, 2),
        ]
        assert rows[0]["record_end"] == 22


@pytest.mark.parametrize(
    ("chrom", "limit", "build"),
    [
        ("chrUn", 20, "GRCh38\n##contig=<ID=chrUn,length=20>"),
        ("1", 248956422, "GRCh38"),
    ],
)
def test_reference_spans_cannot_produce_dosage_beyond_contig(
    tmp_path, chrom, limit, build
):
    paths = {
        "mnp": indexed(
            tmp_path, "mnp", [f"{chrom} {limit} . AA AC . PASS . GT 1/1"], build=build
        ),
        "block": indexed(
            tmp_path,
            "block",
            [f"{chrom} {limit} . A <NON_REF> . PASS END={limit + 5} GT 0/0"],
            build=build,
        ),
    }
    with Callsets(paths, genome_build="GRCh38") as calls:
        sites = [{"chrom": chrom, "pos": limit + 1, "ref": "A", "alt": "C"}]
        rows = list(
            calls.base_calls(
                sites,
                reference=lambda *args: pytest.fail("reference outside chromosome"),
            )
        )
        assert len(rows) == 2
        for row in rows:
            assert row["status"] == (
                "outside_assembly_contig" if chrom == "1" else "outside_declared_contig"
            )
            assert row["record_count"] == 1 and row["gt"]
            assert row["bases"] is row["alt_copies"] is None


@pytest.mark.parametrize("placeholder", ["<*>", "<NON_REF>"])
def test_reference_block_retains_origin_of_span(tmp_path, placeholder):
    path = indexed(
        tmp_path,
        "shared",
        [
            f"1 2 mix A {placeholder} . PASS END=7 GT:LEN 0/0:. 0/0:3",
        ],
        names=("legacy", "local"),
    )
    samples = {x: x for x in ("legacy", "local")}
    with Callsets(
        dict.fromkeys(samples, path), genome_build="GRCh38", samples=samples
    ) as calls:
        rows = list(
            calls.base_calls(
                [site(3, "T", "G"), site(6, "C", "A")], reference=reference
            )
        )
        assert [(r["block_extent"], r["record_end"], r["bases"]) for r in rows] == [
            ("INFO/END", 7, "T/T"),
            ("FORMAT/LEN", 4, "T/T"),
            ("INFO/END", 7, "C/C"),
            (None, None, None),
        ]
