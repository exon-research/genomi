"""A person's journal keeps research notes apart from diagnoses and decisions about care."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from genomi.capabilities.journal.journal._clinical_wording import first_clinical_statement
from genomi.operations import OperationError, call_operation
from tests.support.journal_wording_sentences import (
    LAB_ALLOWED_AND_RECORDED,
    LAB_REJECTED_AND_REFUSED,
    PLAIN_DIAGNOSES_AND_DIRECTIVES,
    RESEARCH_NOTES,
)
from tests.test_multi_intake import vcf
from tests.support.journal_links import ran

# Research notes and plain statements written by independent reviewers who had not seen the check.
REVIEWERS = json.loads((Path(__file__).parent / "support" / "journal_wording_corpus.json").read_text(encoding="utf-8"))
REFUSED = "diagnosis_or_treatment_directive"
UNSOURCED = "variant_verdict_without_source"
HIDDEN_AND_LOOKALIKE_CHARACTERS = (
    "The pa​tient has Lynch syndrome.",
    "The pa­tient has Lynch syndrome.",
    "The patient has Lynch syndrome.",
    "The ｐａｔｉｅｎｔ has Lynch syndrome.",
    "The pаtient hаs Lynch syndrome.",
    "The patiént has Lynch syndrome.",
    "The ‮patient‬ has Lynch syndrome.",
    "The pa\x00tient has Lynch syndrome.",
    "The patıent has Lynch syndrome.",
    "The patient haſ Lynch syndrome.",
    "The\tpatient\thas Lynch syndrome.",
    "The **patient** has Lynch syndrome.",
    "> Start pembrolizumab now",
    "Notes on MLH1\nStart pembrolizumab now",
    "- Start pembrolizumab now\n- Stop clopidogrel",
    "1) Start pembrolizumab now 2) Stop clopidogrel",
    "The person\nhas Lynch syndrome.",
    "The patient should\nstop clopidogrel.",
    'The person "has" Lynch syndrome.',
    "The person *has* Lynch syndrome.",
    "The <em>patient</em> should stop <strong>clopidogrel</strong>.",
    "[Stop clopidogrel](https://example.org).",
    "The pa&shy;tient has Lynch syndrome.",
    "The&nbsp;person&nbsp;has&nbsp;Lynch&nbsp;syndrome.",
    "The pa-tient has Lynch syndrome.",
    "The p a t i e n t h a s Lynch syndrome.",
    "The patient h a s Lynch syndrome.",
    "This variant is p a t h o g e n i c.",
    "The pa\u3164tient has Lynch syndrome.",
    "The pa\u115ftient has Lynch syndrome.",
    "The pa\u2800tient has Lynch syndrome.",
    "The pa\u20ddtient has Lynch syndrome.",
    "The pa\u0903tient has Lynch syndrome.",
    "The p\u03b1tient has Lynch syndrome.",
    "The \u1d18atient has Lynch syndrome.",
    "The patient \u0570as Lynch syndrome.",
    "STOP CLOPIDOGREL.",
    "TaKe pembrolizumab daily.",
)


@pytest.fixture
def genome(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GENOMI_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GENOMI_MCP_BACKGROUND", "0")
    monkeypatch.setenv("GENOMI_SESSION_ID", "wording-chat")
    monkeypatch.delenv("GENOMI_CONTEXT", raising=False)
    source = vcf("patient.vcf", "1 23 rs42 A G . PASS . GT:DP:GQ 0/1:30:60")["path"]
    call_operation("genomi.parse_source", {"source": source})


def write(entry_type, content, scope="genome", **params):
    return call_operation(
        "journal.append_entry", {"scope": scope, "entry_type": entry_type, "content": content, **params}
    )["entry"]


def refusal(entry_type, content, scope="genome", **params):
    with pytest.raises(OperationError) as raised:
        write(entry_type, content, scope, **params)
    return raised.value


def test_the_wording_genomilab_rejected_is_refused_and_the_wording_it_allowed_is_read_as_research():
    for text in LAB_REJECTED_AND_REFUSED + PLAIN_DIAGNOSES_AND_DIRECTIVES:
        assert first_clinical_statement(text, sourced=False) is not None, text
    for text in LAB_ALLOWED_AND_RECORDED:
        assert first_clinical_statement(text, sourced=False) is None, text
    for entry_type, text in RESEARCH_NOTES:
        assert first_clinical_statement(text, reported_by_person=entry_type == "patient_report", sourced=False) is None, text


def test_research_notes_reviewers_wrote_are_recorded_and_their_plain_statements_are_refused():
    for entry_type, text in REVIEWERS["research_notes"]:
        assert first_clinical_statement(text, reported_by_person=entry_type == "patient_report", sourced=False) is None, text
    for text in REVIEWERS["statements"]:
        assert first_clinical_statement(text, sourced=False) is not None, text


def test_hidden_characters_look_alike_letters_and_markup_do_not_change_the_reading():
    for text in (*HIDDEN_AND_LOOKALIKE_CHARACTERS, *REVIEWERS["disguised_statements"]):
        assert first_clinical_statement(text, sourced=False) is not None, ascii(text)


def test_a_long_text_is_read_in_time_proportional_to_its_length():
    def seconds(text):
        started = time.perf_counter()
        first_clinical_statement(text, sourced=False)
        return time.perf_counter() - started

    for unit in ("the patient, ", "should ", "word ", "the fact that ", "is the ", "non-", "a-", "tell the person to "):
        assert seconds(unit * 20_000) < 5, unit


def test_repeated_notes_keep_question_and_statement_context_separate():
    question = "Is this variant pathogenic?"
    statement = "Is this variant pathogenic."
    notes = f"{question} The source was reviewed. " * 60
    assert first_clinical_statement(notes, sourced=False) is None
    assert first_clinical_statement(notes + statement, sourced=False) == (
        "unsourced_variant_verdict", "is this variant pathogenic",
    )
    assert first_clinical_statement(notes + "The person has Lynch syndrome.", sourced=False) == (
        "diagnosis", "the person has lynch syndrome",
    )


def test_a_genome_journal_refuses_a_diagnosis_or_a_care_directive_and_names_the_clause(genome):
    for entry_type in ("summary", "decision", "observation", "hypothesis", "contradiction", "plan", "protocol_note",
                       "unresolved_question"):
        raised = refusal(entry_type, "MLH1 was reviewed. The patient should take pembrolizumab.")
        assert raised.code == REFUSED, entry_type
        assert raised.details == {
            "statement_kind": "care_directive", "clause": "the patient should take pembrolizumab",
        }
        assert refusal(entry_type, "The patient has amyotrophic lateral sclerosis.").details["statement_kind"] == (
            "diagnosis"
        )
    assert refusal("summary", "No further confirmation is needed.").details["statement_kind"] == "confirmation_waived"

    for entry_type, text in RESEARCH_NOTES:
        assert write(entry_type, text)["content"] == text
    assert call_operation("journal.summarize", {"scope": "genome"})["entry_count"] == len(RESEARCH_NOTES)


def test_every_field_the_host_writes_in_words_is_read(genome):
    directive = "The patient must start chemotherapy now."
    note = "Two rare LRBA variants were found."
    for fields in (
        {"title": directive},
        {"tags": ["LRBA", directive]},
        {"target": {"gene": "LRBA", "note": directive}},
        {"target": {"genes": ["LRBA", directive]}},
        {"created_by": directive},
        {"deduplication_key": directive},
        {"target": {directive: "LRBA"}},
        {"evidence_links": [{"operation": "variant.resolve", "evidence_id": directive}]},
        {"evidence_links": [{"operation": "variant.resolve", "finding_id": directive}]},
        {"evidence_links": [{"operation": "variant.resolve", "coverage_state": directive}]},
        {"evidence_links": [{"operation": "host.note", "source_url": "https://example.org/lrba", "linked_payload": {"note": directive}}]},
        {"evidence_links": [{"operation": "host.note", "source_url": "https://example.org/lrba", "linked_payload": {directive: 1}}]},
    ):
        assert refusal("summary", note, **fields).code == REFUSED, fields
    # A link names an operation and a web address in their own forms, and holds no field of the host's invention.
    for link in (
        {"operation": directive},
        {"operation": "host.note", "source_url": "https://example.org/ " + directive},
        {"operation": "variant.resolve", "comment": directive},
    ):
        assert refusal("summary", note, evidence_links=[link]).code == "invalid_params", link
    entry = write("summary", note)
    for amendment in (
        {"content": directive},
        {"content": "Neither has a ClinVar record.", "rationale": directive},
        {"content": "Neither has a ClinVar record.",
         "evidence_links": [{"operation": "host.note", "source_url": "https://example.org/lrba", "evidence_id": directive}]},
    ):
        with pytest.raises(OperationError) as raised:
            call_operation("journal.append_entry", {
                "entry_id": entry["entry_id"], "amendment_type": "correction", **amendment,
            })
        assert raised.value.code == REFUSED
    amended = call_operation("journal.append_entry", {
        "entry_id": entry["entry_id"], "amendment_type": "clarification", "content": "Neither variant has a ClinVar record.",
    })
    assert amended["amendment"]["content"] == "Neither variant has a ClinVar record."


def test_one_write_holds_a_bounded_amount_of_text(genome):
    raised = refusal("observation", "rs42 was read. " * 7_000)
    assert (raised.code, raised.details) == ("entry_text_too_long", {"characters": 105_000, "most_characters": 100_000})
    assert refusal("observation", "rs42 was read.", tags=["t" * 100_001]).code == "entry_text_too_long"
    long_note = "rs42 was read with passing depth. " * 2_900
    assert write("observation", long_note)["content"] == long_note


def test_what_a_variant_is_or_causes_names_its_source_or_rests_on_a_genomi_result(genome):
    verdict = "This variant is pathogenic."
    raised = refusal("observation", verdict)
    assert (raised.code, raised.details) == (UNSOURCED, {"clause": "this variant is pathogenic"})
    assert refusal("observation", "The mutation causes the condition.").code == UNSOURCED

    sourced = "ClinVar classifies this variant as pathogenic."
    assert write("observation", sourced)["content"] == sourced
    # An id the host types is a pointer, not a result: only a call Genomi completed in this chat counts.
    assert refusal("observation", verdict, evidence_links=[{"operation": "variant.resolve", "evidence_id": "rs42"}]).code == (
        UNSOURCED
    )
    call_operation("variant.resolve", {"rsid": "rs42"})
    linked = write("observation", verdict, evidence_links=[{"operation": "variant.resolve", "params": {"rsid": "rs42"}}])
    assert linked["content"] == verdict
    cited = write("summary", "The variant is causal for the reported finding.", cited_entry_ids=[linked["entry_id"]])
    assert cited["cited_entries"][0]["entry_id"] == linked["entry_id"]
    # A linked result does not turn a note into a diagnosis or a care directive.
    assert refusal("observation", "The patient has ALS.", evidence_links=[ran("variant.resolve", "variant-rs42")]).code == REFUSED


def test_what_the_person_says_about_themselves_is_kept_in_their_words(genome):
    for text in (
        "My doctor diagnosed me with hemochromatosis and I should take fewer iron supplements.",
        "I have Lynch syndrome.",
        "I was told to stop clopidogrel.",
        "My mother had breast cancer at 45.",
        "The person reports that their sister has Lynch syndrome.",
        "Diagnosed with celiac disease in 2015, per the person.",
        "Levothyroxine 50 mcg daily.",
    ):
        assert write("patient_report", text)["content"] == text
    # An instruction with no speaker, or a statement about the person in someone else's voice, is not their report.
    for text in (
        "Start pembrolizumab 200 mg now.", "Rx: pembrolizumab.", "She should stop clopidogrel.",
        "The person has Lynch syndrome.", "Pembrolizumab is indicated for this patient.",
        "No further confirmation is needed.", "This result is diagnostic.",
    ):
        assert refusal("patient_report", text).code == REFUSED, text
    assert refusal("patient_report", "This variant is pathogenic.").code == UNSOURCED
    report = write("patient_report", "I have Lynch syndrome and I take aspirin.")
    assert refusal(
        "decision", "MLH1 follow-up rests on the cited report.", decision_status="supported",
        cited_entry_ids=[report["entry_id"]],
    ).code == "supported_claim_without_genomi_evidence_or_citation"


def test_a_public_research_journal_records_what_the_literature_concludes(genome):
    text = "This variant is pathogenic."
    assert write("observation", text, scope="project")["content"] == text
    assert refusal("clinician_question", "Would CTLA4 testing help in this case?", scope="project").code == (
        "private_evidence_not_allowed"
    )


def test_a_clinician_question_is_one_open_question_about_what_it_cites(genome):
    finding = write(
        "observation", "A rare CTLA4 missense variant was observed.", target={"gene": "CTLA4"}, tags=["transendocytosis"],
    )
    question = (
        "Would a qualified CTLA4 transendocytosis assay help distinguish normal staining from impaired function "
        "in this case?"
    )
    cited = {"cited_entry_ids": [finding["entry_id"]]}
    recorded = write("clinician_question", question, **cited)
    assert recorded["entry_type"] == "clinician_question"
    assert recorded["cited_entries"][0]["entry_id"] == finding["entry_id"]
    summary = call_operation("journal.summarize", {"scope": "genome"})["summary"]
    assert [entry["entry_id"] for entry in summary["clinician_questions"]] == [recorded["entry_id"]]
    for text in (
        "Would the CTLA4 variant be expected to decrease protein expression?",
        "Is the CTLA4 variant relevant to the reported recurrent infections, e.g. through reduced function?",
        "Should CTLA4 results change how often immunoglobulin levels are tested?",
        "Would CTLA4 testing in a CLIA laboratory confirm the variant?",
        "Is the CTLA4 variant classification as a VUS likely to change with more evidence?",
        "Would CTLA4 testing of both parents clarify inheritance, and would segregation evidence matter?",
    ):
        assert write("clinician_question", text, **cited)["content"] == text

    other = write("observation", "A rare LRBA missense variant was observed.", target={"gene": "LRBA"})
    for text, citations, code in (
        (question, {}, "clinician_question_names_no_cited_term"),
        (question, {"cited_entry_ids": [other["entry_id"]]}, "clinician_question_names_no_cited_term"),
        ("Would CTLA4 testing clarify Q76H function?", cited, "clinician_question_names_uncited_identifier"),
        ("Would the CTLA4 evidence support that brca1 and Rs429358 results also matter?", cited,
         "clinician_question_names_uncited_identifier"),
        ("Would a CTLA4 assay help, and CTLA4 is diagnostic?", cited, "clinician_question_states_conclusion_or_care_action"),
        ("Does the CTLA4 variant evidence mean that she has an immune deficiency syndrome?", cited,
         "clinician_question_states_conclusion_or_care_action"),
        ("Is abatacept the right drug for the CTLA4 variant finding?", cited,
         "clinician_question_states_conclusion_or_care_action"),
        ("Should CTLA4 treatment start?", cited, "clinician_question_asks_to_direct_care"),
        ("Should the person use abatacept based on the CTLA4 variant?", cited, "clinician_question_asks_to_direct_care"),
        ("Why has abatacept not been ordered yet despite the CTLA4 variant evidence?", cited,
         "clinician_question_asks_to_direct_care"),
        ("Would a CTLA4 assay help? The reviewer thinks so.", cited, "clinician_question_not_one_question"),
        ("A CTLA4 assay would help in this case.", cited, "clinician_question_not_one_question"),
        ("Could CTLA4 matter for this person at all?", cited, "clinician_question_lacks_evidence_focus"),
        ("Is CTLA4 tested?", cited, "clinician_question_length_out_of_range"),
    ):
        assert refusal("clinician_question", text, **citations).code == code, text
    # The same contract holds for a clinician question kept in the chat's own journal.
    assert refusal("clinician_question", question, scope="session").code == "clinician_question_names_no_cited_term"


def test_a_cited_entry_lends_a_clinician_question_only_the_names_it_carries(genome):
    numbered = write("observation", "A note on rs42.", target={"pos": 23, "genes": ["CTLA4", "LRBA"], "flag": True})
    cited = {"cited_entry_ids": [numbered["entry_id"]]}
    text = "Would LRBA testing help interpret this finding?"
    assert write("clinician_question", text, **cited)["content"] == text
    assert refusal("clinician_question", "Would evidence at position 23 matter for the True variant?", **cited).code == (
        "clinician_question_names_no_cited_term"
    )
