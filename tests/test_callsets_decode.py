"""Direct observation groups from caller-selected VCF rows and edited records."""

import pysam
import pytest

from genomi import Callsets, project_haplotypes
from genomi._python_api import python_matches

BUILD = "GRCh38"
COLUMNS = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tA"
HEADER = "##reference=GRCh38\n##contig=<ID=chr1,length=120>\n" + COLUMNS
ROW = "chr1\t102\tx\tC\tT,G\t23.00100\tPASS\tK=3\tGT:AD:PS:FT\t0|2:7,0,8:5"


def test_raw_records_match_indexed_query_and_project(tmp_path):
    header = "##fileformat=VCFv4.2\n" + HEADER + "\tB\n"
    rows = [
        "chr1\t98\t.\tT\tC\t.\tPASS\t.\tGT\t0/1\t1/1",
        ROW + "\t1/1:0,8,0:5:PASS",
        "chr1\t103\t.\tG\tA\t.\tq10\t.\tGT:PS:FT\t1|0:5:q10\t0/0:.:PASS",
        "chr1\t104\t.\tT\tC\t.\tPASS\t.\tGT\t0/1\t1/1",
    ]
    path = tmp_path / "calls.vcf"
    path.write_text(header + "\n".join(rows) + "\n")
    indexed = pysam.tabix_index(str(path), preset="vcf")
    with Callsets({"s": indexed}, samples={"s": "A"}, genome_build=BUILD) as panel:
        expected = panel.query(1, 102, 103, ref="C", alt="G")
    for supplied in (header, iter(header.splitlines(keepends=True))):
        group = Callsets.decode(
            iter(rows),
            1,
            102,
            103,
            genome_build="hg38",
            sample="A",
            header=supplied,
            ref="C",
            alt="G",
        )
        assert group == expected["s"]
        first, second = group["records"]
        assert first["sample"] == {"GT": "0|2", "AD": "7,0,8", "PS": "5", "FT": ""}
        assert first["allele_links"][0]["copies"] == 1
        assert first["qual"] == "23.00100"
        assert second["filter"] == "q10"
        result = project_haplotypes(group, "CG")
        assert result.pairs == (("CA", "GG"),)
        assert result.unverified_filters == (0, 1)


def test_inline_header_aliases_duplicates_and_sample_specific_overlap():
    block = "chr1\t90\t.\tA\tG,<NON_REF>\t.\tPASS\tEND=116\tGT:LEN\t0/0:13\t0/1:."
    stream = [HEADER.splitlines()[0], COLUMNS + "\tB\r\n", ROW + "\t0/0", block, block]
    for name, order in [("A", [102, 90, 90]), ("B", [102])]:
        group = Callsets.decode(iter(stream), "1", 102, genome_build=BUILD, sample=name)
        assert group["sample_name"] == name
        assert [r["pos"] for r in group["records"]] == order
        assert all(r["end"] == 102 for r in group["records"])
    group = Callsets.decode(HEADER + "\n" + ROW + "\n", 1, 102, genome_build=BUILD)
    assert group["records"][0]["allele_counts"] == [1, 0, 1]


def live_record():
    h = pysam.VariantHeader()
    h.contigs.add("chr1", length=120)
    for name in ("A", "B"):
        h.add_sample(name)
    for key, kind in (("GT", "String"), ("PS", "Integer"), ("DP", "Integer")):
        h.formats.add(key, 1, kind, key)
    record = h.new_record(contig="chr1", start=101, alleles=("C", "T"), filter="PASS")
    record.samples["A"]["GT"] = (1, 1)
    chosen = record.samples["B"]
    chosen["GT"] = (1, 0)
    chosen.phased = True
    chosen["PS"] = 8
    chosen["DP"] = 13
    return record


