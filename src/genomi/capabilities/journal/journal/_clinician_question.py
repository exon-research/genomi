"""A question recorded for a clinician: one open question about the evidence it cites."""

from __future__ import annotations

import re
from collections.abc import Iterable

from ._clinical_wording import acts_on_care, first_clinical_statement
from ._clinical_wording_terms import (
    EVIDENCE_FOCUS,
    NOT_IDENTIFIERS,
)
from ._constants import JournalError
from ._wording_text import _clauses, _sentences, _tokens, fold

MIN_QUESTION_CHARS = 20
MAX_QUESTION_CHARS = 2000
_ABBREVIATIONS = re.compile(r"\b(?:e\.g|i\.e|vs|etc|approx|cf)\.", re.IGNORECASE)
_RSID = re.compile(r"\brs[0-9]+\b", re.IGNORECASE)
_MIXED_IDENTIFIER = re.compile(r"(?<![\w.])(?=[\w.*>:-]*[A-Za-z])(?=[\w.*>:-]*[0-9])[A-Za-z*][\w.*>:-]{2,}")
_UPPER_SYMBOL = re.compile(r"\b[A-Z][A-Z0-9]{2,9}\b")
_TERM = re.compile(r"[\w*][\w.*:>+/-]{1,39}(?: [\w.*:>+/-]{1,39}){0,2}")


def cited_term_set(terms: Iterable[str]) -> set[str]:
    """The cited entries' targets and tags that name something: a gene, a variant, a marker."""
    return {term.strip().casefold() for term in terms if isinstance(term, str) and _TERM.fullmatch(term.strip())
            and len(term.strip()) >= 3 and first_clinical_statement(term) is None}


def check_clinician_question(text: str, cited_terms: Iterable[str]) -> None:
    """One question about the evidence, naming what the cited entries are about, that does not direct care."""
    question = text.strip()
    if not MIN_QUESTION_CHARS <= len(question) <= MAX_QUESTION_CHARS:
        raise JournalError(
            "clinician_question_length_out_of_range",
            f"A clinician question is {MIN_QUESTION_CHARS} to {MAX_QUESTION_CHARS} characters.",
        )
    body = _ABBREVIATIONS.sub(lambda match: match.group(0)[:-1], question)
    if not body.endswith("?") or re.search(r"[.!?](?=\s+\S)", body[:-1]) or "\n" in body:
        raise JournalError("clinician_question_not_one_question", "A clinician question is one question ending in a question mark.")
    terms = cited_term_set(cited_terms)
    folded = fold(question)
    if not any(re.search(rf"(?<![\w]){re.escape(term)}(?![\w])", folded) for term in terms):
        raise JournalError(
            "clinician_question_names_no_cited_term",
            "A clinician question names a target or tag of an entry it cites.",
            details={"cited_terms": sorted(terms)},
        )
    named = {match.group(0).casefold() for pattern in (_RSID, _MIXED_IDENTIFIER) for match in pattern.finditer(question)}
    named |= {match.group(0).casefold() for match in _UPPER_SYMBOL.finditer(question)} - NOT_IDENTIFIERS
    covered = {part for term in terms for part in (term, *term.split())}
    uncited = sorted(name for name in named if name not in covered and not name.replace(".", "").isdigit())
    if uncited:
        raise JournalError(
            "clinician_question_names_uncited_identifier",
            "A clinician question names only identifiers that are targets or tags of the entries it cites.",
            details={"uncited_identifiers": uncited, "cited_terms": sorted(terms)},
        )
    tokens = _tokens(question)
    for sentence in _sentences(tokens):
        for clause in _clauses(sentence):
            if acts_on_care(clause):
                raise JournalError(
                    "clinician_question_asks_to_direct_care",
                    "A clinician question asks about the evidence. It does not ask whether to start, stop or "
                    "change care.",
                    details={"clause": " ".join(clause)},
                )
    found = first_clinical_statement(question)
    if found is not None:
        raise JournalError(
            "clinician_question_states_conclusion_or_care_action",
            "A clinician question does not state a diagnosis, a conclusion or a care action.",
            details={"statement_kind": found[0], "clause": found[1]},
        )
    if not any(token in EVIDENCE_FOCUS for token in tokens):
        raise JournalError(
            "clinician_question_lacks_evidence_focus",
            "A clinician question asks about evidence: a finding, a result, a classification, a confirmation.",
        )
