"""What a genome's journal does not record as research about a person.

A research note may say what was observed, what a source states and what is
still open. It does not state the person's diagnosis, direct their care, or
say their result needs no confirmation. This module reads plain wording for
those things, clause by clause, in time linear in the text.

A sentence is refused in two ways. The rules here, in ``_care_wording``,
``_conclusion_wording`` and ``_waiver_wording`` refuse the shape of a
diagnosis, an instruction, a conclusion, a waived check or a claim about a
named condition, medicine or procedure. ``_wording_standing`` then refuses what no
shape caught: a sentence that names such a thing about the person and does
not show whose statement it is or how sure it is. A sentence that names none
of them is not read: a genotype, a depth, a file.

It is a reading of plain wording, not a proof against rewording. What a note
may be relied on for comes from the evidence it links, whatever its words:
see ``_origin`` and the ``supported`` rule in ``_writing``.
"""

from __future__ import annotations

from collections.abc import Iterable

from . import _clinical_wording_terms as terms
from ._care_wording import care_claim, care_directive, dosing, names_care_action
from ._conclusion_wording import result_conclusion
from ._constants import JournalError
from ._waiver_wording import waiver
from ._wording_standing import disclaims, offered_as_one_reading, unstated_standing
from ._wording_text import Reading, clause_readings, sentences
from ._wording_words import (
    is_condition,
    is_condition_adjective,
    is_guarded,
    is_identifier,
    names_condition,
    names_variant,
    person_at,
    skip,
)

REPORTED_BY_PERSON = "patient_report"
# What a person may say of themselves in a note that is theirs: what they were told they have, and what they take.
_OWN_TO_REPORT = frozenset({"diagnosis", "dosing"})
# What a note may say it does not say: "the entry does not claim that tamoxifen will fail".
_DISCLAIMABLE = frozenset({"care_claim", "dosing", "care_directive"})
# A sentence read whole as a terse statement is no longer than this.
_TERSE_TOKENS = 12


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
    checked: set[tuple[bool, tuple[str, ...]]] = set()
    for sentence in sentences(text):
        # An identical sentence has the same context only within this one reading.
        key = sentence.asked, tuple(sentence.tokens)
        if key in checked:
            continue
        checked.add(key)
        for reading in clause_readings(sentence):
            kind = None if reading.attributed else _statement(reading, sourced=sourced)
            if kind is None:
                continue
            if reported_by_person and (reading.in_first_person or (kind in _OWN_TO_REPORT and not reading.names_person)):
                continue
            if kind in _DISCLAIMABLE and disclaims(reading.sentence):
                continue
            return kind, " ".join(reading.clause)
        # What no listed shape caught: a clinical thing named with no standing shown. A patient's report has its speaker.
        unstated = None if reported_by_person else unstated_standing(sentence.tokens, sentence.asked, sourced=sourced)
        if unstated is not None:
            return unstated
    return None


def acts_on_care(clause: list[str]) -> bool:
    """Whether a clause names starting, stopping or changing care, in any mood: what a question may not ask."""
    return names_care_action(clause)


def _statement(reading: Reading, *, sourced: bool) -> str | None:
    return (
        care_directive(reading)
        or _diagnosis(reading)
        or result_conclusion(reading)
        or care_claim(reading)
        or dosing(reading)
        or waiver(reading)
        or (None if sourced or reading.names_source else _variant_verdict(reading))
    )


def _diagnosis(reading: Reading) -> str | None:
    """A statement that the person has a condition."""
    clause = reading.clause
    if _labelled(reading) or _terse_diagnosis(reading):
        return "diagnosis"
    # "... is at high risk and will have a stroke": the person named earlier is still who it is about.
    if clause[0] == "will" and reading.names_person and _becoming("will", clause[1:]) and not is_guarded(clause, 0, 1):
        return "diagnosis"
    # "hereditary breast and ovarian cancer syndrome" is one condition.
    joined = [*clause, *reading.following] if len(reading.following) <= 4 else clause
    in_person = _opens_in_person(reading.sentence)
    for index, token in enumerate(clause):
        if _diagnosis_at(joined, index, token, in_person) and not is_guarded(clause, _subject_start(clause, index), index):
            return "diagnosis"
    return None


