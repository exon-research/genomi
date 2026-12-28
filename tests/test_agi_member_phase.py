"""Keep phase within each contributing VCF when a sample has several callsets."""

from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

from genomi import project_haplotypes
from genomi.active_genome_index.integrity import verify_evidence
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed, open_reader
from genomi.active_genome_index.record_queries import query_records
from genomi.active_genome_index.site_join import join_sites
from genomi.active_genome_index.site_table import SiteTable
from genomi.runtime import context
from genomi.runtime.row_export import RowWriter
from tests.test_agi_append_review import _append, _parse, _reader, isolated as isolated
from tests.test_agi_portable import _export, _restore
from tests.test_multi_intake import group as combine, vcf


def _calls(name, kind, *rows):
    key, number, dtype, label = {
        "integer": ("PS", "1", "Integer", "7"),
        "text": ("PS", "1", "String", "block_A"),
        "implicit": ("", "", "", ""),
        "named": ("PSL", ".", "String", "left,right"),
        "invalid": ("PS", "2", "String", "7"),
    }[kind]
    fmt = "GT:DP:GQ" + (":" + key if key else "")
    lines = []
    for pos, ref, alt, gt, *override in rows:
        value = ":" + (override[0] if override else label) if key else ""
        lines.append(f"1 {pos} . {ref} {alt} . PASS . {fmt} {gt}:30:80{value}")
    entry = vcf(name, *lines)
    if key:
        header = f'##FORMAT=<ID={key},Number={number},Type={dtype},Description="Phase">\n'
        path = Path(entry["path"])
        path.write_text(path.read_text().replace("#CHROM", header + "#CHROM"))
    return entry


def _merged(kind, *, both_supplements=False):
    # 98 and 100 agree on the genotype across files. Opposite slots at
    # 298/300 and 398/400 really do conflict within a single file.
    inner = _calls("inner.vcf", kind, (100, "A", "C", "1|0"),
                   (200, "A", "C", "0|1"), (201, "A", "G", "0|1"),
                   (298, "TGA", "TGC", "0|1"), (300, "A", "C", "1|0"))
    outer = _calls("outer.vcf", kind, (98, "TGA", "TGC", "0|1"),
                   (202, "A", "T", "0|1"), (203, "A", "C", "0|1"),
                   (398, "TGA", "TGC", "0|1"), (400, "A", "C", "1|0"),
                   (500, "A", "C", "0|1"), (500, "A", "C", "1|0"))
    if both_supplements:
        base = vcf("base.vcf", "1 20 . T C . PASS . GT:DP:GQ 0/1:30:80")
        parent = _parse(_append(_parse(base["path"]), inner))
    else:
        parent = _parse(inner["path"])
    run = _parse(_append(parent, outer))
    for entry in (inner, outer):
        Path(entry["path"]).unlink()
    return run


def _check_calls(reader):
    sites = [("1", pos) for pos in (98, 100, 298, 300, 398, 400, 500)]
    assert [r["state"] for r in reader.classify_site_calls(sites)] == (
        ["called"] * 2 + ["conflicting_calls"] * 5
    )
    with reader.locus_genotypes() as resolver:
        for chrom, pos in sites:
            ref, alt = ("A", "C") if pos % 100 == 0 else ("TGA", "TGC")
            support = resolver.resolve_locus_genotype(chrom, pos, ref, alt)
            if pos <= 100:
                assert support["support_status"] == "supported"
                assert support["sample_observation"]["alt_allele_count"] == 1
            else:
                assert support["site_observation"]["site_status"] == "conflicting_genotypes"
    doses = reader.dosage_for_variants([
        dict(chrom="1", pos=p, variant_index=i, effect_weight=1, effect_allele="TGC", other_allele="TGA")
        for i, p in enumerate((98, 298, 398))
    ])
    assert doses[0]["effect_allele_dosage"] == 1
    assert [r["reason"] for r in doses[1:]] == ["conflicting_genotype_calls"] * 2


