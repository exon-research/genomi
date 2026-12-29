"""An unchanged genome can have different evidence in a later chat."""

from __future__ import annotations

import os

from tests import test_evidence_updates as fx
from tests.test_investigation_workflow import call, invoke

CHANGED = {"chrom": "1", "pos": 1000, "ref": "A", "alt": "G", "genome_build": "GRCh38"}
STEADY = {"chrom": "1", "pos": 6000, "ref": "G", "alt": "C", "genome_build": "GRCh38"}


class JournalRefreshTests(fx.EvidenceUpdateTestCase):
    def setUp(self):
        super().setUp()
        os.environ["GENOMI_SESSION_ID"] = "first"
        self.install_earlier_release()
        self.agi = self.parse(fx.GENOME)

    def save(self, allele):
        result = invoke("variant.resolve", **allele)
        self.assertEqual(result["public_context"]["clinvar_by_allele"][0]["source_version"], "2026-01-05")
        observation = call(
            "journal.append_entry",
            scope="genome",
            entry_type="observation",
            content=f"The January release lists a record at {allele['pos']}.",
            decision_status="supported",
            evidence_links=[{"operation": "variant.resolve", "params": allele}],
        )["entry"]
        decision = call(
            "journal.append_entry", scope="genome", entry_type="decision",
            content=f"Keep the January annotation at {allele['pos']} for our next review.",
            cited_entry_ids=[observation["entry_id"]],
        )["entry"]
        return observation["entry_id"], decision["entry_id"]

    def reopen(self, chat):
        os.environ["GENOMI_SESSION_ID"] = chat
        self.assertEqual(call("journal.summarize")["entry_count"], 0)
        call("active_genome_index.approve_access", approved_by_user=True, agi_id=self.agi["agi_id"])

    def test_review_follows_the_changed_record_and_its_citations_across_chats(self):
        invoke(fx.RECORD)
        observation, decision = self.save(CHANGED)
        self.save(STEADY)
        self.assertEqual(call("journal.summarize", scope="genome")["entries_to_review_count"], 0)

        self.install_later_release()
        self.reopen("second")
        comparison = invoke(fx.COMPARE)
        self.assertEqual({r["pos"] for r in comparison["reclassified"]}, {1000, 2000})
        for chat in ("second", "third"):
            if chat == "third":
                self.reopen(chat)
            summary = call("journal.summarize", scope="genome")
            self.assertEqual(summary["entry_count"], 4)
            self.assertEqual(summary["entries_to_review_count"], 2)
            rows = {r["entry_id"]: r for r in summary["summary"]["entries_to_review"]}
            self.assertEqual(set(rows), {observation, decision})
            self.assertEqual(rows[observation]["review_reasons"], ["clinvar_evidence_changed"])
            self.assertEqual(rows[decision]["review_reasons"], ["cited_entry_clinvar_evidence_changed"])
            self.assertTrue(rows[observation]["genome_snapshot"]["is_current"])
            self.assertEqual(rows[observation]["decision_status"], "supported")

    def test_missing_library_leaves_dependencies_unverified_until_the_same_release_returns(self):
        invoke(fx.RECORD)
        observation, decision = self.save(CHANGED)
        library = self.genomi_home / "resources/clinvar/GRCh38/clinvar.vcf.gz"
        saved = library.rename(library.with_suffix(".offline"))
        self.reopen("missing")
        entries = call("journal.search_entries", scope="genome")["entries"]
        reasons = {e["entry_id"]: e.get("review_reasons") for e in entries}
        self.assertEqual(reasons[observation], ["clinvar_evidence_unverified"])
        self.assertEqual(reasons[decision], ["cited_entry_clinvar_evidence_unverified"])
        saved.rename(library)
        self.assertEqual(call("journal.summarize", scope="genome")["entries_to_review_count"], 0)

    def test_an_old_link_cannot_silently_supply_current_support(self):
        invoke(fx.RECORD)
        observation, decision = self.save(CHANGED)
        stable, _ = self.save(STEADY)
        self.install_later_release()
        self.reopen("update")
        invoke(fx.COMPARE)
        for citation in (observation, decision):
            refused = call(
                "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
                content="Use the same interpretation for this release.", cited_entry_ids=[citation], rejected=True,
            )
            self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")
        carried = call(
            "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
            content="Retain the stable annotation.", cited_entry_ids=[stable],
        )
        self.assertEqual(carried["entry"]["decision_status"], "supported")
        call("active_genome_index.approve_access", approved_by_user=True, agi_id=self.agi["agi_id"],
             read_targets={"rsids": ["rs900006000"]})
        restricted = call("journal.summarize", scope="genome")
        self.assertEqual(restricted["entries_to_review_count"], 0)

    def test_a_stale_receipt_from_this_chat_cannot_supply_new_support(self):
        invoke(fx.RECORD)
        invoke("variant.resolve", **CHANGED)
        self.install_later_release()
        invoke(fx.COMPARE)
        refused = call(
            "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
            content="Keep the old interpretation.", rejected=True,
            evidence_links=[{"operation": "variant.resolve", "params": CHANGED}],
        )
        self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")
        self.assertEqual(call("journal.summarize", scope="genome")["entry_count"], 0)

    def test_unrelated_writes_do_not_rerun_saved_lookups(self):
        from unittest.mock import patch
        from genomi.capabilities.variant.variant_lookup.clinvar_revision import ClinVarRecheck

        invoke(fx.RECORD)
        self.save(CHANGED)
        self.save(STEADY)
        with patch.object(ClinVarRecheck, "check", side_effect=AssertionError("Unrelated lookup")):
            call("journal.append_entry", scope="genome", entry_type="plan", content="Consider other references.")

    def test_the_receipt_belongs_to_the_reading_before_the_notebook_write(self):
        invoke(fx.RECORD)
        invoke("variant.resolve", **CHANGED)
        self.install_later_release()
        invoke(fx.COMPARE)
        historical = call(
            "journal.append_entry", scope="genome", entry_type="observation",
            content="Earlier lookup for the January record.",
            evidence_links=[{"operation": "variant.resolve", "params": CHANGED}],
        )
        self.assertEqual(historical["entry"].get("review_reasons"), ["clinvar_evidence_changed"])
        invoke("variant.resolve", **CHANGED)
        updated = call(
            "journal.append_entry", scope="genome", entry_type="observation", content="February record.",
            supersedes_entry_id=historical["entry"]["entry_id"],
            evidence_links=[{"operation": "variant.resolve", "params": CHANGED}],
        )
        self.assertEqual(updated["entry"]["version"], 2)
        self.assertEqual(call("journal.summarize", scope="genome")["entries_to_review_count"], 0)

    def test_a_restricted_lookup_must_still_be_current_when_attached_as_support(self):
        from genomi.runtime.libraries import manager

        def add_rsid(source, timestamp):
            release = source.read_text(encoding="utf-8").replace("ALLELEID=9501000;", "RS=900001000;ALLELEID=9501000;")
            self.install_clinvar_release(release, retrieved_at=timestamp)

        add_rsid(fx.EARLIER_RELEASE, fx.EARLIER_RETRIEVED_AT)
        invoke(fx.RECORD)
        self.save(STEADY)
        query = {"rsid": "rs900001000"}
        call("active_genome_index.approve_access", approved_by_user=True, agi_id=self.agi["agi_id"],
             read_targets={"rsids": [query["rsid"]]})
        first = invoke("variant.resolve", **query)
        self.assertEqual(first["sample_context"]["count"], 1)
        self.assertEqual(first["public_context"]["clinvar_by_rsid"][0]["clinvar_id"], "9001000")
        add_rsid(fx.LATER_RELEASE, fx.LATER_RETRIEVED_AT)
        manager.materialize_clinvar_index("GRCh38")
        params = dict(scope="genome", entry_type="decision", decision_status="supported",
                      content="Review the selected record.",
                      evidence_links=[{"operation": "variant.resolve", "params": query}])
        refused = call("journal.append_entry", **params, rejected=True)
        self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")
        self.assertEqual(call("journal.summarize", scope="genome")["entry_count"], 2)
        invoke("variant.resolve", **query)
        self.assertEqual(call("journal.append_entry", **params)["entry"]["decision_status"], "supported")

    def test_restricted_approval_cannot_turn_hidden_lookups_into_new_support(self):
        invoke(fx.RECORD)
        observation, decision = self.save(CHANGED)
        call("active_genome_index.approve_access", approved_by_user=True, agi_id=self.agi["agi_id"],
             read_targets={"rsids": ["rs900006000"]})
        for refs in (
            {"cited_entry_ids": [observation]},
            {"cited_entry_ids": [decision]},
            {"evidence_links": [{"operation": "variant.resolve", "params": CHANGED}]},
        ):
            with self.subTest(reference=tuple(refs)):
                rejected = call(
                    "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
                    content="Apply this previously recorded annotation.", rejected=True, **refs,
                )
                self.assertIn(rejected["error"], {
                    "supported_claim_without_genomi_evidence_or_citation",
                    "evidence_link_call_not_completed_in_this_session",
                })

        # A newly checked target inside the current approval is still linkable.
        allowed = {"rsid": "rs900006000"}
        lookup = invoke("variant.resolve", **allowed)
        self.assertEqual(lookup["sample_context"]["count"], 1)
        entry = call(
            "journal.append_entry", scope="genome", entry_type="observation", decision_status="supported",
            content="Record for the approved target.",
            evidence_links=[{"operation": "variant.resolve", "params": allowed}],
        )["entry"]
        self.assertEqual(entry["decision_status"], "supported")

    def test_legacy_private_lookup_stays_readable_but_cannot_establish_current_support(self):
        from genomi.runtime.context import session_calls

        invoke(fx.RECORD)
        result = invoke("variant.resolve", **CHANGED)
        # An older client recorded the input and output, without a reading of the returned ClinVar facts.
        session_calls.record_completed_call("variant.resolve", CHANGED, result, agi=session_calls.approved_call_scope())
        link = {"operation": "variant.resolve", "params": CHANGED}
        observation = call(
            "journal.append_entry", scope="genome", entry_type="observation",
            content="January evidence at 1000.", evidence_links=[link],
        )["entry"]
        decision = call(
            "journal.append_entry", scope="genome", entry_type="decision",
            content="Review the earlier observation.", cited_entry_ids=[observation["entry_id"]],
        )["entry"]
        fields = dict(scope="genome", entry_type="decision", decision_status="supported", content="Keep this finding.")
        denied = call("journal.append_entry", **fields, evidence_links=[link], rejected=True)
        self.assertEqual(denied["error"], "supported_claim_without_genomi_evidence_or_citation")
        self.install_later_release()
        self.reopen("new-version")
        invoke(fx.COMPARE)
        rows = {e["entry_id"]: e for e in call("journal.search_entries", scope="genome")["entries"]}
        self.assertEqual(rows[observation["entry_id"]]["content"], observation["content"])
        self.assertEqual(rows[observation["entry_id"]]["review_reasons"], ["clinvar_evidence_unverified"])
        self.assertIn("cited_entry_clinvar_evidence_unverified", rows[decision["entry_id"]]["review_reasons"])
        for previous in (observation, decision):
            refused = call("journal.append_entry", **fields, cited_entry_ids=[previous["entry_id"]], rejected=True)
            self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")
        invoke("variant.resolve", **CHANGED)
        renewed = call("journal.append_entry", **fields, evidence_links=[link])["entry"]
        self.assertEqual(renewed["decision_status"], "supported")

    def test_return_visit_traces_an_added_record_through_two_citations_without_rewriting_history(self):
        baseline = invoke(fx.RECORD)["finding_snapshot"]["finding_snapshot_id"]
        added = dict(CHANGED, pos=4000, ref="T", alt="C")
        unchanged = dict(CHANGED, pos=6000, ref="G", alt="A")
        observations = []
        for allele in (added, unchanged):
            result = invoke("variant.resolve", **allele)
            self.assertEqual(result["public_context"]["clinvar_by_allele"], [])
            saved = call(
                "journal.append_entry", scope="genome", entry_type="observation", decision_status="supported",
                content=f"No exact ClinVar record was returned at {allele['pos']} in January.",
                evidence_links=[{"operation": "variant.resolve", "params": allele}],
            )["entry"]
            observations.append(saved["entry_id"])
        decision = call(
            "journal.append_entry", scope="genome", entry_type="decision",
            content="Check again after an update.", cited_entry_ids=observations[:1],
        )["entry"]
        parent = call(
            "journal.append_entry", scope="genome", entry_type="summary",
            content="Our next review is pending.", cited_entry_ids=[decision["entry_id"]],
        )["entry"]
        self.assertEqual(call("journal.summarize", scope="genome")["entries_to_review_count"], 0)
        self.install_later_release()
        self.reopen("review")
        comparison = invoke(fx.COMPARE, finding_snapshot_id=baseline)
        summary = call("journal.summarize", scope="genome")
        rows = {e["entry_id"]: e for e in summary["summary"]["entries_to_review"]}
        self.assertEqual(set(rows), {observations[0], decision["entry_id"], parent["entry_id"]})
        first, = rows[parent["entry_id"]]["cited_entries"]
        middle, = call("journal.search_entries", scope="genome", text=first["entry_id"])["entries"]
        self.assertEqual(middle["entry_id"], decision["entry_id"])
        self.assertEqual(call("journal.search_entries", scope="session", text=first["entry_id"])["count"], 0)
        source, = middle["cited_entries"]
        self.assertEqual(source["review_reasons"], ["clinvar_evidence_changed"])
        entry, = call(
            "journal.search_entries", scope="genome", text=source["entry_id"], evidence_operation="variant.resolve",
        )["entries"]
        link, = entry["evidence_links"]
        reading = invoke(link["operation"], **link["linked_payload"]["params"])
        record, = reading["public_context"]["clinvar_by_allele"]
        self.assertEqual(record["source_version"], comparison["current_reading"]["library_version"])
        self.assertEqual([r["clinvar_id"] for r in comparison["newly_matched"]], [record["clinvar_id"]])
        for dependency in rows:
            refused = call(
                "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
                content="Keep the prior conclusion.", cited_entry_ids=[dependency], rejected=True,
            )
            self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")
        fresh = call(
            "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
            content="Keep the unchanged observation.", cited_entry_ids=observations[1:],
        )
        self.assertEqual(fresh["entry"]["decision_status"], "supported")
        call("active_genome_index.approve_access", approved_by_user=True, agi_id=self.agi["agi_id"],
             read_targets={"rsids": ["rs900006000"]})
        links = [link for e in call("journal.search_entries", scope="genome")["entries"]
                 for link in e.get("evidence_links", [])]
        self.assertEqual(len(links), 2)
        self.assertTrue(all(link.get("private_evidence_omitted") and "linked_payload" not in link for link in links))

    def test_unindexed_clinvar_is_not_an_empty_search_or_new_support(self):
        from genomi.runtime.libraries import manager

        result = invoke("variant.resolve", **CHANGED)
        self.assertEqual(result["sample_context"]["count"], 1)
        self.assertTrue(result["public_context"]["clinvar_release_gap"])
        envelope = result["evidence_envelope"]
        self.assertIn("clinvar", envelope["coverage"]["unavailable_sources"])
        self.assertIn("clinvar.match_variants", [a["operation"] for a in envelope["next_actions"]])
        self.assertFalse(any(a["action"] == "fetch_computational_effect_predictions" for a in envelope["next_actions"]))
        link = {"operation": "variant.resolve", "params": CHANGED}
        prior = call(
            "journal.append_entry", scope="genome", entry_type="observation", content="Looked up the site.",
            evidence_links=[link],
        )["entry"]
        self.assertEqual(prior["review_reasons"], ["clinvar_evidence_unverified"])
        manager.materialize_clinvar_index("GRCh38")
        refreshed = invoke("variant.resolve", **CHANGED)
        self.assertEqual(len(refreshed["public_context"]["clinvar_by_allele"]), 1)
        refused = call(
            "journal.append_entry", scope="genome", entry_type="decision", decision_status="supported",
            content="Use the old lookup.", cited_entry_ids=[prior["entry_id"]], rejected=True,
        )
        self.assertEqual(refused["error"], "supported_claim_without_genomi_evidence_or_citation")

    def test_accepted_assembly_aliases_carry_the_same_evidence_across_releases(self):
        invoke(fx.RECORD)
        aliases = ("hg38", "grch38", "GRCH38", "GRCh38", "auto")
        ids = [self.save({**CHANGED, "genome_build": build})[0] for build in aliases]
        self.install_later_release()
        self.reopen("other-spelling")
        invoke(fx.COMPARE)
        entries = call("journal.search_entries", scope="genome", evidence_operation="variant.resolve")["entries"]
        self.assertEqual({e["entry_id"] for e in entries}, set(ids))
        self.assertTrue(all(e.get("review_reasons") == ["clinvar_evidence_changed"] for e in entries))
