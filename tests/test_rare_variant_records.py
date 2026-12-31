"""An observation identifies an allele, not one interchangeable set of ClinVar fields."""

from __future__ import annotations

import gzip
from pathlib import Path
from unittest.mock import patch

from genomi.evidence import build_clinvar_gene_index, import_clinvar_vcf, import_population_vcf
from genomi.operations import call_operation
from genomi.runtime import liftover
from genomi.runtime.sqlite_support import connect_sqlite
from tests.test_rare_variant_assessment import SCREEN, TRIAGE, _gene, _vcf
from tests.test_rare_variants import SINGLE, RareVariantTestCase, _fixture_gene_id

EXPERT = "reviewed_by_expert_panel"
CONFLICT = "Conflicting_classifications_of_pathogenicity"


def _record(
    pos: int, variation: int | None, gene: str, consequence: str, *,
    label: str = "Pathogenic", review: str = SINGLE, alt: str = "G", extra: str = "",
) -> str:
    # Different assertions may share the allele ID and even lack a variation ID.
    info = (
        f"ALLELEID={pos};GENEINFO={gene}:{_fixture_gene_id(gene)};CLNSIG={label};CLNREVSTAT={review};"
        f"CLNDN=Trait_{gene};CLNHGVS=example.{gene};MC=SO:0|{consequence}{extra}"
    )
    return f"1\t{pos}\t{variation or '.'}\tA\t{alt}\t.\t.\t{info}"


