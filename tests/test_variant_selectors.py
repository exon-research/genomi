from __future__ import annotations

import pytest

from genomi.operations import call_operation
from genomi.operations.registry.errors import OperationError
from genomi.runtime import context


def resolve(**params):
    return call_operation("genomi.invoke", {"tool": "variant.resolve", "params": params})


@pytest.fixture(scope="module")
def genome(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("variant-selectors")
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
        monkeypatch.setenv("GENOMI_SESSION_ID", "variant-selectors")
        monkeypatch.chdir(tmp_path)
        source = tmp_path / "variants.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n"
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">\n'
            '##FORMAT=<ID=DP,Number=1,Type=Integer,Description="Depth">\n'
            '##FORMAT=<ID=GQ,Number=1,Type=Integer,Description="Quality">\n'
            "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tS\n"
            "1\t100\trs100;rs101\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t0/1:40:45\n"
            "1\t999\tfar\tG\tT\t.\tPASS\t.\tGT:DP:GQ\t0/1:40:45\n"
        )
        call_operation("genomi.parse_source", {"source": str(source), "genome_build": "GRCh38"})
        context.approve_agi_access(reason="Synthetic fixture")
        yield


@pytest.mark.parametrize("params", [
    {"chrom": "1", "pos": 2**63},
    {"region": f"1:100-{2**63}"},
    {"query": f"rs100 1:{2**63}:A:G"},
    {"query": f"1:100-{2**63}"},
])
def test_out_of_range_coordinates_are_refused_before_lookup(genome, params):
    with pytest.raises(OperationError) as refusal:
        resolve(**params)
    assert refusal.value.code == "out_of_scope_for_input"


@pytest.mark.parametrize("params", [
    {"chrom": "1", "pos": 100, "alt": "T"},
    {"chrom": "1", "pos": 100, "ref": "A"},
    {"chrom": "1", "pos": 100, "ref": "A", "alt": "<DEL"},
    {"chrom": "1", "pos": 100, "ref": "A", "alt": "G[chr2:123]"},
    {"rsid": "rs100", "alt": "T"},
    {"rsid": "rs100 rs999"},
    {"query": "chr1:100:A:<DEL>"},
    {"query": "chr1:100:A:T,<DEL>"},
    {"query": "chr1:100:A:"},
    {"query": "chr1:100 A>*"},
    {"query": "chr1:100 <DEL>"},
    {"query": "chr1:100:A:T/X"},
    {"query": "chr1:100 A:<DEL>"},
    {"query": "chr1:100:A:G,A"},
    {"chrom": "1", "pos": 100, "ref": "A", "alt": "G,"},
    {"query": "rs100 and chr1:100:A:TG[chr2:100["},
])
def test_partial_or_unsupported_selector_is_never_an_unfiltered_locus(genome, params):
    with pytest.raises(OperationError) as refusal:
        resolve(**params)
    assert refusal.value.code == "out_of_scope_for_input"
    assert refusal.value.details["coverage_state"] == "out_of_scope_for_input"


@pytest.mark.parametrize("params", [
    {"chrom": "1", "pos": 100, "ref": "a", "alt": "t,g"},
    {"query": "chr1:100:A:T,G"},
    {"query": "Does 1:100 A>T,G occur?"},
])
def test_query_keeps_every_requested_alternate(genome, params):
    result = resolve(**params)
    assert [(r["target_type"], r["ref"], r["alt"]) for r in result["resolved_targets"]] == [
        ("allele", "A", "T"), ("allele", "A", "G"),
    ]
    assert [m["alt"] for m in result["sample_context"]["matches"]] == ["G"]


@pytest.mark.parametrize("query", ["rs999", "RS100 rs999 rs101", "rs999 chr1:100", "rs999 rs999 rs100"])
def test_missing_coordinates_belong_to_the_unlocated_identifier(genome, query):
    result = resolve(query=query)
    assert [a["params"]["rsid"] for a in result["evidence_envelope"]["next_actions"]
            if a["action"] == "fetch_rsid_coordinates"] == ["rs999"]
    assert result["evidence_envelope"]["finding_state"] == ("not_assessed" if query == "rs999" else "evidence_present")


def test_locus_and_separate_allele_queries_remain_distinct(genome):
    assert resolve(query="chr1:100")["sample_context"]["matches"][0]["alt"] == "G"
    result = resolve(query="chr1:100:A:T, chr2:1,000:C:A.")
    assert [(t["pos"], t["alt"]) for t in result["resolved_targets"]] == [(100, "T"), (1000, "A")]


@pytest.mark.parametrize("alternate", ["<DEL>", "<Custom>", "A[chrUn:1[", "]chr2:73]G", "*"])
def test_explicit_vcf_alternates_keep_their_exact_identity(genome, alternate):
    result = resolve(chrom="1", pos=100, ref="A", alt=alternate)
    target, = result["resolved_targets"]
    assert (target["target_type"], target["ref"], target["alt"]) == ("allele", "A", alternate)
    assert result["sample_context"]["matches"] == []