def test_live_edits_snapshot_before_iterator_advances():
    record = live_record()

    def changed():
        yield record
        record.samples["B"]["GT"] = (None, None)
        yield record

    group = Callsets.decode(changed(), 1, 102, genome_build=BUILD, sample="B")
    first, masked = group["records"]
    assert first["sample"] == {"GT": "1|0", "PS": "8", "DP": "13"}
    assert first["allele_counts"] == [1, 1]
    assert masked["genotype"] == str(record).split("\t")[-1].split(":")[0]
    assert masked["allele_counts"] is None
    assert project_haplotypes(group, "C").reason == "incomplete_call"


@pytest.mark.parametrize("mode", ["w", "wb"])
def test_subset_live_iterator_from_unindexed_vcf_or_bcf(tmp_path, mode):
    record = live_record()
    path = tmp_path / ("calls.bcf" if mode == "wb" else "calls.vcf")
    with pysam.VariantFile(str(path), mode, header=record.header) as out:
        out.write(record)
    with pysam.VariantFile(str(path)) as reader:
        reader.subset_samples(["B"])
        kept = (r for r in reader if tuple(r.filter) == ("PASS",))
        group = Callsets.decode(kept, 1, 102, genome_build=BUILD, header=reader.header)
        assert group["sample_name"] == "B"
        assert group["records"][0]["genotype"] == "1|0"
        assert project_haplotypes(group, "C").pairs == (("C", "T"),)
        empty = Callsets.decode(
            reader, 1, 102, genome_build=BUILD, header=reader.header
        )
        assert empty["coverage_state"] == "in_scope_empty"
        assert project_haplotypes(empty, "C").reason == "no_records"


def test_empty_stream_needs_valid_sample_and_respects_declared_bounds():
    with pytest.raises(ValueError, match="header"):
        Callsets.decode([], 1, 102, genome_build=BUILD, sample="A")
    for header, sample in [(HEADER, "B"), (HEADER + "\tB", None), (HEADER, ["A"])]:
        with pytest.raises(ValueError, match="sample"):
            Callsets.decode(
                [], 1, 102, genome_build=BUILD, sample=sample, header=header
            )
    outside = Callsets.decode(HEADER.splitlines(), 1, 121, genome_build=BUILD)
    assert outside["coverage_state"] == "out_of_scope_for_input"
    assert outside["reason"] == "outside_declared_contig"
    other = Callsets.decode([ROW], 2, 102, genome_build=BUILD, header=HEADER)
    assert other["coverage_state"] == "in_scope_empty"


def test_outside_ref_keeps_raw_call_but_blocks_counts_links_and_projection():
    row = "chr1\t120\t.\tAC\tA\t.\tPASS\t.\tGT\t0/1"
    group = Callsets.decode(
        [row], 1, 120, genome_build=BUILD, header=HEADER, ref="AC", alt="A"
    )
    assert group["end"] == 121
    (record,) = group["records"]
    assert record["genotype"] == "0/1"
    assert record["allele_counts"] is record["allele_links"][0]["copies"] is None
    assert project_haplotypes(group, "AC").reason == "outside_declared_contig"


@pytest.mark.parametrize(
    "row",
    [
        ROW + "\t0/0",
        ROW + "\n" + ROW,
        ROW.replace("102", "0102"),
        ROW.replace("102", "121"),
        ROW.replace("GT:AD", "AD:GT"),
        ROW.replace("chr1", "."),
        COLUMNS,
    ],
)
def test_invalid_text_rows(row):
    with pytest.raises(ValueError):
        Callsets.decode([row], 1, 102, genome_build=BUILD, header=HEADER)


def test_invalid_headers_and_sites():
    for header in (
        None,
        COLUMNS + "\tA",
        HEADER + "\n" + ROW,
        HEADER.replace("38", "37"),
    ):
        with pytest.raises(ValueError):
            Callsets.decode([ROW], 1, 102, genome_build=BUILD, header=header)
    for options in ({"ref": "C"}, {"alt": "A"}, {"end": 101}, {"end": 2**31}):
        with pytest.raises(ValueError):
            Callsets.decode([ROW], 1, 102, genome_build=BUILD, header=HEADER, **options)