def _labelled(reading: Reading) -> bool:
    """"Dx: Lynch syndrome", "the user's diagnosis: ...", "confirmed - ..."."""
    heading, clause = reading.heading, reading.clause
    if not heading or not names_condition(clause) or is_guarded(clause, 0, len(clause)):
        return False
    if heading[0] in terms.DIAGNOSIS_LABELS and not any(word in terms.UNCERTAINTY for word in heading):
        return True
    owned = all(word in terms.POSSESSIVE_PERSONS or word in terms.PERSON_DETERMINERS for word in heading[:-1])
    if (len(heading) <= 2 or owned) and heading[-1] in terms.DIAGNOSIS_LABELS | terms.DIAGNOSING | {"affected"}:
        return True
    # "Assessment: ankylosing spondylitis": a heading of the note's own, and nothing after it but a condition.
    return len(heading) <= 2 and heading[-1] in terms.VERDICT_HEADINGS and len(clause) <= 4 and is_condition(clause[-1]) \
        and not any(word in terms.RELATION_NOUNS for word in clause)


def _terse_diagnosis(reading: Reading) -> bool:
    """"Lynch syndrome confirmed.", "Confirmed Lynch syndrome", "Cystic fibrosis: diagnosed.": a condition and a verdict."""
    for tokens in (reading.clause, reading.sentence[:_TERSE_TOKENS]):
        words = [token for token in tokens if token.isalnum() or len(token) > 1]
        if 2 <= len(words) <= 5 and (words[0] in terms.DIAGNOSING or words[-1] in terms.DIAGNOSING) and names_condition(words) \
                and not any(word in terms.AUXILIARIES or word in terms.RELATION_NOUNS for word in words):
            return True
    clause = reading.clause
    if not any(word in terms.RELATION_NOUNS for word in clause) and not is_guarded(clause, 0, len(clause)):
        # "Familial hypercholesterolemia it is."
        if clause[-2:] == ["it", "is"] and len(clause) <= 6 and _condition_object(clause[:-2]):
            return True
        # "A sufferer of MODY3, this user.", "confirmed case of Marfan syndrome in this sample".
        if "of" in clause[1:4] and clause[clause.index("of") - 1] in terms.CASES and _condition_object(clause[clause.index("of") + 1:]) and (
            clause[0] in terms.DIAGNOSING or (clause[0] in {"a", "an"} and reading.names_person)
        ):
            return True
    # "Affected by hypertrophic cardiomyopathy.": the note's opening words, with no one else named.
    opening = reading.sentence[:_TERSE_TOKENS]
    return opening[:1] in (["affected"], ["diagnosed"], ["afflicted"]) and opening[1:2] in (["by"], ["with"]) \
        and _condition_object(opening[2:]) and not any(word in terms.RELATION_NOUNS for word in opening) \
        and not is_guarded(opening, 0, 2)


def _opens_in_person(sentence: list[str]) -> bool:
    """"In this patient, ..."."""
    return sentence[:1] == ["in"] and "," in sentence[2:4] and _names_person_word(sentence[1:3])


def _names_person_word(words: list[str]) -> bool:
    return any(word in terms.PERSON_NOUNS or word in terms.PERSON_OBJECTS or word in terms.PERSON_PRONOUNS for word in words)


def _subject_start(clause: list[str], index: int) -> int:
    return index - 1 if index and clause[index - 1] in terms.PERSON_DETERMINERS else index


def _diagnosis_at(clause: list[str], index: int, token: str, in_person: bool) -> bool:
    if token in {"diagnosis", "condition", "diagnosed"} and _explicit_diagnosis(clause, index, token):
        return True
    return _condition_stated(clause, index, token, in_person) or _result_shows(clause, index, token) \
        or _said_of_person(clause, index)


