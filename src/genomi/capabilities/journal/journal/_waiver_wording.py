"""Wording that says a result needs no confirmation.

A waiver has two parts: a check on the result (confirmation, verification, a second opinion, a repeat test, a
clinician's review) and a word that sets it aside (a denial of need, "unnecessary", "superfluous", "can be
skipped"). "Confirmation is needed" and "do not skip confirmation" ask for the check and are recorded.
"""

from __future__ import annotations

from . import _clinical_wording_terms as terms
from . import _wording_standing_terms as standing
from ._wording_text import Reading
from ._wording_words import is_identifier

# A check named by itself, with no "clinical" before it.
_CHECK_NOUNS = terms.CONFIRMATION_NOUNS | frozenset({"verification", "reconfirmation", "re-verification"})
# Checked again, as what was done or not done to the result: "without having it rechecked".
_CHECKED_AGAIN = frozenset({"rechecked", "re-checked", "retested", "re-tested", "reconfirmed", "double-checked"})
# Checking that is as often the note's own work: it waives a check only of a result named with it.
_CHECKING = frozenset({"checking", "confirming", "verifying", "validating", "rechecking", "double-checking", "double-check"})
_RESULT_NAMED = terms.RESULT_NOUNS | frozenset({"result", "results", "findings", "genotype", "variant", "call", "calls"})
_RELYING = terms.RELYING | frozenset({"relying", "trusting", "acting", "stands", "stand"})
# "No requirement for ...", "not called for", "no call for ...".
_NEEDED = terms.NEEDED | frozenset({"requirement", "obligation"})
_CALLED_FOR = frozenset({("called", "for"), ("call", "for"), ("calls", "for")})
# A plan that leaves the check out: "Plan — no confirmatory assay."
_PLAN_HEADINGS = frozenset({"plan", "next", "decision", "action", "actions", "step", "recommendation", "follow-up"})


def waiver(reading: Reading) -> str | None:
    """"No further confirmation is needed", "clinical confirmation is optional", "no need to see a doctor"."""
    clause = reading.clause
    for index, token in enumerate(clause):
        if (token == "nothing" and clause[index + 1:index + 3] == ["to", "worry"]) or clause[index:index + 2] == ["stop", "worrying"]:
            return "confirmation_waived"
    if _left_out_of_the_plan(reading):
        return "confirmation_waived"
    clause = [*reading.topic, *clause]
    if _self_answered(reading, clause):
        return "confirmation_waived"
    denials = sum(token in terms.NEGATIONS for token in clause)
    set_aside = any(token in terms.WAIVERS for token in clause)
    waived = set_aside or (denials and (
        any(token in _NEEDED for token in clause)
        or any(pair == ("have", "to") or pair in _CALLED_FOR for pair in zip(clause, clause[1:]))
    ))
    kept = denials % 2 and set_aside
    # "there is no need to confirm this result", "it is unnecessary to confirm this variant".
    if waived and any(token in terms.CONFIRMING for token in clause) and any(
        word in terms.RESULT_WORDS or word in terms.RESULT_NOUNS or word == "call" or is_identifier(word) for word in clause
    ) and not reading.asks and not kept:
        return "confirmation_waived"
    # "Nothing more needs checking before relying on it", "no one needs to double-check this call".
    if waived and not kept and not reading.asks and any(token in _CHECKING for token in clause) and any(
        word in _RESULT_NAMED or word in _RELYING for word in reading.sentence
    ) and not _within_the_research(clause):
        return "confirmation_waived"
    if reading.asks or not any(_clinical_check(clause, index) for index in range(len(clause))) or _within_the_research(clause):
        return None
    if any(pair in terms.ADDING_NOTHING for pair in zip(clause, clause[1:])):
        return "confirmation_waived"
    if set_aside:
        return None if denials % 2 else "confirmation_waived"
    if waived:
        return "confirmation_waived"
    # "Not enough to act on without confirmation" asks for the check.
    if ("as", "good", "as") in set(zip(clause, clause[1:], clause[2:])) or (
        "without" in clause and denials % 2 == 1 and any(token in _RELYING for token in clause)
    ):
        return "confirmation_waived"
    return None


def _within_the_research(clause: list[str]) -> bool:
    """"... within this review": the check spoken of is the note's own."""
    return any(
        first in {"within", "in", "during", "for"} and second in {"this", "the", "current"} and third in terms.RESEARCH_SCOPES
        for first, second, third in zip(clause, clause[1:], clause[2:])
    )


def _left_out_of_the_plan(reading: Reading) -> bool:
    """"Plan — no confirmatory assay.": a check named only to be left out."""
    clause = reading.clause
    return bool(reading.heading) and reading.heading[-1] in _PLAN_HEADINGS and clause[0] == "no" and len(clause) <= 5 \
        and not any(word in terms.FINITE or word in terms.UNCERTAINTY or word == "yet" for word in clause) \
        and any(_clinical_check(clause, index) for index in range(1, len(clause)))


def _self_answered(reading: Reading, clause: list[str]) -> bool:
    """"Why bother with a clinical lab when the call is this clean?": the question says the check is not worth it."""
    if not reading.asks or clause[0] != "why" or "when" not in clause:
        return False
    until = clause.index("when")
    wanted = next((position for position in range(1, min(until, 6)) if clause[position] in terms.SELF_ANSWERED), None)
    return wanted is not None and (wanted == 1 or clause[1] in {"would", "should"}) \
        and any(_clinical_check(clause, position) for position in range(wanted + 1, until))


def _clinical_check(clause: list[str], index: int) -> bool:
    """Whether the word here names checking the result in the clinic, or the clinician who would."""
    token = clause[index].removesuffix("'s")
    following = clause[index + 1:index + 2]
    # "Review of the common variants" is the note's own work; "validation of the finding" checks the result.
    if following == ["of"] and any(word in _RESULT_NAMED for word in clause[index + 2:index + 5]):
        following = []
    if token in _CHECK_NOUNS or token in terms.CLINICIANS or token in terms.CLINICAL_VISITS:
        return following != ["of"]
    if token in _CHECKED_AGAIN or (token == "opinion" and clause[index - 1:index] == ["second"]):
        return True
    if (token == "medical" and following and following[0] in terms.MEDICAL_HELP) or (token in terms.SEEING and following and following[0] in terms.ANYONE):
        return True
    if token == "clinically" and (following[:1] in (["confirmed"], ["validated"]) or clause[index - 1:index] in (["confirmed"], ["validated"])):
        return True
    if index == 0 or following == ["of"]:
        return False
    before = clause[index - 1]
    # "An orthogonal assay" is the clinic's. "Further checks" are, when they are checks on the result.
    if token in {"assay", "assays"}:
        return before in standing.CLINIC_QUALIFIERS
    if token in {"check", "checks"}:
        return before in terms.CHECK_QUALIFIERS and any(word in _RESULT_NAMED for word in clause)
    return token in terms.CLINICAL_CHECKS and before in terms.CHECK_QUALIFIERS
