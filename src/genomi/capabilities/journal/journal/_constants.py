from __future__ import annotations

from typing import Any

JsonObject = dict[str, Any]

JOURNAL_DB_NAME = "journal.sqlite"
JOURNALS_DIR_NAME = "journals"

NOTEBOOK_TITLES = {
    "session": "Genomi Session Journal",
    "project": "Genomi Project Journal",
    "genome": "Genomi Genome Journal",
}
NOTEBOOK_PRIVACY_SCOPES = {
    "session": "session_private_or_public_target_notes",
    "project": "public_target_scoped",
    "genome": "genome_private_notes",
}

ENTRY_TYPES = {
    "observation",
    "hypothesis",
    "decision",
    "contradiction",
    "unresolved_question",
    "protocol_note",
    "plan",
    "summary",
    "patient_report",
    "clinician_question",
}
CLAIM_LIKE_ENTRY_TYPES = {"observation", "hypothesis", "decision", "contradiction", "summary"}
DECISION_STATUSES = {"supported", "unresolved", "unsupported"}
AMENDMENT_TYPES = {"correction", "clarification", "note"}

PRIVATE_SCOPE_MARKERS = {
    "active_genome_index",
    "active_genome_index_private_scope",
    "local_private",
    "personal",
    "personal_dna",
    "private",
    "sample",
    "sample_context",
}
PRIVATE_OPERATION_PREFIXES = (
    "active_genome_index.",
)
PRIVATE_OPERATIONS = {
    "pharmacogenomics.import_pharmcat_artifacts",
    "pharmacogenomics.preflight_pharmcat",
    "pharmacogenomics.prepare_outside_call_tsv",
    "pharmacogenomics.run_pharmcat",
    "pharmacogenomics.validate_outside_call_tsv",
}
PRIVATE_PAYLOAD_KEYS = {
    "active_genome_index",
    "active_agi_id",
    "agi_id",
    "candidate_inventory",
    "genotype",
    "matches",
    "sample",
    "sample_id",
    "sample_presence_context",
    "vcf",
}


class JournalError(ValueError):
    def __init__(self, code: str, message: str, *, details: JsonObject | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: JsonObject = dict(details or {})