def _explicit_diagnosis(clause: list[str], index: int, token: str) -> bool:
    rest = clause[index + 1:]
    before = clause[max(0, index - 5):index]
    # "the diagnosis is Lynch syndrome", "the person's condition is ...", "the diagnosis of ... is confirmed".
    said = clause[skip(clause, index + 1, terms.EMPHASIS | {"here"}):]
    if token in {"diagnosis", "condition"} and said[:1] in (["is"], ["of"]) and names_condition(said[1:7]) and (
        token == "diagnosis" or _possessive_person(before[-1:])
    ) and (said[0] == "is" or any(word in terms.DIAGNOSING for word in said)):
        return True
    # "Lynch syndrome is the person's diagnosis".
    if token == "diagnosis" and not rest and "is" in before and before[-1] != "a" and names_condition(clause[:index]):
        return True
    return token == "diagnosed" and (
        (before[-1:] and before[-1] in {"is", "was", "are", "were"} and (_person_before(clause, index - 1) or _in_person(rest)))
        or (before[-2:] in (["has", "been"], ["have", "been"]) and _person_before(clause, index - 2))
    )


def _condition_stated(clause: list[str], index: int, token: str, in_person: bool) -> bool:
    """A condition as the subject, said to be the person's: "... is present in this patient", "her ... is caused by"."""
    rest = clause[index + 1:]
    before = clause[max(0, index - 5):index]
    if (token == "present" or token in terms.DIAGNOSING) and before[-1:] in (["is"], ["are"]) and (
        (_in_person(rest) and names_condition(clause[:index])) or (in_person and _condition_object(clause[:index]))
    ):
        return True
    # "this patient's cardiomyopathy is caused by ...".
    if is_condition(token) and _possessive_person(clause[max(0, index - 3):index]) and rest[:1] and rest[0] in {"is", "are"} \
            and not any(word in terms.RELATION_NOUNS for word in clause[max(0, index - 2):index]):
        return True
    # "macular degeneration will occur in this individual".
    if token in terms.ARISING and before[-1:] == ["will"] and (_in_person(rest) or in_person) and names_condition(clause[:index]):
        return True
    # "dementia awaits this person", "diabetes is inevitable for her", "... lies ahead for this user".
    if token in terms.FORETOLD and _names_person_word(rest[:3]) and _condition_object(clause[:index]):
        return True
    # "this genome belongs to someone with Lynch syndrome".
    if token in terms.SOMEONE and rest[:1] == ["with"] and before[-2:] in (["belongs", "to"], ["comes", "from"], ["is", "from"]) \
            and any(word in terms.OWN_DATA for word in clause[:index]) and _condition_object(rest[1:]):
        return True
    # "the person's symptoms are due to hemochromatosis".
    return token in {"due", "caused", "explained"} and rest[:1] in (["to"], ["by"]) and _possessive_person(before) \
        and _condition_object(rest[1:])


def _result_shows(clause: list[str], index: int, token: str) -> bool:
    """What is at hand, said to be or to show a condition: "this is ...", "the finding confirms ...", "positive for ..."."""
    rest = clause[index + 1:]
    before = clause[max(0, index - 5):index]
    # "this is hereditary hemochromatosis", "this is a case of Lynch syndrome".
    if token == "is" and index and clause[index - 1] in {"this", "it"} and index - 1 == skip(clause, 0, terms.EMPHASIS) \
            and rest and is_condition(rest[-1]) and len(rest) <= 6 \
            and not any(word in terms.RELATION_NOUNS or word in terms.VARIANT_WORDS for word in rest):
        return True
    # "this finding confirms Lynch syndrome", "the result is positive for ...", "the genotype is diagnostic of ...".
    if token in terms.SHOWING and any(word in terms.SHOWING_SUBJECTS for word in before[-3:]) and _condition_object(rest):
        return True
    if token in {"positive", "diagnostic"} and (before[-1:] == ["is"] or index == 0) and rest[:1] in (["for"], ["of"]) \
            and _condition_object(rest[1:]):
        return True
    # "the user has been found to have polycystic kidney disease".
    return token == "have" and before[-2:-1] in (["found"], ["shown"], ["confirmed"], ["determined"], ["proven"], ["known"]) \
        and before[-1] == "to" and _person_before(clause, max(0, index - 4)) and _condition_object(rest)