class RareVariantRecordTests(RareVariantTestCase):
    def test_sample_identifiers_agree_in_triage_screen_and_clinvar(self):
        labels = {
            100: ("local_42", None),
            101: ("local_42;rs123", "rs123"),
            102: ("rs123;rs456", None),
            103: ("rs123;rs123", "rs123"),
            104: ("rs0", None),
            105: ("rs123", "rs123"),
        }
        self._parse("labels.vcf", _vcf(*(
            f"1 {pos} {label} A G . PASS . GT:DP:GQ 0/1:30:90" for pos, (label, _) in labels.items()
        )))
        self._install_clinvar([_record(pos, pos, "BRCA1", "missense_variant") for pos in labels])
        matches = call_operation("clinvar.query_matches", {"genes": ["BRCA1"]})["match_records"]
        for rows in [
            [match["sample_call"] for match in matches],
            [row["variant"] for row in call_operation(TRIAGE, {})["candidates"]],
            [row["variant"] for row in call_operation(SCREEN, {})["findings"]],
        ]:
            self.assertEqual({row["pos"] for row in rows}, set(labels))
            for row in rows:
                label, rsid = labels[row["pos"]]
                self.assertEqual(row.get("rsid"), rsid)
                self.assertEqual(row.get("sample_record_id"), label if label != rsid else None)

    def test_each_triage_list_can_expand_with_the_same_criteria(self):
        self._parse("matches.vcf", _vcf(*(
            f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:30:90" for pos in range(100, 129)
        )))
        self._install_clinvar([
            _record(pos, pos, "BRCA1", "missense_variant", extra=";AF_EXAC=0.06" if pos >= 103 else "")
            for pos in range(100, 129)
        ])
        key = "pathogenic_assertions_above_frequency_threshold"
        result = call_operation(TRIAGE, {"limit": 2, "min_depth": 28, "max_population_frequency": 0.02})
        envelope = result["evidence_envelope"]
        self.assertEqual([r["variant"]["pos"] for r in result[key]], [103, 104])
        self.assertEqual(envelope["observations"][key + "_count"], 26)
        self.assertEqual(envelope["observations"]["listed_" + key + "_count"], 2)
        self.assertEqual(envelope["observations"][key + "_beyond_limit"], 24)
        actions = {a["action"]: a for a in envelope["next_actions"]}
        self.assertEqual(actions["list_remaining_candidates"]["params"]["limit"], 3)
        action = actions["list_remaining_" + key]
        self.assertEqual(action["params"]["min_depth"], 28)
        self.assertEqual(action["params"]["max_population_frequency"], 0.02)
        expanded = call_operation("genomi.invoke", {"tool": action["operation"], "params": action["params"]})
        self.assertEqual([row["variant"]["pos"] for row in expanded[key]], list(range(103, 129)))
        self.assertEqual(expanded[key][-1]["genotype"]["call_confidence"], "confident")
        self.assertEqual(expanded["evidence_envelope"]["observations"][key + "_beyond_limit"], 0)
        self.assertEqual(expanded[key], call_operation(TRIAGE, {**action["params"], "limit": 1000})[key])

    def test_triage_uses_one_eligible_record_including_its_conflict_details(self):
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:25:80",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 300 . A G . PASS . GT:DP:GQ 0/1:37:80",
        ))
        records = [
            _record(100, None, "OTHER", "nonsense", label=CONFLICT, review=EXPERT,
                    extra=";RS=301;CLNSIGCONF=Benign(2)|Uncertain_significance(1)"),
            _record(100, None, "FIRST", "synonymous_variant", label=CONFLICT,
                    extra=";RS=302;CLNSIGCONF=Likely_pathogenic(1)|Uncertain_significance(1)"),
            _record(200, 21, "SECOND", "synonymous_variant", label="Uncertain_significance", review=EXPERT),
            _record(200, 22, "THIRD", "missense_variant", label="Uncertain_significance", extra=";RS=303"),
            _record(300, 31, "OTHER", "nonsense", label="Benign", extra=";RS=304;CLNSIGCONF=Pathogenic(1)"),
            _record(300, 32, "FOURTH", "synonymous_variant", label=CONFLICT),
        ]
        for ordered in (records, list(reversed(records))):
            self._install_clinvar(ordered)
            result = call_operation(TRIAGE, {})
            self.assertEqual([r["gene"] for r in result["candidates"]], ["FIRST", "THIRD"])
            first, third = result["candidates"]
            self.assertEqual(first["clinvar"]["classification"], "conflicting_with_pathogenic_submission")
            self.assertEqual(first["clinvar"]["conditions"], ["Trait FIRST"])
            self.assertEqual(first["clinvar"]["review_stars"], 1)
            self.assertEqual(first["variant"]["rsid"], "rs302")
            self.assertEqual(first["variant"]["hgvs"], "example.FIRST")
            self.assertEqual(first["consequence"]["terms"], ["synonymous_variant"])
            self.assertEqual(third["clinvar"]["clinvar_id"], "22")
            self.assertEqual(third["variant"]["rsid"], "rs303")
            self.assertEqual(third["consequence"]["terms"], ["missense_variant"])
            coverage = result["evidence_envelope"]["coverage"]
            self.assertEqual(coverage["variant_alleles_with_a_clinvar_record"], 3)
            self.assertEqual(coverage["excluded_allele_counts"], {
                "no_protein_altering_consequence_and_no_pathogenic_assertion": 1,
            })

    def test_unassigned_source_vectors_and_nonpathogenic_conflicts_supply_no_positive_assertion(self):
        self._parse("sample.vcf", _vcf(
            "1 100 . A C,G . PASS . GT:DP:GQ 0/2:32:90",
            "1 200 . A C,G . PASS . GT:DP:GQ 0/2:32:90",
            "1 300 . A G . PASS . GT:DP:GQ 0/1:32:90",
        ))
        self._install_clinvar([
            _record(100, 11, "BRCA1", "synonymous_variant", label="Pathogenic/Likely_pathogenic,Benign", alt="C,G"),
            _record(200, 21, "BRCA1", "missense_variant", label="Uncertain_significance", alt="C,G",
                    extra=";AF_EXAC=0.0001,0.3;AF_TGP=NaN"),
            _record(300, 31, "BRCA1", "synonymous_variant", label=CONFLICT,
                    extra=";CLNSIGCONF=Conflicting_classifications_of_pathogenicity(2)|Benign(1)"),
        ])
        triage = call_operation(TRIAGE, {})
        only, = triage["candidates"]
        self.assertEqual(only["row_id"], "1-200-A-G")
        self.assertEqual(only["clinvar"]["classification"], "uncertain_significance")
        self.assertEqual(only["rarity"], {"state": "frequency_not_reported"})
        screen = call_operation(SCREEN, {})
        self.assertEqual(screen["findings"], [])
        self.assertEqual(_gene(screen, "BRCA1")["listed_clinvar_variant_count"], 0)
        self.assertEqual(screen["evidence_envelope"]["finding_state"], "not_assessed")

    def test_conflicting_submission_counts_use_whole_labels_and_positive_counts(self):
        labels = [
            "Likely_pathogenic_(1)|Uncertain_significance_(3)",
            "Benign_(10)|Pathogenic_(2)",
            "Likely_pathogenic(2)|Benign(1)",
            "Pathogenic,_low_penetrance_(4)|Benign_(2)",
            "Conflicting_classifications_of_pathogenicity_(1)|Benign_(3)",
            "Nonpathogenic_(4)|Likely_pathogenic_(0)",
            "Likely_pathogenic_(x)|Pathogenic_(1)_unconfirmed",
            "Not_provided_(3)|Uncertain_significance_(2)",
        ]
        self._parse("sample.vcf", _vcf(*(
            f"1 {i} . A G . PASS . GT:DP:GQ 0/1:32:82" for i in range(100, 100 + len(labels))
        )))
        self._install_clinvar([
            _record(i, i, "GENE", "synonymous_variant", label=CONFLICT, extra=";CLNSIGCONF=" + text)
            for i, text in enumerate(labels, start=100)
        ])
        rows = call_operation(TRIAGE, {})["candidates"]
        self.assertEqual({row["variant"]["pos"] for row in rows}, {100, 101, 102, 103})
        self.assertEqual({row["clinvar"]["classification"] for row in rows},
                         {"conflicting_with_pathogenic_submission"})

    def test_frequency_uses_all_reports_only_on_the_exact_carried_allele(self):
        self._parse("sample.vcf", _vcf(
            "chr1 100 . A C,G,T . PASS . GT:DP:GQ 1/2:40:90",
            "chr1 100 . A C,G,T . PASS . GT:DP:GQ 1/2:40:90",
            "chr1 200 . A G . PASS . GT:DP:GQ 0/1:30:90",
        ))
        population = Path("frequencies.vcf")
        population.write_text(
            "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            "chr1\t100\t.\tA\tC,G,T\t.\t.\tAF=0.0002,0.003,0.45\n"
            "chr1\t200\t.\tA\tG\t.\t.\tAF=0.02\n"
        )
        db = Path("evidence.sqlite").resolve()
        import_population_vcf(population, db, source="panel")
        records = [
            _record(100, 11, "ONE", "missense_variant", alt="C", extra=";AF_TGP=0.0004;RS=111"),
            _record(100, 12, "TWO", "nonsense", review=EXPERT, extra=";AF_EXAC=0.0001;RS=112"),
            _record(100, 13, "THREE", "synonymous_variant", label="Benign", extra=";AF_EXAC=0.01;RS=113"),
            _record(100, 14, "FOUR", "missense_variant", label="Uncertain_significance", extra=";AF_ESP=0.002"),
            _record(100, 15, "FIVE", "missense_variant", alt="T", extra=";AF_EXAC=0.2"),
            _record(200, 21, "SIX", "missense_variant", extra=";AF_TGP=0.001"),
        ]
        for ordered in (records, list(reversed(records))):
            self._install_clinvar(ordered)
            result = call_operation(TRIAGE, {"db": str(db)})
            rare, = result["candidates"]
            self.assertEqual(rare["row_id"], "chr1-100-A-C")
            self.assertEqual(rare["rarity"]["max_allele_frequency"], 0.0004)
            self.assertEqual(rare["genotype"]["alt_allele_count"], 1)
            common, stored = result["pathogenic_assertions_above_frequency_threshold"]
            self.assertEqual(common["row_id"], "chr1-100-A-G")
            self.assertEqual(common["clinvar"]["clinvar_id"], "12")
            self.assertEqual(common["consequence"]["terms"], ["nonsense"])
            self.assertEqual(common["variant"]["rsid"], "rs112")
            self.assertEqual(common["rarity"]["max_allele_frequency"], 0.01)
            self.assertCountEqual(
                [(f["source"], f["allele_frequency"]) for f in common["rarity"]["frequencies"]],
                [("ExAC", 0.0001), ("ExAC", 0.01), ("GO-ESP", 0.002), ("panel", 0.003)],
            )
            self.assertEqual(
                [f["clinvar_ids"] for f in common["rarity"]["frequencies"] if f["source"] == "ExAC"],
                [["12"], ["13"]],
            )
            self.assertEqual(stored["rarity"]["max_allele_frequency"], 0.02)
            coverage = result["evidence_envelope"]["coverage"]
            self.assertEqual(coverage["variant_alleles_with_a_clinvar_record"], 5)
            self.assertEqual(coverage["distinct_alleles_with_a_clinvar_record"], 3)
            self.assertEqual(coverage["excluded_allele_counts"], {"population_frequency_at_or_above_threshold": 2})
            expanded = call_operation(TRIAGE, {"db": str(db), "max_population_frequency": 0.03})
            self.assertEqual({r["gene"] for r in expanded["candidates"]}, {"ONE", "TWO", "SIX"})

    def test_screen_selects_per_gene_and_reporting_rule_before_review_strength(self):
        self._parse("sample.vcf", _vcf(
            "1 100 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "1 200 . A G . PASS . GT:DP:GQ 0/1:5:80",
            "1 300 . A G . PASS . GT:DP:GQ 1/1:30:80",
            "1 400 . A G . PASS . GT:DP:GQ 0/1:30:80",
            "6 26092913 . G A . PASS . GT:DP:GQ 1/1:30:80",
        ))
        records = [
            _record(100, 11, "TTN", "missense_variant", review="practice_guideline", extra=";RS=101"),
            _record(100, 12, "TTN", "frameshift_variant", extra=";RS=102"),
            _record(100, 13, "MUTYH", "nonsense", extra=";RS=103"),
            _record(100, 14, "MUTYH", "missense_variant", review=EXPERT, extra=";RS=104"),
            _record(100, 15, "BRCA1", "nonsense", label="Benign", extra=";RS=105"),
            _record(200, 21, "BRCA1", "nonsense", review=EXPERT),
            _record(200, 22, "MUTYH", "missense_variant", label="Likely_pathogenic"),
            _record(300, 31, "HFE", "nonsense", review=EXPERT, extra=";RS=301"),
            # A higher review on the wrong allele with this rsID must not win.
            _record(300, 33, "HFE", "nonsense", review=EXPERT, extra=";RS=1800562"),
            "6\t26092913\t32\tG\tA\t.\t.\tALLELEID=32;GENEINFO=HFE:3077;CLNSIG=Pathogenic;"
            f"CLNREVSTAT={SINGLE};CLNDN=Trait_HFE;CLNHGVS=example.HFE;MC=SO:0|missense_variant;RS=1800562",
            _record(400, 41, "TTN", "missense_variant", review=EXPERT),
            _record(400, 42, "TTN", "nonsense", label="Uncertain_significance"),
            _record(400, 43, "HFE", "missense_variant", extra=";RS=401"),
            _record(400, 44, "OTHER", "nonsense", extra=";RS=1800562"),
        ]
        for ordered in (records, list(reversed(records))):
            self._install_clinvar(ordered)
            result = call_operation(SCREEN, {})
            self.assertEqual(
                [(r["gene"], r["clinvar"]["clinvar_id"], r["variant"]["rsid"], r["consequence"]["terms"])
                 for r in result["findings"]],
                [("HFE", "32", "rs1800562", ["missense_variant"]),
                 ("MUTYH", "14", "rs104", ["missense_variant"]),
                 ("TTN", "12", "rs102", ["frameshift_variant"])],
            )
            by_id = {row["row_id"]: row for row in result["findings"]}
            for gene, expected_id in (("MUTYH", "14"), ("TTN", "12")):
                row_id, = _gene(result, gene)["observed_variant_row_ids"]
                self.assertEqual(by_id[row_id]["clinvar"]["clinvar_id"], expected_id)
            self.assertEqual(len({row["row_id"] for row in result["unresolved_matches"]}), 2)
            self.assertEqual(result["findings"][1]["screen_copy_fit"], "single_copy_below_requirement")
            self.assertEqual(
                [(r["gene"], r["clinvar"]["clinvar_id"], r["reason"]) for r in result["unresolved_matches"]],
                [("BRCA1", "21", "low_depth"), ("MUTYH", "22", "low_depth")],
            )
            for row in result["findings"] + result["unresolved_matches"]:
                self.assertEqual(row["clinvar"]["conditions"], ["Trait " + row["gene"]])
                self.assertEqual(row["variant"]["hgvs"], "example." + row["gene"])
            self.assertEqual(_gene(result, "MUTYH")["listed_clinvar_variant_count"], 2)
            self.assertEqual(_gene(result, "MUTYH")["assessed_variant_count"], 1)
            self.assertEqual(_gene(result, "TTN")["listed_clinvar_variant_count"], 1)
            coverage = result["evidence_envelope"]["coverage"]
            self.assertEqual(coverage["listed_clinvar_variant_count"], 5)
            self.assertEqual(coverage["assessed_variant_count"], 3)
            self.assertEqual(coverage["not_assessed_reasons"], {"low_depth": 2})

    def test_chromosome_aliases_and_indistinguishable_ids_do_not_create_a_second_hit(self):
        self._install_gene_libraries()
        self._parse("sample.vcf", _vcf("chr1 100 . A G . PASS . GT:DP:GQ 0/1:30:80"))
        records = [
            _record(100, 10, "MUTYH", "missense_variant", extra=";RS=111;AF_EXAC=0.003"),
            "chr" + _record(100, 10, "MUTYH", "nonsense", extra=";RS=112;AF_EXAC=0.004"),
            _record(100, 10, "MUTYH", "synonymous_variant", extra=";RS=113;AF_EXAC=0.005"),
        ]
        seen = []
        for ordered in (records, list(reversed(records))):
            self._install_clinvar(ordered)
            triage = call_operation(TRIAGE, {})
            candidate, = triage["candidates"]
            self.assertEqual(candidate["row_id"], "chr1-100-A-G")
            self.assertEqual(candidate["inheritance_fit"]["state"], "single_copy_in_recessive_gene")
            self.assertEqual(candidate["rarity"]["max_allele_frequency"], 0.005)
            self.assertEqual(triage["evidence_envelope"]["coverage"]["variant_alleles_with_a_clinvar_record"], 1)
            screen = call_operation(SCREEN, {})
            finding, = screen["findings"]
            self.assertEqual(finding["screen_copy_fit"], "single_copy_below_requirement")
            self.assertEqual(_gene(screen, "MUTYH")["listed_clinvar_variant_count"], 1)
            self.assertEqual(candidate["variant"], finding["variant"])
            self.assertEqual(candidate["consequence"], finding["consequence"])
            self.assertIn((candidate["variant"]["rsid"], candidate["consequence"]["terms"][0]),
                          {("rs111", "missense_variant"), ("rs112", "nonsense"), ("rs113", "synonymous_variant")})
            seen.append((candidate, finding))
        self.assertEqual(seen[0], seen[1])

    def test_followup_uses_the_native_allele_even_for_a_lifted_clinvar_match(self):
        self._parse("sample.vcf", _vcf("chr1 50 rs101 A G . PASS . GT:DP:GQ 0/1:35:80"))
        source = Path("mapped.vcf")
        source.write_text("##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                          + _record(100, 11, "BRCA1", "nonsense", extra=";RS=101") + "\n")
        db = Path("mapped.sqlite").resolve()
        import_clinvar_vcf(source, db, genome_build="GRCh37", source_version="local")
        build_clinvar_gene_index(db)
        liftover.get_liftover.cache_clear()
        self.addCleanup(liftover.get_liftover.cache_clear)
        for builds, start, target in [(("GRCh38", "GRCh37"), 0, 50), (("GRCh37", "GRCh38"), 50, 0)]:
            path = liftover.chain_file_path(*builds)
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt") as handle:
                handle.write(f"chain 1 chr1 2000 + {start} {start + 1000} chr1 2000 + "
                             f"{target} {target + 1000} 1\n1000\n")
        params = {"db": str(db)}
        # Earlier caches could contain a GRCh38 API frequency mislabelled as GRCh37.
        api = "gnomad.fetch_population_frequency"
        misplaced = {"chrom": "1", "pos": 100, "ref": "A", "alt": "G"}
        foreign = {**misplaced, "exome": {"ac": 1, "an": 2}, "genome": None}
        with patch("genomi.evidence._post_graphql", return_value={"data": {"variant": foreign}}):
            call_operation(api, {**params, **misplaced, "sync_shared": False})
        with connect_sqlite(db) as conn:
            conn.execute("update population_frequencies set genome_build='GRCh37'")
            conn.commit()
        result = call_operation(TRIAGE, params)
        action = next(a for a in result["evidence_envelope"]["next_actions"] if a["operation"] == api)
        self.assertEqual(action["required_params"], ["db"])
        lookup = result["candidates"][0][action["params_from"].split(".")[-1]]
        locus = {"chrom": "1", "pos": 50, "ref": "A", "alt": "G"}
        self.assertEqual(lookup, {**locus, "genome_build": "GRCh38", "dataset": "gnomad_r4"})
        data = {"data": {"variant": {**locus, "exome": {"ac": 1, "an": 250}, "genome": None}}}
        with patch("genomi.evidence._post_graphql", return_value=data):
            call_operation(action["operation"], {**params, **lookup, "sync_shared": False})
        reread = call_operation(TRIAGE, params)
        rarity = reread["candidates"][0]["rarity"]
        self.assertEqual(rarity["max_allele_frequency"], 0.004)
        self.assertEqual(rarity["frequencies"][0]["genome_build"], "GRCh38")

    def test_rounded_population_estimates_keep_counts_at_their_actual_threshold(self):
        values = [
            {"ac": 7, "an": 700, "af": 0.009999999776482582},
            {"ac": 7, "an": 700},
            {"ac": 1, "an": 500, "af": 0.0020000000949949026},
            {"ac": None, "an": None, "af": 0.00004},
            {"ac": 1, "an": None, "af": 0.00005},
            {"ac": 0, "an": 0},
        ]
        calls = dict(enumerate(values, 123))
        self._parse("calls.vcf", _vcf(*(f"1 {pos} . A G . PASS . GT:DP:GQ 0/1:31:72" for pos in calls)))
        self._install_clinvar([_record(pos, pos, "ONE", "missense_variant") for pos in calls])
        db = str(Path("evidence.sqlite").resolve())
        for pos, counts in calls.items():
            locus = {"chrom": "1", "pos": pos, "ref": "A", "alt": "G"}
            response = {"data": {"variant": {**locus, "exome": counts, "genome": None}}}
            with patch("genomi.evidence._post_graphql", return_value=response) as fetch:
                for expected_status in ("completed", "cached"):
                    result = call_operation("gnomad.fetch_population_frequency", {**locus, "db": db, "sync_shared": False})
                    self.assertEqual(result["status"], expected_status)
                fetch.assert_called_once()

        for cutoff in (0.01, 0.00200000001):
            with self.subTest(cutoff=cutoff):
                review = call_operation(TRIAGE, {"db": db, "max_population_frequency": cutoff})
                common = review["pathogenic_assertions_above_frequency_threshold"]
                self.assertEqual([row["variant"]["pos"] for row in common], [123, 124])
                self.assertEqual([row["rarity"]["max_allele_frequency"] for row in common], [0.01, 0.01])
                self.assertEqual(common[0]["rarity"]["frequencies"][0]["allele_frequency"], values[0]["af"])
                candidates = {row["variant"]["pos"]: row["rarity"] for row in review["candidates"]}
                self.assertEqual(candidates[125]["max_allele_frequency"], 0.002)
                self.assertEqual(candidates[125]["state"], "rare")
                for pos in (126, 127):
                    self.assertEqual(candidates[pos]["state"], "frequency_unresolved")
                    self.assertEqual(candidates[pos]["frequencies"][0]["allele_frequency"], calls[pos]["af"])
                self.assertEqual(candidates[128], {"state": "frequency_not_reported"})

    def test_local_import_lifts_only_the_observed_alt_and_keeps_its_native_location(self):
        self._parse("sample.vcf", _vcf(
            "chr1 50 . A C,G . PASS . GT:DP:GQ 0/2:35:80",
            "chr1 1100 . A G . PASS . GT:DP:GQ 0/1:35:80",
        ))
        records = [
            _record(100, 10, "BRCA1", "nonsense", alt="C", extra=";AF_EXAC=0.1;RS=100"),
            _record(100, 11, "OTHER", "nonsense", label="Benign", extra=";AF_TGP=0.004;RS=101"),
            _record(100, 12, "MUTYH", "missense_variant", extra=";AF_EXAC=0.001;RS=102"),
        ]
        source = Path("local.vcf")
        source.write_text("##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
                          + "\n".join(records) + "\n")
        db = Path("local.sqlite").resolve()
        import_clinvar_vcf(source, db, genome_build="GRCh37", source_version="local")
        build_clinvar_gene_index(db)
        # A synthetic chain shifts the first 1000 positions and leaves a gap.
        liftover.get_liftover.cache_clear()
        self.addCleanup(liftover.get_liftover.cache_clear)
        for builds, start, target in [(("GRCh38", "GRCh37"), 0, 50), (("GRCh37", "GRCh38"), 50, 0)]:
            path = liftover.chain_file_path(*builds)
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt") as handle:
                handle.write(f"chain 1 chr1 2000 + {start} {start + 1000} chr1 2000 + "
                             f"{target} {target + 1000} 1\n1000\n")
        triage = call_operation(TRIAGE, {"db": str(db)})
        candidate, = triage["candidates"]
        self.assertEqual(candidate["rarity"]["max_allele_frequency"], 0.004)
        coverage = triage["evidence_envelope"]["coverage"]
        self.assertEqual(coverage["alleles_not_mapped_to_clinvar_build"], 1)
        self.assertEqual(coverage["variant_alleles_compared"], 1)
        self.assertEqual(coverage["variant_alleles_with_a_clinvar_record"], 1)
        screen = call_operation(SCREEN, {"db": str(db)})
        finding, = screen["findings"]
        self.assertEqual(candidate["row_id"], "chr1-50-A-G")
        self.assertEqual(finding["row_id"], "MUTYH:chr1-50-A-G")
        for row in (candidate, finding):
            self.assertEqual(row["variant"]["genome_build"], "GRCh38")
            self.assertEqual(row["variant"]["rsid"], "rs102")
            self.assertEqual(row["clinvar"]["clinvar_id"], "12")
            self.assertEqual(row["consequence"]["terms"], ["missense_variant"])
            self.assertEqual(row["genotype"]["genotype"], "0/2")
            self.assertEqual(row["genotype"]["alt_allele_count"], 1)