def test_incompatible_streams_and_header_mutation():
    record = live_record()
    options = dict(genome_build=BUILD, sample="B")
    with pytest.raises(ValueError, match="header"):
        Callsets.decode([record], 1, 102, header=HEADER, **options)
    with pytest.raises(ValueError, match="header"):
        Callsets.decode([record, live_record()], 1, 102, **options)
    for records in ([record, str(record)], [str(record), record]):
        with pytest.raises(TypeError, match="VariantRecord"):
            Callsets.decode(records, 1, 102, header=record.header, **options)

    def changed_before_first():
        record.header.add_meta("source", "other")
        yield record

    with pytest.raises(ValueError, match="header"):
        Callsets.decode(changed_before_first(), 1, 102, header=record.header, **options)

    def changed():
        yield record
        record.header.add_meta("reference", "GRCh37")

    with pytest.raises(ValueError, match="header"):
        Callsets.decode(changed(), 1, 102, **options)


def test_discover_record_projection():
    assert (
        "Callsets.decode"
        in python_matches("raw VCF sequence projection")["genomi.Callsets"]
    )


@pytest.mark.parametrize("text", [False, True])
def test_supplied_live_header_cannot_change_during_filtering(text):
    record = live_record()

    def changed():
        if text:
            yield str(record)
        record.header.add_meta("reference", "GRCh37")

    with pytest.raises(ValueError, match="header"):
        Callsets.decode(changed(), 1, 102, header=record.header, sample="B", genome_build=BUILD)


def test_discover_filtered_inputs():
    assert "Callsets.decode" in python_matches("BCF projection")["genomi.Callsets"]
    assert "Callsets.decode" in python_matches("filtered VCF haplotypes")["genomi.Callsets"]


def test_decode_many_text_windows_from_a_single_header_iterator():
    header = HEADER + "\tB"
    rows = [ROW + "\t1/1"]
    decode = Callsets.decoder(iter(header.splitlines()), sample="A", genome_build="hg38")
    for left, right in [(104, 117), (102, 102), (1, 103), (121, 122)]:
        group = decode(iter(rows), 1, left, right, ref="C", alt="G")
        expected = Callsets.decode(
            iter(rows), 1, left, right, ref="C", alt="G", header=header,
            sample="A", genome_build=BUILD,
        )
        assert group == expected
        group["records"].clear()
    chosen = decode(rows, "chr1", 102)
    assert chosen["records"][0]["sample"]["GT"] == "0|2"
    assert project_haplotypes(chosen, "C").pairs == (("C", "G"),)
    assert decode([], 1, 102)["coverage_state"] == "in_scope_empty"


@pytest.mark.parametrize("when", ["between", "first", "empty", "last"])
def test_decoder_validates_live_header_at_each_use(when):
    record = live_record()
    decode = Callsets.decoder(record.header, genome_build=BUILD, sample="B")
    group = decode([record], 1, 102)
    assert group["records"][0]["allele_counts"] == [1, 1]
    record.samples["B"]["GT"] = (1, 1)
    assert decode([record], 1, 102)["records"][0]["allele_counts"] == [0, 2]
    assert group["records"][0]["allele_counts"] == [1, 1]

    def mutate():
        record.header.add_meta("source", "changed")

    def source():
        if when == "first":
            mutate()
        if when != "empty":
            yield str(record)
        if when in ("last", "empty"):
            mutate()

    if when == "between":
        mutate()
    with pytest.raises(ValueError, match="header"):
        decode(source(), 1, 102)


