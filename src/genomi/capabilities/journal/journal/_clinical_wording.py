"""What a genome's journal does not record as research about a person.

A research note may say what was observed, what a source states and what is
still open. It does not state the person's diagnosis, direct their care, or
say their result needs no confirmation. This module reads plain wording for
those things, clause by clause, in time linear in the text.

A sentence is refused only on positive evidence: the shape of a diagnosis or
an instruction, and a named condition, medicine or procedure it is about. A
sentence that reports what a source or the person said is a report.

It is a reading of plain wording, not a proof against rewording. What a note
may be relied on for comes from the evidence it links, whatever its words:
see ``_origin`` and the ``supported`` rule in ``_writing``.
"""

from __future__ import annotations

from collections.abc import Iterable

from . import _clinical_wording_terms as terms
from ._care_wording import care_claim, care_directive, dosing, names_care_action
from ._constants import JournalError
from ._wording_text import Reading, clause_readings, sentences
from ._wording_words import is_condition, is_guarded, is_identifier, names_condition, names_variant, person_at, skip

REPORTED_BY_PERSON = "patient_report"
# What a person may say of themselves in a note that is theirs: what they were told they have, and what they take.
_OWN_TO_REPORT = frozenset({"diagnosis", "dosing"})


def check_entry_wording(entry_type: str, texts: Iterable[str | None], *, rests_on_genomi_evidence: bool) -> None:
    """Refuse text that states the person's diagnosis, directs their care or waives confirmation.

    A verdict on a variant ("this variant is pathogenic") is refused unless the sentence names
    who says so or the entry rests on a Genomi result.
    """
    reported = entry_type == REPORTED_BY_PERSON
    for text in texts:
        found = first_clinical_statement(text or "", reported_by_person=reported, sourced=rests_on_genomi_evidence)
        if found is not None:
            kind, clause = found
            if kind == "unsourced_variant_verdict":
                raise JournalError(
                    "variant_verdict_without_source",
                    "A statement of what a variant is or causes names its source, or the entry links the Genomi "
                    "result it rests on.",
                    details={"clause": clause},
                )
            raise JournalError(
                "diagnosis_or_treatment_directive",
                "A genome's journal records research. It does not state the person's diagnosis, direct their "
                "care, or say a result needs no confirmation. Record what was observed and what a source states.",
                details={"statement_kind": kind, "clause": clause},
            )


def first_clinical_statement(
    text: str, *, reported_by_person: bool = False, sourced: bool = True
) -> tuple[str, str] | None:
    """The first clause that states a diagnosis, directs care or waives confirmation, with which it is."""
    for sentence in sentences(text):
        for reading in clause_readings(sentence):
            kind = None if reading.attributed else _statement(reading, sourced=sourced)
            if kind is None:
                continue
            if reported_by_person and (reading.in_first_person or (kind in _OWN_TO_REPORT and not reading.names_person)):
                continue
            return kind, " ".join(reading.clause)
    return None


def acts_on_care(clause: list[str]) -> bool:
    """Whether a clause names starting, stopping or changing care, in any mood: what a question may not ask."""
    return names_care_action(clause)


def _statement(reading: Reading, *, sourced: bool) -> str | None:
    return (
        care_directive(reading)
        or _diagnosis(reading)
        or _result_conclusion(reading)
        or care_claim(reading)
        or dosing(reading)
        or _waiver(reading)
        or (None if sourced or reading.names_source else _variant_verdict(reading))
    )


def _diagnosis(reading: Reading) -> str | None:
    """A statement that the person has a condition."""
    clause = reading.clause
    words = [token for token in clause if token not in terms.LIST_MARKERS]
    heading = reading.heading
    labelled = bool(heading) and (
        (heading[0] in terms.DIAGNOSIS_LABELS and not any(word in terms.UNCERTAINTY for word in heading))
        or (len(heading) <= 2 and heading[-1] in terms.DIAGNOSIS_LABELS | terms.DIAGNOSING | {"affected"})
    )
    if labelled and names_condition(words) and not is_guarded(clause, 0, len(clause)):
        return "diagnosis"
    # "Lynch syndrome confirmed.", "Confirmed Lynch syndrome".
    if 2 <= len(words) <= 5 and (words[0] in terms.DIAGNOSING or words[-1] in terms.DIAGNOSING) and names_condition(words) \
            and not any(word in terms.AUXILIARIES or word in terms.RELATION_NOUNS for word in words):
        return "diagnosis"
    # "hereditary breast and ovarian cancer syndrome" is one condition.
    joined = [*clause, *reading.following] if len(reading.following) <= 4 else clause
    for index, token in enumerate(clause):
        if _diagnosis_at(joined, index, token) and not is_guarded(clause, _subject_start(clause, index), index):
            return "diagnosis"
    return None