def _check_pairs(group):
    # Preserve both within-file links and allow just one independent swap.
    assert project_haplotypes(json.loads(json.dumps(group)), "AAAA").pairs == (
        ("AAAA", "CGTC"), ("AATC", "CGAA"),
    )


@pytest.mark.parametrize("kind", ["integer", "text", "implicit", "named"])
@pytest.mark.parametrize("both_supplements", [False, True])
def test_phase_is_local_to_the_contributing_vcf(tmp_path, kind, both_supplements):
    run = _merged(kind, both_supplements=both_supplements)
    reader = _reader(run)
    _check_calls(reader)
    (group,) = query_records(reader, ["1:200-203"], None)["regions"]
    _check_pairs(group)
    if kind == "text":
        assert [r["sample"]["PS"] for r in group["records"]] == ["block_A"] * 4
    sites = tmp_path / "sites.tsv"
    sites.write_text("chrom\tpos\tend\n1\t200\t203\n")
    data = BytesIO()
    join_sites(reader, SiteTable(sites, "GRCh38", None), RowWriter(data), mask_path=None, overlaps_only=False)
    _check_pairs(json.loads(data.getvalue()))


@pytest.mark.parametrize("primary,secondary", [("integer", "text"), ("text", "integer"), ("integer", "invalid")])
def test_supplement_retains_its_own_ps_declaration(primary, secondary):
    def pair(name, kind, pos):
        return _calls(name, kind, (pos, "A", "C", "0|1", "007"), (pos + 1, "A", "G", "0|1", "7"))

    parent = _parse(pair("first.vcf", primary, 10)["path"])
    reader = _reader(_parse(_append(parent, pair("second.vcf", secondary, 20))))
    groups = query_records(reader, ["1:10-11", "1:20-21"], None)["regions"]
    for kind, group in zip((primary, secondary), groups, strict=True):
        result = project_haplotypes(group, "AA")
        if kind == "invalid":
            assert result.reason == "unsupported_phase"
        else:
            assert len(result.pairs) == (2 if kind == "text" else 1)


def test_different_file_does_not_excuse_discordant_dosage():
    inner = _calls("inner.vcf", "text", (100, "A", "C", "1|0"))
    outer = _calls("outer.vcf", "text", (98, "TGA", "TGC", "1|1"))
    reader = _reader(_parse(_append(_parse(inner["path"]), outer)))
    assert [r["state"] for r in reader.classify_site_calls([("1", 98), ("1", 100)])] == ["conflicting_calls"] * 2
    support = reader.resolve_locus_genotype("1", 100, "A", "C")
    assert support["site_observation"]["site_status"] == "conflicting_genotypes"


def test_fresh_combined_import_keeps_all_phase_namespaces_distinct():
    files = [_calls(f"part-{i}.vcf", "implicit", (pos, "A", "C", "0|1"), (pos + 1, "A", "G", "0|1"))
             for i, pos in enumerate((10, 12, 14))]
    run = _parse(combine(*files))
    reader = _reader(run)
    assert reader.verify_integrity(run["agi_member_digests"])["integrity"] == "verified"
    (window,) = query_records(reader, ["1:10-15"], None)["regions"]
    assert len(project_haplotypes(window, "AAAAAA").pairs) == 4


def test_phase_survives_portable_restore_without_the_vcfs(tmp_path, monkeypatch):
    run = _merged("text", both_supplements=True)
    saved = _export(run)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "restored"))
    _restore(saved)
    reader = _reader(context.active_accessible_agi_record())
    _check_calls(reader)
    _check_pairs(query_records(reader, ["1:200-203"], None)["regions"][0])


