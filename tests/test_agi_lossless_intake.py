"""Field-level expectations at the array and VCF intake boundary."""

from unittest.mock import patch

import pytest

from genomi.active_genome_index import _agi_schema
from genomi.active_genome_index.agi_info import InfoReader
from genomi.active_genome_index.reader import ActiveGenomeIndexNeed
from genomi.operations import call_operation
from genomi.operations.registry.agi_access import open_agi
from tests.support.active_genome_index.contract_fixtures import ActiveGenomeIndexContractFixtureMixin


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "db"))
    monkeypatch.setenv("GENOMI_CONTEXT", "")
    monkeypatch.setenv("GENOMI_SESSION_ID", "fidelity-test")
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")


def _build(source, fmt, *, force=False):
    result = call_operation("genomi.parse_source", dict(
        source=str(source), genome_build="GRCh37", parallel_workers=1, force=force,
    ))
    assert result["source_format"] == fmt
    reader = open_agi(need=ActiveGenomeIndexNeed.REFERENCE, action="synthetic storage test")
    assert reader.complete
    return reader


@pytest.mark.parametrize("provider", ["23andme", "livingdna", "ancestrydna", "myheritage", "ftdna"])
def test_missing_array_alleles_remain_unresolved(tmp_path, provider):
    fixtures = ActiveGenomeIndexContractFixtureMixin()
    source = next(writer(tmp_path / "sample") for case, fmt, writer in fixtures._source_cases()
                  if fmt == provider and case.endswith(("_csv", "_txt")))
    sep = "," if provider in {"ftdna", "myheritage"} else "\t"
    calls = [("", ""), ("AAG", "AAG")]
    if provider == "ancestrydna":
        calls = [("\t", "--"), ("\tG", "-G"), ("G\t", "G-"), ("A\tAG", "AAG")]
    with source.open("ab") as f:
        for i, (raw, _) in enumerate(calls):
            f.write((sep.join([f"rs88{i}", "1", str(i + 2000), raw]) + "\r\n").encode())
    agi = _build(source, provider)
    groups = agi.query_anchors([f"rs88{i}" for i in range(len(calls))])
    assert [len(group) for group in groups] == [1] * len(calls)
    assert [group[0]["genotype"] for group in groups] == [g for _, g in calls]
    for (record,) in groups:
        assert record["record_kind"] == "array_no_call"
        assert record["observed_alleles"] == []
    panel = [dict(chrom="1", pos=i + 2000, variant_index=i, effect_allele="G", effect_weight=1)
             for i in range(len(calls))]
    assert all(item["status"] == "missing" for item in agi.dosage_for_variants(panel))
    assert _build(source, provider).verified_snapshot_id == agi.verified_snapshot_id


class _Annotated(ActiveGenomeIndexContractFixtureMixin):
    def _enrich(self, raw):
        lines = raw.splitlines()
        for i in range(1, 131):
            info = f"N={i:04};F=0.00100,0.007;FLAG;LABEL=" + "αβ" * 60
            if i == 62:
                info += "A" * 80000
            lines.append(f"1\t{2000+i}\trs{i};alt{i}\tA\tC,G\t19.00\tPASS\t{info}\tGT:FT\t2|1:PASS")
        return "\r\n".join(lines) + "\r\n"

    def _contract_vcf_text(self):
        return self._enrich(super()._contract_vcf_text())

    def _contract_gvcf_text(self):
        return self._enrich(super()._contract_gvcf_text())


@pytest.mark.parametrize("case,fmt,writer", [
    spec for spec in _Annotated()._source_cases() if spec[1] in ("vcf", "gvcf")
])
def test_wrapped_fields_survive_packing_and_source_removal(tmp_path, case, fmt, writer):
    source = writer(tmp_path / case)
    text = _Annotated()._contract_gvcf_text() if fmt == "gvcf" else _Annotated()._contract_vcf_text()
    header = [s for s in text.splitlines() if s.startswith("#")]
    lines = [s for s in text.splitlines() if not s.startswith("#")]
    with patch.object(_agi_schema, "pack_info", side_effect=lambda db, values: list(values)):
        uncompressed = _build(source, fmt)
    agi = _build(source, fmt, force=True)
    source.unlink()
    assert agi.verified_snapshot_id != uncompressed.verified_snapshot_id
    assert [*agi.header().meta, "\t".join(agi.header().columns)] == header
    with uncompressed.connect() as old, agi.connect() as db:
        decode = InfoReader(db)
        sql = "select * from records order by offset, sample_index"
        count = 0
        for original, stored, expected in zip(old.execute(sql), db.execute(sql), lines, strict=True):
            decoded = dict(stored)
            count += isinstance(decoded["info"], int)
            decoded["info"] = decode(decoded["info"])
            assert decoded == dict(original)
            fields = ("chrom", "pos", "rsid", "ref", "alt", "qual", "filter", "info", "format", "sample")
            assert "\t".join("." if decoded[k] is None else str(decoded[k]) for k in fields) == expected
        assert count >= 130
    assert agi.query_anchors(["alt62", "rs4", ("1", 2099)]) == uncompressed.query_anchors(
        ["alt62", "rs4", ("1", 2099)]
    )