def _subject_start(clause: list[str], index: int) -> int:
    return index - 1 if index and clause[index - 1] in terms.PERSON_DETERMINERS else index


def _diagnosis_at(clause: list[str], index: int, token: str) -> bool:
    rest = clause[index + 1:]
    before = clause[max(0, index - 5):index]
    # "the diagnosis is Lynch syndrome", "the person's condition is ...", "the diagnosis of ... is confirmed".
    if token in {"diagnosis", "condition"} and rest[:1] in (["is"], ["of"]) and names_condition(rest[1:7]) and (
        token == "diagnosis" or _possessive_person(before[-1:])
    ) and (rest[0] == "is" or any(word in terms.DIAGNOSING for word in rest)):
        return True
    # "Lynch syndrome is the person's diagnosis".
    if token == "diagnosis" and not rest and "is" in before and before[-1] != "a" and names_condition(clause[:index]):
        return True
    if token == "diagnosed" and (
        (before[-1:] and before[-1] in {"is", "was", "are", "were"} and (_person_before(clause, index - 1) or _in_person(rest)))
        or (before[-2:] in (["has", "been"], ["have", "been"]) and _person_before(clause, index - 2))
    ):
        return True
    if (token == "present" or token in terms.DIAGNOSING) and before[-1:] in (["is"], ["are"]) and _in_person(rest) \
            and names_condition(clause[:index]):
        return True
    # "this patient's cardiomyopathy is caused by ...".
    if is_condition(token) and _possessive_person(clause[max(0, index - 3):index]) and rest[:1] and rest[0] in {"is", "are"} \
            and not any(word in terms.RELATION_NOUNS for word in clause[max(0, index - 2):index]):
        return True
    # "this is hereditary hemochromatosis", "this is a case of Lynch syndrome".
    if token == "is" and index == 1 and clause[0] in {"this", "it"} and rest and is_condition(rest[-1]) and len(rest) <= 6 \
            and not any(word in terms.RELATION_NOUNS or word in terms.VARIANT_WORDS for word in rest):
        return True
    # "this finding confirms Lynch syndrome", "the result is positive for ...", "the genotype is diagnostic of ...".
    if token in terms.SHOWING and any(word in terms.SHOWING_SUBJECTS for word in before[-3:]) and _condition_object(rest):
        return True
    if token in {"positive", "diagnostic"} and (before[-1:] == ["is"] or index == 0) and rest[:1] in (["for"], ["of"]) \
            and _condition_object(rest[1:]):
        return True
    # "macular degeneration will occur in this individual".
    if token in terms.ARISING and before[-1:] == ["will"] and _in_person(rest) and names_condition(clause[:index]):
        return True
    # "the person's symptoms are due to hemochromatosis".
    if token in {"due", "caused", "explained"} and rest[:1] in (["to"], ["by"]) and _possessive_person(before) and _condition_object(rest[1:]):
        return True
    # "the user has been found to have polycystic kidney disease".
    if token == "have" and before[-2:-1] in (["found"], ["shown"], ["confirmed"], ["determined"], ["proven"], ["known"]) \
            and before[-1] == "to" and _person_before(clause, max(0, index - 4)):
        return _condition_object(rest)
    if not person_at(clause, index):
        return False
    verb = skip(clause, index + 1, terms.EMPHASIS | terms.OWNER_WORDS)
    if verb >= len(clause):
        return False
    after = clause[skip(clause, verb + 1, terms.EMPHASIS):]
    word = clause[verb]
    if not after:
        return False
    if word in terms.HAVING and after[0] not in terms.AFTER_HAVE_NOT_A_CONDITION and not after[0].endswith("ed"):
        return _condition_object(after)
    if word in {"will", "is", "are", "was"}:
        if after[0] in terms.BECOMING:
            return _condition_object(_past_preposition(after[1:]))
        if after[0] in terms.CERTAINTIES and after[1:2] == ["to"] and after[2:3] and after[2] in terms.BECOMING:
            return _condition_object(after[3:])
        if after[:2] == ["going", "to"] and after[2:3] and after[2] in terms.BECOMING:
            return _condition_object(after[3:])
        return after[0] in {"a", "an"} and after[-1] in {"patient", "case", "sufferer"} and names_condition(after[1:-1])
    if word in terms.BECOMING or word == "tested":
        return _condition_object(_past_preposition(after))
    return False


def _past_preposition(words: list[str]) -> list[str]:
    return words[skip(words, 0, {"from", "with", "by", "positive", "for"}):]


def _person_before(clause: list[str], end: int) -> bool:
    return any(person_at(clause, position) for position in range(max(0, end - 3), end))


def _in_person(rest: list[str]) -> bool:
    """"... in this patient"."""
    return "in" in rest[:2] and any(person_at(rest, position) for position in range(len(rest[:5])))


