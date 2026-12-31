"""Condition labels, submitted identifiers and classification are separate evidence."""

from genomi.capabilities.evidence_updates.clinvar_changes import compare_classifications
from tests import test_evidence_updates as fx
from tests.support.runtime.mcp_trajectory import McpTrajectoryMixin


def release(names, identifiers=None, date="2026-01-05"):
    fragment = f"CLNDN={names}"
    if identifiers:
        fragment += f";CLNDISDB={identifiers}"
    return (
        fx.EARLIER_RELEASE.read_text()
        .replace("2026-01-05", date)
        .replace("CLNDN=Synthetic_condition_two", fragment)
    )


class ConditionHistoryTests(McpTrajectoryMixin, fx.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        self.parse(fx.GENOME)
        self.install_clinvar_release(
            release("Alpha|Beta", "DB:1,Catalog:2|DB:3"), retrieved_at=fx.EARLIER_RETRIEVED_AT,
        )
        self.tool(fx.RECORD)

    def compare(self, names, identifiers, date="2026-02-02"):
        self.install_clinvar_release(release(names, identifiers, date), retrieved_at=fx.LATER_RETRIEVED_AT)
        return self.tool(fx.COMPARE)

    def test_changed_identifier_with_stable_name_is_context_only(self):
        changed = self.compare("Alpha|Beta", "DB:1|DB:3")
        self.assertEqual(changed["comparison_state"], "changes_found")
        self.assertEqual(changed["condition_identifier_coverage"], {"with_identifiers_compared": 1, "untracked": 0})
        self.assertIn("condition_identifiers", changed["compared_fields"])
        self.assertEqual(changed["change_counts"]["reclassified"], 0)
        self.assertEqual(changed["pathogenic_classification_change_count"], 0)
        row, = changed["context_changed"]
        self.assertEqual(row["from"]["condition_identifiers"], "DB:1,Catalog:2|DB:3")
        self.assertEqual(row["to"]["condition_identifiers"], "DB:1|DB:3")

    def test_reordering_concepts_and_identifiers_retains_the_same_evidence(self):
        self.assertEqual(self.compare("Beta|Alpha", "DB:3|Catalog:2,DB:1")["comparison_state"], "no_changes_found")

    def test_renamed_concept_keeps_its_identifiers_when_the_release_reorders_conditions(self):
        changed = self.compare("Beta|Alpha_renamed", "DB:3|Catalog:2,DB:1")
        self.assertEqual(changed["change_counts"]["context_changed"], 1)
        row, = changed["context_changed"]
        self.assertEqual((row["from"]["conditions"], row["from"]["condition_identifiers"]),
                         ("Alpha|Beta", "DB:1,Catalog:2|DB:3"))
        self.assertEqual((row["to"]["conditions"], row["to"]["condition_identifiers"]),
                         ("Beta|Alpha_renamed", "DB:3|Catalog:2,DB:1"))

    def test_exchanging_the_identifiers_of_two_names_changes_the_pairing(self):
        changed = self.compare("Alpha|Beta", "DB:3|DB:1,Catalog:2")
        self.assertEqual(changed["change_counts"]["context_changed"], 1)
        self.assertEqual(changed["context_changed"][0]["conditions"], "Alpha|Beta")

    def test_loss_of_all_identifiers_is_distinct_from_untracked_coverage(self):
        changed = self.compare("Alpha|Beta", None)
        self.assertEqual(changed["change_counts"]["context_changed"], 1)
        self.assertEqual(changed["condition_identifier_coverage"]["untracked"], 0)

    def test_a_replaced_release_cannot_silently_rewrite_its_identifiers(self):
        result = self.compare("Alpha|Beta", "DB:1|DB:3", "2026-01-05")
        self.assertEqual(result["evidence_envelope"]["observations"]["reason"], "release_content_mismatch")
        self.assertEqual(result["evidence_envelope"]["finding_state"], "not_assessed")

    def test_old_snapshots_without_the_field_do_not_create_new_evidence(self):
        old = {"clinical_significance": "Benign", "conditions": "Synthetic"}
        current = dict(old, condition_identifiers="Example:17")
        diff = compare_classifications({"a": old}, {"a": current}, limit=10)
        self.assertEqual(diff["change_counts"]["unchanged"], 1)
        self.assertEqual(diff["condition_identifier_coverage"], {"with_identifiers_compared": 0, "untracked": 1})