def test_decoder_enforces_source_and_rejects_invalid_windows():
    with pytest.raises(ValueError, match="sample"):
        Callsets.decoder(HEADER + "\tB", genome_build=BUILD)
    with pytest.raises(ValueError):
        Callsets.decoder(HEADER, genome_build="hg19")
    with pytest.raises(ValueError, match="header"):
        Callsets.decoder([], genome_build=BUILD)
    decode = Callsets.decoder(HEADER, genome_build=BUILD)
    for rows in ([COLUMNS, ROW], [ROW + "\t0/0"], [live_record()]):
        with pytest.raises(ValueError, match="header"):
            decode(rows, 1, 102)
    for chrom, pos in [("#chr1", 102), ("1\tx", 102), ("", 102), ("1", 0), ("1", 1.5)]:
        with pytest.raises(ValueError):
            decode([ROW], chrom, pos)
    with pytest.raises(ValueError, match="span"):
        decode([], 1, 102, 102, ref="CT", alt="T")
    assert decode([ROW], 1, 102)["sample_name"] == "A"
    assert "Callsets.decoder" in python_matches("reuse header VCF")["genomi.Callsets"]


def test_validate_before_advancing_caller_iterator():
    header = HEADER + "\tB"
    rows = iter([ROW + "\t1/1"])
    options = {"header": header, "genome_build": BUILD}
    with pytest.raises(ValueError, match="sample"):
        Callsets.decode(rows, 1, 102, **options)
    for chrom in (True, 1.1):
        with pytest.raises(ValueError, match="contig"):
            Callsets.decode(rows, chrom, 102, sample="A", **options)
    group = Callsets.decode(rows, 1, 102, sample="B", **options)
    assert group["records"][0]["allele_counts"] == [0, 2, 0]


def test_blank_sample_name_is_invalid_in_both_readers(tmp_path):
    bad = HEADER[:-1] + "  "
    with pytest.raises(ValueError, match="sample"):
        Callsets.decoder(bad, genome_build=BUILD)
    path = tmp_path / "calls.vcf"
    path.write_text("##fileformat=VCFv4.2\n" + bad + "\n" + ROW + "\n")
    indexed = pysam.tabix_index(str(path), preset="vcf")
    with pytest.raises(ValueError, match="sample"):
        with Callsets({"s": indexed}, genome_build=BUILD) as panel:
            panel.query("1", 102)


@pytest.mark.parametrize(
    "declaration,ps",
    [
        ("", "strand_01"),
        ("", "007"),
        ('##FORMAT=<ID=PS,Number=.,Type=String,Description="List">\n', "007"),
        ('##FORMAT=<ID=PS,Number=1,Type=Float,Description="Float">\n', "7"),
    ],
)
def test_live_ambiguous_ps_cannot_establish_an_order(tmp_path, declaration, ps):
    # HTSlib adds a synthetic scalar String declaration for undeclared PS
    # on first use, and may serialize floats as integer-looking values.
    path = tmp_path / "ambiguous.vcf"
    path.write_text(
        "##fileformat=VCFv4.3\n"
        '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
        f"{declaration}{HEADER}\n"
        f"chr1\t102\t.\tC\tT\t.\tPASS\t.\tGT:PS\t0|1:{ps}\n"
        f"chr1\t103\t.\tG\tA\t.\tPASS\t.\tGT:PS\t1|0:{ps}\n"
    )
    with pysam.VariantFile(str(path)) as vcf:
        records = list(vcf)
        text = str(vcf.header)
        read = Callsets.decoder(vcf.header, genome_build=BUILD)
        snapshot = Callsets.decoder(text, genome_build=BUILD)
        for group in (
            Callsets.decode(records, 1, 102, 103, genome_build=BUILD),
            Callsets.decode(records, 1, 102, 103, genome_build=BUILD, header=vcf.header),
            read(records, 1, 102, 103),
            read(map(str, records), 1, 102, 103),
            snapshot(records, 1, 102, 103),
        ):
            assert [r["sample"]["PS"] for r in group["records"]] == [ps, ps]
            assert [r["allele_counts"] for r in group["records"]] == [[1, 1]] * 2
            assert project_haplotypes(group, "CG").reason == "unsupported_phase"