@pytest.mark.parametrize("alternates", ["T,G", "G,T"])
def test_match_limit_keeps_genotype_support_for_each_selected_allele(genome, alternates):
    result = resolve(query=f"1:100:A:{alternates}", limit=1)
    assert [m["alt"] for m in result["sample_context"]["matches"]] == ["G"]
    support = result["support_context"]["genotype_support"]
    assert {row["alt"]: row["support_status"] for row in support} == {"T": "not_observed", "G": "supported"}
    assert result["evidence_envelope"]["observations"]["support_record_count"] == 2


@pytest.mark.parametrize("suffix", ["1:101", "2:101", "chr2:101", "2:101:A:T", "1:101-102", " 2:101-102"])
def test_region_ends_before_the_next_selector(genome, suffix):
    result = resolve(query=f"1:100-103,{suffix}")
    region, second = result["resolved_targets"]
    assert (region["start"], region["end"]) == (100, 103)
    assert second.get("pos", second.get("start")) == 101
    assert [row["pos"] for row in result["sample_context"]["matches"]] == [100]


def test_grouped_coordinates_and_selector_commas_can_coexist(genome):
    result = resolve(query="1:100-1,002,2:1,009-13,456,chr3:1,000:A:T")
    region, second, allele = result["resolved_targets"]
    assert (region["start"], region["end"]) == (100, 1002)
    assert (second["start"], second["end"]) == (1009, 13456)
    assert (allele["pos"], allele["alt"]) == (1000, "T")
    assert [row["pos"] for row in result["sample_context"]["matches"]] == [100, 999]


@pytest.mark.parametrize("params", [
    {"query": "1:101-103:A:T"},
    {"query": "1:101-103 A>T"},
    {"query": "1:100,00:A:G"},
    {"query": "1:100-103,00"},
    {"query": "1:100-103,,2:101"},
    {"query": "1:100-103,45,678"},
    {"query": "1:100,2,345"},
    {"query": "1:100-103-104"},
    {"query": "1:100-103,2:bad"},
    {"rsid": "rs101", "region": "1:100-99"},
    {"region": "1:100-103,00"},
    {"region": "1:100-103:A:T"},
])
def test_invalid_coordinates_cannot_widen_or_drop_a_target(genome, params):
    with pytest.raises(OperationError) as refusal:
        resolve(**params)
    assert refusal.value.code == "out_of_scope_for_input"


@pytest.mark.parametrize("query", [
    "1:100:A:T ,G", "1:100:A:T , G", "1:100 A>T ,G", "1:100 A / T , G",
    "1:100:A:t, g", "Do I have 1:100:A:T, G or both?", "Does 1:100:A:t, g occur?",
])
def test_alternate_separator_whitespace_does_not_drop_an_allele(genome, query):
    result = resolve(query=query)
    assert [target["alt"] for target in result["resolved_targets"]] == ["T", "G"]
    assert [m["alt"] for m in result["sample_context"]["matches"]] == ["G"]


@pytest.mark.parametrize("query", [
    "1:100 ALT=T", "1:100 REF=A ALT=T", "1:100 alt = T", "1:100 A T", "1:100 +T", "1:100 ΔT",
    "1:100:A:T / G", "1:100:A:T, X", "1:100:A:T, DEL", "1:100:A:T , <DEL>", "1:100:A:T,,G",
    "1:100:A:T ,", "1:100-103 ALT=T", "1:100, ALT=T", "1:100:A:T ,G/X",
    "rs101 rsBAD", "rs101, rs0", "rs101 rs012", "rs101 RS123bogus", "rs101 rs１２３",
    "1:100,rsBAD", "rs101 chr1:bad", "rs101 chr0:100", "1:100:A:G,chr1:bad",
    "rs101 ALT=T", "rs101:A:T", "rs101,,rs100", "rs101,", "1:100:A:t, x", "1:100:A:T, del",
    "1:100.5", "1:100-103.5", "1:100, 00", "1:100:A:T, X or G?",
])
def test_malformed_query_selectors_cannot_be_silently_ignored(genome, query):
    with pytest.raises(OperationError) as refusal:
        resolve(query=query)
    assert refusal.value.code == "out_of_scope_for_input"


@pytest.mark.parametrize(("query", "types"), [
    ("Do the rsIDs rs100 and RS101 match?", ["rsid", "rsid"]),
    ("What does the rsID rs101 mean?", ["rsid"]),
    ("Chromosome: 1:100, what is recorded?", ["locus"]),
    ("rs101: what about 1:100?", ["rsid", "locus"]),
    ("Do rs101/rs100 agree?", ["rsid", "rsid"]),
    ("Is 1:100 a variant?", ["locus"]),
    ("At 1:100, is there a G allele?", ["locus"]),
    ("Check 1:100-103, then rs101.", ["rsid", "region"]),
    ("At 1:100:A:G, can you show the evidence?", ["allele"]),
    ("At 1:100:A:G, a variant of interest, what was observed?", ["allele"]),
    ("1:100:A:T, rs999 and 1:100 A / G", ["rsid", "allele", "allele"]),
])
def test_query_text_distinguishes_selectors_from_surrounding_prose(genome, query, types):
    result = resolve(query=query)
    assert [target["target_type"] for target in result["resolved_targets"]] == types