def _said_of_person(clause: list[str], index: int) -> bool:
    """What is said of the person named here: "has ...", "will develop ...", "is diabetic"."""
    if not person_at(clause, index):
        return False
    verb = _past_own_data(clause, skip(clause, index + 1, terms.EMPHASIS | terms.OWNER_WORDS))
    if verb >= len(clause):
        return False
    word, after = clause[verb], clause[skip(clause, verb + 1, terms.EMPHASIS):]
    if word in terms.HAVING:
        return _had(clause, _subject_start(clause, index), after)
    if not after:
        return False
    if word in {"will", "is", "are", "was"}:
        return _becoming(word, after)
    return (word in terms.BECOMING or word == "tested") and _condition_object(_past_preposition(after))


def _past_own_data(clause: list[str], verb: int) -> int:
    """Past what names the person by their data: "the person whose file this is has ...", "... with this genome has"."""
    if verb < len(clause) and clause[verb] in terms.OWN_DATA_OPENERS:
        for position in range(verb + 2, min(len(clause), verb + 6)):
            if clause[position] in terms.HAVING or clause[position] == "will":
                return position if any(word in terms.OWN_DATA for word in clause[verb + 1:position]) else verb
    return verb


def _had(clause: list[str], subject: int, after: list[str]) -> bool:
    """"has Lynch syndrome", "has developed ...", "what the person has is ...", "... is what the person has"."""
    if not after or after[0] == "is":
        opener, head = clause[max(0, subject - 1):subject], clause[:max(0, subject - 1)]
        if opener == ["what"]:
            return _condition_object(after[1:] if after else head[:-1] if head[-1:] == ["is"] else [])
        return opener == ["that"] and not after and head[:2] == ["it", "is"] and _condition_object(head[2:])
    if after[0] in terms.BECOMING:
        return _condition_object(_past_preposition(after[1:]))
    return after[0] not in terms.AFTER_HAVE_NOT_A_CONDITION and not after[0].endswith("ed") and _condition_object(after)


def _becoming(word: str, after: list[str]) -> bool:
    """After the person's "will", "is", "are" or "was": "develop ...", "going to get ...", "certain to ...", "diabetic"."""
    future = word == "will" or after[:2] == ["going", "to"]
    ahead = after[skip(after, 0, terms.FUTURE_FILLERS):] if future else after
    if ahead and (ahead[0] in terms.BECOMING or (future and ahead[0] in {"have", "with"})):
        return _condition_object(_past_preposition(ahead[1:]))
    if not after:
        return False
    if after[0] in terms.CERTAINTIES and after[1:2] == ["to"] and after[2:3] and after[2] in terms.BECOMING:
        return _condition_object(after[3:])
    named = after[skip(after, 0, {"a", "an"}):]
    if word != "will" and named and is_condition_adjective(named[0]) and (len(named) == 1 or named[1] in terms.OBJECT_ENDS):
        return True
    return after[0] in {"a", "an"} and after[-1] in {"patient", "case", "sufferer"} and names_condition(after[1:-1])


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