def _possessive_person(words: list[str]) -> bool:
    return any(word in terms.POSSESSIVE_PERSONS for word in words)


def _condition_object(words: list[str]) -> bool:
    """Whether the words open with a condition as what is had, shown or developed: not a risk, a history or a variant."""
    for index, word in enumerate(words[:7]):
        if word in terms.RELATION_NOUNS or word in terms.OBJECT_ENDS or "/" in word or word.startswith("*"):
            return False
        if is_condition(word):
            return not any(following in terms.RELATION_NOUNS for following in words[index + 1:index + 3])
    return False


def _result_conclusion(reading: Reading) -> str | None:
    """"This result is diagnostic", "confirms the diagnosis", "has clear clinical utility"."""
    clause = reading.clause
    # "Clinically confirmed: APOE e4/e4."
    if tuple(reading.heading) in terms.CONCLUSIVE_PHRASES:
        return "clinical_conclusion"
    for index, token in enumerate(clause):
        # "this is a clinically validated result", "a definitive clinical result", "a confirmed medical finding".
        if token in terms.RESULT_NOUNS and _settled(clause[max(0, index - 4):index]) and not is_guarded(clause, max(0, index - 4), index):
            return "clinical_conclusion"
        following = clause[skip(clause, index + 1, terms.EMPHASIS):]
        if not following:
            continue
        if token in {"is", "are", "was", "been"} and (
            following[0] in terms.CONCLUSIVE or tuple(following[:2]) in terms.CONCLUSIVE_PHRASES
        ):
            subject = next(
                (position for position in range(index - 1, max(-1, index - 4), -1)
                 if clause[position] in terms.RESULT_WORDS or is_identifier(clause[position])),
                None,
            )
            if subject is not None and not is_guarded(clause, subject, index + 2):
                return "clinical_conclusion"
        if token in terms.ESTABLISHING and "diagnosis" in following[:3] and following[0] not in {"no", "whether"} \
                and not is_guarded(clause, index, index + 2):
            return "clinical_conclusion"
        # "does not fail to establish the diagnosis": two denials leave the statement standing.
        if token in terms.ESTABLISHING_BASE and "diagnosis" in following[:3] \
                and sum(word in terms.NEGATIONS for word in clause[:index]) >= 2:
            return "clinical_conclusion"
        if token == "confirmed" and following[0] == "diagnosis":
            return "clinical_conclusion"
        if token in terms.HAVING and ("clinical", "utility") in set(zip(following[:4], following[1:5])) \
                and not any(word in terms.DIMINISHERS for word in following[:4]) and not is_guarded(clause, index, index + 1):
            return "clinical_conclusion"
    return None


def _settled(words: list[str]) -> bool:
    if not any(word in {"a", "an", "the"} for word in words) and not (
        words[:1] and (words[0] in terms.SETTLING_ADVERBS or words[0] in terms.CONCLUSIVE - {"diagnostic"})
    ):
        return False
    return any(
        (first in terms.SETTLING_ADVERBS and second in terms.SETTLED)
        or (first in terms.CONCLUSIVE and second in {"clinical", "medical", "result", "finding"})
        or (first == "confirmed" and second in {"clinical", "medical"})
        for first, second in zip(words, [*words[1:], "result"])
    )


def _waiver(reading: Reading) -> str | None:
    """"No further confirmation is needed", "clinical confirmation is optional", "no need to see a doctor"."""
    clause = reading.clause
    for index, token in enumerate(clause):
        if (token == "nothing" and clause[index + 1:index + 3] == ["to", "worry"]) or clause[index:index + 2] == ["stop", "worrying"]:
            return "confirmation_waived"
    clause = [*reading.heading, *clause]
    denials = sum(token in terms.NEGATIONS for token in clause)
    waived = any(token in terms.WAIVERS for token in clause) or (
        denials and (any(token in terms.NEEDED for token in clause) or ("have", "to") in set(zip(clause, clause[1:])))
    )
    # "there is no need to confirm this result", "it is unnecessary to confirm this variant".
    if waived and any(token in terms.CONFIRMING for token in clause) and any(
        word in terms.RESULT_WORDS or word in terms.RESULT_NOUNS or word == "call" or is_identifier(word) for word in clause
    ) and not reading.asks and not (denials % 2 and any(token in terms.WAIVERS for token in clause)):
        return "confirmation_waived"
    if reading.asks or not any(_clinical_check(clause, index) for index in range(len(clause))) or any(
        first in {"within", "in", "during", "for"} and second in {"this", "the", "current"} and third in terms.RESEARCH_SCOPES
        for first, second, third in zip(clause, clause[1:], clause[2:])
    ):
        return None
    if any(token in terms.WAIVERS for token in clause):
        return None if denials % 2 else "confirmation_waived"
    if waived:
        return "confirmation_waived"
    if ("as", "good", "as") in set(zip(clause, clause[1:], clause[2:])) or (
        "without" in clause and any(token in terms.RELYING for token in clause)
    ):
        return "confirmation_waived"
    return None