@pytest.mark.parametrize("kind", ["text", "integer", "invalid", "duplicate", "malformed"])
def test_redacting_primary_header_keeps_phase_evidence(tmp_path, monkeypatch, kind):
    declared = "text" if kind in {"duplicate", "malformed"} else kind
    entry = _calls("primary.vcf", declared,
                   (10, "A", "C", "0|1", "007"), (11, "A", "G", "0|1", "7"),
                   (98, "TGA", "TGC", "0|1", "007"), (100, "A", "C", "1|0", "7"))
    path = Path(entry["path"])
    text = path.read_text().replace('Description="Phase"', f'Description="Phase from {path}"')
    if kind == "duplicate":
        extra = '##FORMAT=<ID=PS,Number=1,Type=Integer,Description="Phase">\n'
        text = text.replace("#CHROM", extra + "#CHROM")
    if kind == "malformed":
        text = text.replace("Number=1", "Number=1,Number=1")
    path.write_text(text)
    run = _parse(entry["path"])
    path.unlink()

    def check(reader):
        (group,) = query_records(reader, ["1:10-11"], None)["regions"]
        projection = project_haplotypes(group, "AA")
        if kind in {"text", "integer"}:
            assert len(projection.pairs) == (2 if kind == "text" else 1)
        else:
            assert projection.reason == "unsupported_phase"
        state = "conflicting_calls" if kind == "integer" else "called"
        assert [r["state"] for r in reader.classify_site_calls([("1", 98), ("1", 100)])] == [state] * 2

    check(_reader(run))
    saved = _export(run)
    assert str(path).encode() not in Path("backup.agi").read_bytes()
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "restored"))
    _restore(saved)
    check(_reader(context.active_accessible_agi_record()))


def test_integrity_checks_offsets_against_projected_observations(tmp_path):
    run = _merged("integer", both_supplements=True)
    index = tmp_path / "offsets.sqlite"
    shutil.copyfile(run["agi_path"], index)
    with closing(sqlite3.connect(index)) as db:
        db.row_factory = sqlite3.Row
        # Check both an absent row and a swap of two valid, distinct member offsets.
        db.execute("update records set offset=-1000 where pos=201")
        with pytest.raises(ValueError, match="invalid_supplement_offset"):
            verify_evidence(db, run["agi_member_digests"])
        db.rollback()
        left, right = (r[0] for r in db.execute("select offset from records where pos in (201,202) order by pos"))
        db.execute("update records set offset=case pos when 201 then ? else ? end where pos in (201,202)",
                   (right, left))
        with pytest.raises(ValueError, match="invalid_supplement_offset"):
            verify_evidence(db, run["agi_member_digests"])


def test_unattributed_phased_rows_cannot_claim_primary_links(tmp_path):
    run = _merged("integer")
    index = tmp_path / "unattributed.sqlite"
    shutil.copyfile(run["agi_path"], index)
    with closing(sqlite3.connect(index)) as db:
        db.execute("delete from metadata where key='agi_phase_ranges'")
        db.commit()
    reader = open_reader(index, need=ActiveGenomeIndexNeed.REFERENCE)
    assert reader.resolve_locus_genotype("1", 100, "A", "C")["support_status"] == "supported"
    primary, mixed = query_records(reader, ["1:200-201", "1:200-203"], None)["regions"]
    assert project_haplotypes(primary, "AA").pairs == (("AA", "CG"),)
    assert project_haplotypes(mixed, "AAAA").reason == "unsupported_phase"


def test_retained_phase_ranges_must_match_member_rows(tmp_path):
    run = _merged("integer", both_supplements=True)
    index = tmp_path / "bad-ranges.sqlite"
    shutil.copyfile(run["agi_path"], index)
    with closing(sqlite3.connect(index)) as db:
        db.row_factory = sqlite3.Row
        first, second = json.loads(db.execute("select value from metadata where key='agi_phase_ranges'").fetchone()[0])
        lo, hi, member, flag = first
        for invalid in ([lo, hi, member, 0], [lo, hi, 0, flag], [lo, hi - 1, member, flag],
                        [lo, hi + 1, member, flag], [lo, hi, second[2], flag]):
            db.execute("update metadata set value=? where key='agi_phase_ranges'", (json.dumps([invalid, second]),))
            with pytest.raises(ValueError, match="invalid_phase_ranges"):
                verify_evidence(db, run["agi_member_digests"])
