"""Traverse disposable ClinVar inventories through the public MCP dispatcher."""

import gzip
import json
import os
from pathlib import Path
from unittest.mock import patch

from genomi.evidence import extract_clinvar_candidates, init_evidence_db
from genomi.operations import OperationError, call_operation
from genomi.runtime import context
from tests.support.runtime.genomi import GenomiRuntimeTestCase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

SCAN = "clinvar.scan_candidates"
THRESHOLDS = {
    "min_depth": 55,
    "min_genotype_quality": 65,
    "rare_frequency_max": 0.002,
    "common_frequency_min": 0.08,
}
# Two of the drug-response alleles also have distinct P/LP records.
GROUPS = {
    "clinvar_p_lp": ("Pathogenic", list(range(1000, 1007))),
    "clinvar_vus": ("Uncertain_significance", list(range(2000, 2072))),
    "clinvar_drug_response": ("drug_response", [1000, 1001, *range(3000, 3031)]),
    "clinvar_benign": ("Benign", list(range(4000, 4229))),
}


def _actions(result):
    return [
        action for action in result["evidence_envelope"].get("next_actions", [])
        if action["action"] == "continue_candidate_inventory"
    ]


class ClinVarInventoryPagesTests(McpTrajectoryMixin, GenomiRuntimeTestCase):
    def setUp(self):
        super().setUp()
        self.library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        self.library.parent.mkdir(parents=True)
        self._release("2026-03-01")
        self._parse("one", "0/1")

    def _release(self, date):
        records = sorted((pos, label) for label, positions in GROUPS.values() for pos in positions)
        with gzip.open(self.library, "wt") as handle:
            handle.write(f"##fileformat=VCFv4.2\n##fileDate={date}\n##source=ClinVar\n")
            handle.write("#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n")
            for index, (pos, label) in enumerate(records, start=1):
                handle.write(
                    f"2\t{pos}\t{index}\tA\tG\t.\t.\tALLELEID={index};CLNSIG={label};"
                    f"CLNREVSTAT=criteria_provided,_single_submitter;GENEINFO=FIXTURE{pos}:1;CLNDN=Synthetic\n"
                )

    def _parse(self, name, genotype):
        positions = sorted({pos for _, group in GROUPS.values() for pos in group})
        source = self.genomi_home / f"{name}.vcf"
        source.write_text(
            "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tSAMPLE\n"
            + "".join(f"2\t{pos}\t.\tA\tG\t.\tPASS\t.\tGT:DP:GQ\t{genotype}:42:70\n" for pos in positions)
        )
        self.tool("genomi.parse_source", source=str(source), genome_build="GRCh38")

    def _traverse(self, result, expected):
        received = {key: [] for key in expected}
        total = sum(len(GROUPS[key][1]) for key in expected)
        variants = {pos for key in expected for pos in GROUPS[key][1]}
        offset = 0
        while True:
            table = result.get("clinvar", result)
            self.assertEqual(table["summary"]["selected_candidate_variants"], len(variants))
            self.assertEqual(table["selection"]["thresholds"], THRESHOLDS)
            rows = table["summary"]["group_rows"]
            width = min(total - offset, 18 if "clinvar" in result else 72)
            self.assertEqual(rows, {
                "offset": offset, "emitted": width, "total": total, "remaining": total - offset - width,
            })
            groups = table["candidates_by_evidence_group"]
            self.assertEqual(sum(g["emitted"] for g in groups), width)
            for group in groups:
                key = group["group"]
                self.assertEqual(group["selected"], len(GROUPS[key][1]))
                self.assertEqual(group["offset"], len(received[key]))
                self.assertEqual(group["emitted"], len(group["candidates"]))
                received[key].extend(row["variant"] for row in group["candidates"])
            offset += width
            if offset == total:
                self.assertEqual(_actions(result), [])
                break
            (action,) = _actions(result)
            self.assertEqual(action["operation"], SCAN)
            params = action["params"]
            self.assertEqual(params["genome_build"], "GRCh38")
            self.assertEqual(params["evidence_groups"], table["selection"]["selected_evidence_groups"])
            self.assertEqual({k: params[k] for k in THRESHOLDS}, THRESHOLDS)
            result = self.tool(action["operation"], **params)
        for key, values in received.items():
            self.assertEqual(values, [f"2-{pos}-A-G" for pos in GROUPS[key][1]])

    def test_complete_ordered_group_traversal_from_both_entry_points(self):
        overview = self.tool("health_markers.review_genome", **THRESHOLDS)
        scan = self.tool(SCAN, **THRESHOLDS)
        self.assertEqual([g["emitted"] for g in overview["clinvar"]["candidates_by_evidence_group"]], [5, 5, 4, 4])
        self.assertEqual([g["emitted"] for g in scan["candidates_by_evidence_group"]], [7, 22, 22, 21])
        with patch("genomi.evidence.store.candidates.select_matches", side_effect=AssertionError("unnecessary re-scan")):
            self._traverse(overview, GROUPS)
            self._traverse(scan, GROUPS)

    def test_focus_starts_at_zero_and_continues_beyond_the_local_detail_limit(self):
        review = self.tool("health_markers.review_genome", **THRESHOLDS)
        action = review["clinvar"]["candidates_by_evidence_group"][-1]["how_to_select"]
        first = self.tool(action["operation"], **action["params"])
        self._traverse(first, ["clinvar_benign"])
        (follow,) = _actions(first)
        repeated = self.tool(follow["operation"], **follow["params"])
        self.assertEqual(repeated, self.tool(follow["operation"], **follow["params"]))
        active = context.active_agi_record()
        local = extract_clinvar_candidates(Path(active["matches"]), limit=3)
        self.assertEqual(len(local["candidate_inventory"]), 3)
        self.assertEqual(local["summary"]["emitted_candidate_variants"], 3)
        self.assertTrue(local["summary"]["truncated"])

    def test_only_omitting_the_group_filter_selects_the_default_inventory(self):
        invalid = self.tool(SCAN, evidence_groups=[], error=True)
        self.assertEqual(invalid["error"], "invalid_params")
        with self.assertRaises(OperationError) as error:
            call_operation(SCAN, {"evidence_groups": []})
        self.assertEqual(error.exception.code, "invalid_params")
        default = self.tool(SCAN)
        self.assertTrue(default["selection"]["default_groups_applied"])
        self.assertEqual(default["summary"]["group_rows"]["total"], sum(len(rows) for _, rows in GROUPS.values()))

    def test_exact_page_and_empty_group_terminate_without_followups(self):
        self._traverse(self.tool(SCAN, evidence_groups=["clinvar_vus"], **THRESHOLDS), ["clinvar_vus"])
        empty = self.tool(SCAN, evidence_groups=["clinvar_conflicting"])
        self.assertEqual(empty["coverage_state"], "in_scope_empty")
        self.assertEqual(empty["summary"]["group_rows"], {"offset": 0, "emitted": 0, "total": 0, "remaining": 0})
        self.assertEqual(_actions(empty), [])

    def test_invalid_or_changed_page_inputs_return_structured_errors(self):
        first = self.tool(SCAN, evidence_groups=["clinvar_vus", "clinvar_benign"], **THRESHOLDS)
        (action,) = _actions(first)
        params = action["params"]
        cursor = params["cursor"]
        for changes in (
            {"cursor": ""}, {"cursor": 1}, {"cursor": "invalid"}, {"cursor": "0" + cursor},
            {"cursor": cursor.replace("72-", "144-")}, {"cursor": cursor.replace("72-", "999-")},
            {"cursor": cursor[:-1] + ("a" if cursor[-1] != "a" else "b")},
            {"evidence_groups": ["clinvar_benign"]}, {"evidence_groups": ["clinvar_benign", "clinvar_vus"]},
            {"min_depth": 56}, {"min_genotype_quality": 62},
            {"common_frequency_min": 0.05}, {"rare_frequency_max": 0.0015},
            {"force": True}, {"output": str(self.genomi_home / "other.json")},
        ):
            with self.subTest(changes=changes):
                error = self.tool(SCAN, error=True, **{**params, **changes})
                self.assertEqual(error["error"], "invalid_params")
        original = self.tool(SCAN, **params)
        self.assertEqual(original["summary"]["group_rows"]["offset"], 72)

    def test_change_to_off_page_genotype_support_or_release_invalidates_cursor(self):
        (action,) = _actions(self.tool(SCAN, evidence_groups=["clinvar_benign"]))
        self.tool("active_genome_index.classify_genotype_support", chrom="2", pos=4228, ref="A", alt="G")
        self.assertEqual(self.tool(SCAN, error=True, **action["params"])["error"], "invalid_params")
        updated = self.tool(SCAN, evidence_groups=["clinvar_benign"])
        (fresh,) = _actions(updated)
        self.assertNotEqual(fresh["params"]["cursor"], action["params"]["cursor"])
        self._release("2026-04-01")
        self.assertEqual(self.tool(SCAN, error=True, **fresh["params"])["error"], "invalid_params")
        new_release = self.tool(SCAN, evidence_groups=["clinvar_benign"])
        self.assertNotEqual(new_release["clinvar_release"], updated["clinvar_release"])

    def test_implicit_and_explicit_targets_stay_bound_and_private_after_switch(self):
        active = context.active_agi_record()
        (implicit,) = _actions(self.tool(SCAN))
        explicit = self.tool(SCAN, agi_path=active["agi_path"], output=str(self.genomi_home / "private.json"))
        (action,) = _actions(explicit)
        self.assertEqual(action["params"]["agi_id"], active["agi_id"])
        self.assertFalse(str(self.genomi_home) in json.dumps(explicit))
        self._parse("two", "1/1")
        self.assertEqual(implicit["params"]["agi_id"], active["agi_id"])
        redirected = {**implicit["params"], "agi_id": context.active_agi_record()["agi_id"]}
        self.assertEqual(self.tool(SCAN, error=True, **redirected)["error"], "invalid_params")
        continued = self.tool(SCAN, **action["params"])
        implicit_page = self.tool(SCAN, **implicit["params"])
        self.assertEqual(implicit_page["candidates_by_evidence_group"], continued["candidates_by_evidence_group"])
        genotypes = {
            row["genotype"] for group in continued["candidates_by_evidence_group"] for row in group["candidates"]
        }
        self.assertEqual(genotypes, {"0/1"})
        context.revoke_agi_access(agi_id=active["agi_id"])
        denied = self.tool(SCAN, error=True, **action["params"])
        self.assertEqual(denied["error"], "active_genome_index_approval_required")

    def test_private_database_override_is_required_without_echoing_the_path(self):
        db = self.genomi_home / "other.sqlite"
        init_evidence_db(db)
        first = self.tool(SCAN, db=str(db))
        (action,) = _actions(first)
        self.assertEqual(action["required_params"], ["db"])
        self.assertFalse(str(db) in json.dumps(first))
        denied = self.tool(SCAN, error=True, **action["params"])
        self.assertEqual(denied["error"], "invalid_params")
        page = self.tool(SCAN, **action["params"], db=str(db))
        self.assertEqual(page["summary"]["group_rows"]["offset"], 72)

    def test_another_approved_session_starts_its_own_traversal(self):
        agi_id = context.active_agi_record()["agi_id"]
        (first,) = _actions(self.tool(SCAN))
        with patch.dict(os.environ, GENOMI_SESSION_ID="other-traversal"):
            context.approve_agi_access(agi_id=agi_id)
            denied = self.tool(SCAN, error=True, **first["params"])
            self.assertEqual(denied["error"], "invalid_params")
            (other,) = _actions(self.tool(SCAN))
            page = self.tool(SCAN, **other["params"])
            self.assertEqual(page["summary"]["group_rows"]["offset"], 72)

    def test_compact_worker_page_and_full_replay_continue_the_same_inventory(self):
        (first,) = _actions(self.tool(SCAN, evidence_groups=["clinvar_benign"]))
        with patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="60"):
            page = self.tool("genomi.invoke", tool=SCAN, params=first["params"], view="compact")
        trace = page["full_trace"]
        replay = self.tool(trace["operation"], **trace["params"])["operation_result"]
        self.assertEqual(_actions(page), _actions(replay))
        (compact,) = page["candidates_by_evidence_group"]
        (full,) = replay["candidates_by_evidence_group"]
        rows = compact["candidates"]
        self.assertEqual([dict(zip(rows["columns"], row, strict=True)) for row in rows["rows"]], full["candidates"])
        (next_page,) = _actions(replay)
        self.assertEqual(self.tool(SCAN, **next_page["params"])["summary"]["group_rows"]["offset"], 144)