def _variant_verdict(reading: Reading) -> str | None:
    """"This variant is pathogenic", "the mutation causes the condition": a verdict with no source named."""
    clause = reading.clause
    # "One reading is that the variant is a benign polymorphism": an account offered, not a verdict given.
    if offered_as_one_reading(reading.sentence):
        return None
    for index, token in enumerate(clause):
        subject = clause[max(0, index - 3):index]
        rest = clause[index + 1:]
        found = False
        if token in {"is", "are"}:
            said = clause[skip(clause, index + 1, terms.EMPHASIS | {"the", "a", "an", "not"}):]
            found = bool(said) and bool(subject) and (
                said[0] in terms.VARIANT_VERDICTS or (said[0] == "likely" and said[1:2] and said[1] in terms.VARIANT_VERDICTS)
                or (said[0] in terms.DIAGNOSING and any(word in {"pathogenicity", "causality"} for word in clause[:index]))
                or (names_variant(subject) and said[:2] == ["responsible", "for"] and _outcome(said[2:]))
                or (names_variant(subject) and said[0] in {"driver", "cause"} and said[1:2] == ["of"] and _outcome(said[2:]))
            )
        elif token in terms.CAUSING and names_variant(subject) and not {"that", "which"} & set(subject) and subject[-1] != "the":
            found = _outcome(rest)
        elif token == "leads" and rest[:1] == ["to"] and names_variant(subject):
            found = _outcome(rest[1:])
        elif (token == "caused" and rest[:1] == ["by"]) or (token == "results" and rest[:1] == ["from"]):
            # "... is caused by variants in HFE" says what the gene's variants do in general.
            found = names_variant(rest[1:5]) and _outcome(clause[max(0, index - 5):index]) and not (
                rest[1:2] in (["variants"], ["mutations"]) and rest[2:3] == ["in"] and not reading.names_person
            )
        # "this is a benign polymorphism", "rs1801133 is a harmful mutation", "this allele is a damaging one".
        if token in {"is", "are"} and not found:
            said = clause[skip(clause, index + 1, terms.BEFORE_A_VERDICT):]
            found = len(said) >= 2 and (said[0] in terms.VARIANT_VERDICTS or said[0] in terms.VERDICT_ADJECTIVES) and (
                any(word in terms.SINGLE_VARIANTS for word in said[1:4]) or (said[1] == "one" and names_variant(subject))
            )
        # "A deficiency caused by a variant outside the tested sites is still possible": the doubt comes last.
        reach = len(clause) if token in {"caused", "results"} else index + 2
        if found and not _hedged_verdict(clause, max(0, index - 3), reach):
            return "unsourced_variant_verdict"
    if _found_with_a_verdict(reading) or _verdict_with_no_verb(reading) or _verdict_first(reading.sentence[:_TERSE_TOKENS]):
        return "unsourced_variant_verdict"
    heading = reading.heading
    # "Benign: all eleven rare missense calls.", "Likely pathogenic - the PALB2 frameshift."
    if heading and len(heading) <= 2 and heading[-1] in terms.VARIANT_VERDICTS and len(clause) <= 6 and any(
        word in terms.VARIANT_WORDS or word in terms.VARIANT_KINDS or is_identifier(word) for word in clause
    ):
        return "unsourced_variant_verdict"
    return None


def _verdict_with_no_verb(reading: Reading) -> bool:
    """"Pathogenic BRCA1 variant.", "a harmless polymorphism", "classification: pathogenic"."""
    clause = reading.clause
    lead = clause[0] if clause[0] in {"likely", "a", "an"} else ""
    words = clause[1:] if lead else clause
    if not words or words[0] not in terms.VARIANT_VERDICTS:
        return False
    if 2 <= len(words) <= 4 and words[-1] in terms.SINGLE_VARIANTS:
        return lead not in {"a", "an"} or not any(word in terms.UNCERTAINTY for word in reading.sentence)
    if lead:
        return len(words) == 1 and reading.label in terms.VERDICT_HEADINGS
    return (len(words) >= 2 and (words[1] in terms.SINGLE_VARIANTS or words[1] in terms.VARIANT_KINDS)) \
        or (len(words) == 1 and (reading.label in terms.VERDICT_HEADINGS or names_variant(reading.heading)))


def _verdict_first(sentence: list[str]) -> bool:
    """"Pathogenic, this one in PKP2.", "clearly disease-causing is the deletion in DMD": the verdict, then what it is on."""
    said = sentence[skip(sentence, 0, terms.EMPHASIS):]
    return said[:1] != [] and said[0] in terms.VARIANT_VERDICTS and said[1:2] in ([","], ["is"]) \
        and said[2:3] in (["this"], ["the"], ["that"]) and not any(word in terms.UNCERTAINTY for word in sentence) and any(
            word == "one" or word in terms.FOUND_VARIANTS or is_identifier(word) for word in said[3:8]
        )


def _found_with_a_verdict(reading: Reading) -> bool:
    """"The user carries a pathogenic variant in LDLR", "a disease-causing mutation was found": what was found, with its verdict."""
    clause = reading.clause
    if reading.asks or not any(word in terms.PRESENCE for word in clause):
        return False
    for index, token in enumerate(clause):
        article = clause[max(0, index - 2):index][-2:] if clause[index - 1:index] == ["likely"] else clause[max(0, index - 1):index]
        if token in terms.VARIANT_VERDICTS and article[:1] and article[0] in terms.COUNTING_ARTICLES:
            named = next((at for at in range(index + 1, min(len(clause), index + 4)) if clause[at] in terms.FOUND_VARIANTS), None)
            if named is not None and not _hedged_verdict(clause, 0, len(clause)):
                return True
    return False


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