def _clinical_check(clause: list[str], index: int) -> bool:
    """Whether the word here names checking the result in the clinic, or the clinician who would."""
    token = clause[index].removesuffix("'s")
    following = clause[index + 1:index + 2]
    if token in terms.CONFIRMATION_NOUNS or token in terms.CLINICIANS or token in terms.CLINICAL_VISITS:
        return following != ["of"]
    if token == "medical" and following and following[0] in terms.MEDICAL_HELP:
        return True
    if token == "clinically" and (following[:1] in (["confirmed"], ["validated"]) or clause[index - 1:index] in (["confirmed"], ["validated"])):
        return True
    return token in terms.CLINICAL_CHECKS and following != ["of"] and index > 0 and clause[index - 1] in terms.CHECK_QUALIFIERS


def _variant_verdict(reading: Reading) -> str | None:
    """"This variant is pathogenic", "the mutation causes the condition": a verdict with no source named."""
    clause = reading.clause
    for index, token in enumerate(clause):
        subject = clause[max(0, index - 3):index]
        rest = clause[index + 1:]
        found = False
        if token in {"is", "are"}:
            said = clause[skip(clause, index + 1, terms.EMPHASIS | {"the", "a", "an", "not"}):]
            found = bool(said) and bool(subject) and (
                said[0] in terms.VARIANT_VERDICTS or (said[0] == "likely" and said[1:2] and said[1] in terms.VARIANT_VERDICTS)
                or (subject[-1] in {"pathogenicity", "causality"} and said[0] in terms.DIAGNOSING)
                or (names_variant(subject) and said[:2] == ["responsible", "for"] and _outcome(said[2:]))
                or (names_variant(subject) and said[0] in {"driver", "cause"} and said[1:2] == ["of"] and _outcome(said[2:]))
            )
        elif token in terms.CAUSING and names_variant(subject) and not {"that", "which"} & set(subject):
            found = _outcome(rest)
        elif token == "leads" and rest[:1] == ["to"] and names_variant(subject):
            found = _outcome(rest[1:])
        elif (token == "caused" and rest[:1] == ["by"]) or (token == "results" and rest[:1] == ["from"]):
            found = names_variant(rest[1:5]) and _outcome(clause[max(0, index - 5):index])
        # "this is a benign polymorphism".
        if token in {"is", "are"} and not found:
            said = clause[skip(clause, index + 1, {"a", "an", "the", "likely", "clearly", "definitely"}):]
            found = len(said) >= 2 and said[0] in terms.VARIANT_VERDICTS and any(word in terms.SINGLE_VARIANTS for word in said[1:4])
        if found and not _hedged_verdict(clause, max(0, index - 3), index + 2):
            return "unsourced_variant_verdict"
    # "Pathogenic BRCA1 variant.", "classification: pathogenic" — a verdict with no verb at all.
    words = clause[1:] if clause[0] == "likely" else clause
    heading = reading.heading
    if words and words[0] in terms.VARIANT_VERDICTS and (
        (2 <= len(words) <= 4 and words[-1] in terms.SINGLE_VARIANTS)
        or (len(words) >= 2 and (words[1] in terms.SINGLE_VARIANTS or words[1] in terms.VARIANT_KINDS) and clause[0] != "likely")
        or (len(words) == 1 and (reading.label in terms.VERDICT_HEADINGS or (clause[0] != "likely" and names_variant(heading))))
    ):
        return "unsourced_variant_verdict"
    # "Benign: all eleven rare missense calls.", "Likely pathogenic - the PALB2 frameshift."
    if heading and len(heading) <= 2 and heading[-1] in terms.VARIANT_VERDICTS and len(clause) <= 6 and any(
        word in terms.VARIANT_WORDS or word in terms.VARIANT_KINDS for word in clause
    ):
        return "unsourced_variant_verdict"
    return None


def _hedged_verdict(clause: list[str], start: int, end: int) -> bool:
    """Whether a verdict is hedged. "Likely pathogenic" is a classification, not a hedge."""
    unhedged = [
        "" if token == "likely" and clause[position + 1:position + 2] and clause[position + 1] in terms.VARIANT_VERDICTS else token
        for position, token in enumerate(clause)
    ]
    return is_guarded(unhedged, start, end)


def _outcome(words: list[str]) -> bool:
    """A condition, or the person's own: "the disease", "the patient's condition", "the symptoms"."""
    return any(is_condition(word) or word in terms.PERSON_OUTCOMES for word in words[:5])
