"""Continue score audits through the host with only synthetic scores and calls."""

import json
import os
import shutil
from pathlib import Path
from unittest.mock import patch

from genomi.capabilities.prs import harmonize, scorer, scoring_files
from genomi.operations import call_operation
from genomi.runtime import context
from tests.support.capabilities.prs_contract import PolygenicScoreTestBase
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin

AUDIT = "prs.check_score_overlap"
SCORE = "PGS900001"


class TermPagingTests(McpTrajectoryMixin, PolygenicScoreTestBase):
    def _load(self, *, positions=None, build="GRCh38", copies=1):
        path = self._write_scoring_file()
        if copies > 1:
            lines = path.read_text().splitlines(keepends=True)
            path.write_text("".join(lines[:4] + lines[4:] * copies))
        self.source = path
        result = call_operation("prs.import_scoring_file", {"scoring_file": str(path)})
        self._select_approved_agi(
            self._write_indexed_vcf("calls.vcf", include_positions=positions), genome_build=build
        )
        return Path(result["score_cache"]["score_dir"])

    def _audit(self, **params):
        return self.tool(AUDIT, **{"pgs_id": SCORE, **params})

    def _restart(self, cursor, **params):
        error = self._audit(cursor=cursor, error=True, **params)
        self.assertEqual(error["error"], "invalid_params")
        envelope = error["evidence_envelope"]
        self.assertEqual(envelope["answer_readiness"], "cannot_answer_yet")
        self.assertEqual(envelope["next_actions"], [{"action": "restart_score_audit", "operation": AUDIT}])
        self.assertFalse(str(self.genomi_home) in json.dumps(error))
        if cursor:
            self.assertFalse(cursor in json.dumps(error))

    def test_ranked_pages_allow_a_new_limit_and_preserve_ties_and_effective_defaults(self):
        self._load()
        selection = {"term_status": "matched", "order_by": "absolute_contribution"}
        first = self._audit(**selection, limit=1)
        page = first["score_terms"]
        self.assertEqual((page["offset"], page["next_offset"], page["continuity"]), (0, 1, "initial"))
        self.assertEqual(first["status"], "insufficient_overlap")
        second = self._audit(**selection, limit=2, cursor=page["next_cursor"])
        middle = second["score_terms"]
        last = self._audit(**selection, cursor=middle["next_cursor"])
        self.assertEqual(last["score_terms"]["continuity"], "verified_cursor")
        rows = page["rows"] + middle["rows"] + last["score_terms"]["rows"]
        self.assertEqual([row["source_row_number"] for row in rows], [5, 6, 7, 8])
        self.assertEqual(last["evidence_envelope"]["query_scope"]["offset"], 3)
        self.assertEqual(last["sample_qc"], first["sample_qc"])
        defaults = {item["parameter"]: item["value"] for item in last["defaults_applied"]}
        self.assertEqual(defaults["limit"], 10)
        self.assertIsNone(defaults.get("offset"))
        self.assertIsNone(last["score_terms"].get("next_cursor"))
        self.assertIsNone(last["score_terms"].get("next_offset"))
        repeated = self._audit(**selection, limit=2, genome_build="hg38", cursor=page["next_cursor"])
        self.assertEqual(repeated["score_terms"], middle)

    def test_random_access_is_unbound_and_can_start_a_checked_continuation(self):
        self._load(positions={100})
        selection = {"term_status": "unresolved", "order_by": "absolute_weight"}
        for offset in (0, 1, 3, 50):
            page = self._audit(**selection, offset=offset, limit=1)["score_terms"]
            self.assertEqual((page["continuity"], page["offset"]), ("unbound_offset", offset))
            if offset >= 3:
                self.assertEqual(page["coverage_state"], "in_scope_empty")
                self.assertIsNone(page.get("next_cursor"))
            else:
                tail = self._audit(**selection, cursor=page["next_cursor"])["score_terms"]
                self.assertEqual(tail["continuity"], "verified_cursor")
                self.assertEqual(tail["offset"], offset + 1)
                self.assertEqual([row["pos"] for row in tail["rows"]], [200, 300][offset:])

    def test_invalid_positions_fail_before_requesting_genome_access(self):
        self._restart("not-a-cursor")
        self._restart("1-" + "a" * 64, offset=0)

    def test_changed_selection_or_position_cannot_continue_an_audit(self):
        self._load()
        cursor = self._audit(limit=1)["score_terms"]["next_cursor"]
        for bad in ("", "malformed-token", "0" + cursor, "2" + cursor[1:], cursor + "\n",
                    cursor[:-1] + ("0" if cursor[-1] != "0" else "1")):
            self._restart(bad)
        for change in (
            {"offset": 0}, {"offset": 1}, {"term_status": "matched"}, {"order_by": "absolute_weight"},
            {"skip_ambiguous_palindromic": False}, {"min_score_variants": 11}, {"min_score_overlap": 0.11},
            {"moderate_score_overlap": 0.6}, {"high_score_overlap": 0.95},
        ):
            with self.subTest(change=change):
                self._restart(cursor, **change)
        for invalid in ({"cursor": False}, {"cursor": None}, {"cursor": cursor, "limit": 26}):
            self.assertEqual(self._audit(**invalid, error=True)["error"], "invalid_params")
        self.assertEqual(self._audit(cursor=cursor)["score_terms"]["offset"], 1)

    def test_unchanged_qc_and_visible_rows_do_not_hide_another_score_or_changed_source(self):
        directory = self._load(positions={100, 200})
        first = self._audit(term_status="matched", limit=1)
        cursor = first["score_terms"]["next_cursor"]
        same = self.tool(AUDIT, score_dir=str(directory), term_status="matched", cursor=cursor)
        self.assertEqual(same["score_terms"]["offset"], 1)
        other = shutil.copytree(directory, self.genomi_home / "other-score")
        self._restart(cursor, term_status="matched", score_dir=str(other))
        manifest_path = scoring_files.manifest_path(directory)
        original = json.loads(manifest_path.read_text())
        manifest_path.write_text(json.dumps({**original, "source": "replacement"}))
        self._restart(cursor, term_status="matched")
        manifest_path.write_text(json.dumps(dict(reversed(original.items()))))
        self.assertEqual(self._audit(term_status="matched", cursor=cursor)["score_terms"], same["score_terms"])
        self.source.write_text(self.source.read_text().replace("\t2.0\n", "\t-2.0\n"))
        changed = call_operation("prs.import_scoring_file", {"scoring_file": str(self.source), "force": True})
        self.assertEqual(changed["status"], "completed")
        fresh = self._audit(term_status="matched", limit=1)
        self.assertEqual(first["sample_qc"], fresh["sample_qc"])
        self.assertEqual(first["score_terms"]["rows"], fresh["score_terms"]["rows"])
        self._restart(cursor, term_status="matched")

    def test_source_row_evidence_beyond_the_first_page_is_checked(self):
        self._load(copies=35)
        first = self._audit(limit=25)
        lines = self.source.read_text().splitlines(keepends=True)
        self.source.write_text("".join(lines[:-1]) + "\n" * (200 - len(lines)) + lines[-1])
        changed = call_operation("prs.import_scoring_file", {"scoring_file": str(self.source), "force": True})
        self.assertEqual(changed["status"], "completed")
        self._restart(first["score_terms"]["next_cursor"])
        tail = self._audit(offset=139)["score_terms"]
        self.assertEqual(tail["rows"][0]["source_row_number"], 200)
        self.assertEqual(tail["continuity"], "unbound_offset")

    def test_another_session_or_revision_cannot_reuse_a_cursor_and_approval_is_rechecked(self):
        self._load()
        active = context.active_agi_record()
        cursor = self._audit(agi_path=active["agi_path"], limit=1)["score_terms"]["next_cursor"]
        with patch.dict(os.environ, GENOMI_SESSION_ID="another-score-review"):
            context.approve_agi_access(agi_id=active["agi_id"])
            self._restart(cursor)
        self._select_approved_agi(self._write_indexed_vcf("another.vcf", include_positions={100, 200}))
        self._restart(cursor)
        target = {"agi_id": active["agi_id"], "cursor": cursor}
        self.assertEqual(self._audit(**target)["score_terms"]["offset"], 1)
        context.revoke_agi_access(agi_id=active["agi_id"])
        self.assertEqual(self._audit(**target, error=True)["error"], "active_genome_index_approval_required")

    def test_rebuilding_the_same_calls_under_the_same_id_invalidates_the_cursor(self):
        self._load()
        previous = context.active_agi_record()
        first = self._audit(limit=1)
        self._select_approved_agi(self._write_indexed_vcf("rebuilt.vcf"))
        current = context.active_agi_record()
        self.assertEqual(previous["agi_id"], current["agi_id"])
        self.assertNotEqual(previous["agi_snapshot_id"], current["agi_snapshot_id"])
        self.assertEqual(first["sample_qc"], self._audit(limit=1)["sample_qc"])
        self._restart(first["score_terms"]["next_cursor"], agi_id=current["agi_id"])

    def test_hidden_liftover_outcomes_are_bound_even_with_identical_qc(self):
        self._load(build="GRCh37")
        dropped = {200: None, 300: ("1", 300, "-")}
        with (
            patch.object(scorer, "liftover_preflight", return_value={"status": "available"}),
            patch.object(harmonize, "get_liftover") as lifter,
        ):
            lifter.return_value.lift_position_full.side_effect = lambda c, p: dropped.get(p, (c, p, "+"))
            first = self._audit(term_status="matched", limit=1)
            cursor = first["score_terms"]["next_cursor"]
            dropped.update({200: ("1", 200, "-"), 300: None})
            fresh = self._audit(term_status="matched", limit=1)
            self.assertEqual(first["sample_qc"], fresh["sample_qc"])
            self.assertEqual(first["score_terms"]["rows"], fresh["score_terms"]["rows"])
            self._restart(cursor, term_status="matched")

    def test_background_worker_and_replay_resume_the_same_repeated_terms(self):
        self._load(copies=35)
        first = self._audit(limit=25)
        args = {"pgs_id": SCORE, "limit": 25, "cursor": first["score_terms"]["next_cursor"]}
        with patch.dict(os.environ, GENOMI_MCP_BACKGROUND="1", GENOMI_MCP_BACKGROUND_TIMEOUT_SECONDS="60"):
            compact = self.tool("genomi.invoke", tool=AUDIT, params=args, view="compact")
        trace = compact["full_trace"]
        replay = self.tool(trace["operation"], **trace["params"])["operation_result"]
        self.assertEqual(compact["score_terms"]["next_cursor"], replay["score_terms"]["next_cursor"])
        page = replay["score_terms"]
        numbers = [row["source_row_number"] for row in first["score_terms"]["rows"]]
        while True:
            self.assertEqual(page["continuity"], "verified_cursor")
            numbers.extend(row["source_row_number"] for row in page["rows"])
            if "next_cursor" not in page:
                break
            page = self._audit(limit=25, cursor=page["next_cursor"])["score_terms"]
        self.assertEqual(numbers, list(range(5, 145)))
