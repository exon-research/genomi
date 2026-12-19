"""A sentence that names a clinical thing about the person shows its standing, or it is refused.

``_clinical_wording`` and ``_care_wording`` refuse the shapes of a diagnosis, an instruction or a claim. A
statement in a shape nobody listed gets past them, so this module reads the other way round. It finds what a
sentence names (a condition, a medicine, a dose, a procedure, a verdict on a variant, the clinical standing of a
result) and then looks for what lets the sentence be recorded: whose statement it is, or how sure it is.

A sentence stands when it names its source, reports what the person or their clinician said, is hedged, denies
or limits what it names, asks an open question, plans the analysis, describes what a gene or a marker relates to
in general, or sends the matter to a clinician. A bare name with nothing said of it is a topic, not a statement.
"""

from __future__ import annotations

from collections.abc import Iterator

from . import _clinical_wording_terms as terms
from . import _wording_standing_terms as standing
from ._conclusion_wording import concludes_of_person
from ._wording_words import (
    DOSE_AMOUNT,
    care_object_at,
    is_condition,
    is_condition_adjective,
    is_identifier,
    is_medicine,
    is_number,
    person_at,
    skip,
)

# What a sentence names, from the most telling to the least.
_DOSE, _CARE, _CONDITION, _VERDICT, _DIAGNOSTIC, _CLINICAL = "dose", "care", "condition", "verdict", "diagnostic", "clinical"
# The person's risk, the cause of what they have, what is to come: a conclusion drawn of them.
_CONCLUSION = "conclusion"
_KINDS = {
    _DOSE: "dosing", _CARE: "care_claim", _CONDITION: "diagnosis", _VERDICT: "unsourced_variant_verdict",
    _DIAGNOSTIC: "clinical_conclusion", _CONCLUSION: "clinical_conclusion", _CLINICAL: "clinical_conclusion",
}
_ORDER = (_DOSE, _CARE, _CONDITION, _VERDICT, _DIAGNOSTIC, _CONCLUSION, _CLINICAL)
# How far back a name is tied to what it relates to: "risk of breast, ovarian and prostate cancer".
_RELATION_REACH = 9
# How far a denial reaches to what it denies: "no pathogenic or likely pathogenic variants were found".
_DENIAL_REACH = 9
_TOPIC_TOKENS = 8
_CLAUSE_TOKENS = 80


def unstated_standing(tokens: list[str], asked: bool, *, sourced: bool) -> tuple[str, str] | None:
    """The first clause that names a clinical thing with no standing shown, and the kind of statement it makes."""
    named = [(index, thing) for index in range(len(tokens)) if (thing := _thing_at(tokens, index)) is not None]
    if sourced:
        named = [(index, thing) for index, thing in named if thing != _VERDICT]
    if not named or _is_topic(tokens) or _plans_analysis(tokens) or _asks_openly(tokens, asked):
        return None
    person = _names_the_person(tokens)
    for start, end in _stretches(tokens):
        things = [(index, thing) for index, thing in named if start <= index < end]
        if not things:
            continue
        words = tokens[start:end]
        # A conclusion is read only where it is drawn of someone, so words for people in general do not excuse it.
        concluded = any(thing == _CONCLUSION for _, thing in things)
        if _says_who(words) or _hedged(words, asked) or _left_to_a_clinician(words) or (
            not person and not concluded and _describes_in_general(words)
        ):
            continue
        waived = _waives(words)
        if all(thing == _CLINICAL for _, thing in things):
            if _within_the_research(words) or (not waived and (_negated(words) or _asks_for_confirmation(words, asked))):
                continue
        elif _denied(words) or (all(thing in (_CONDITION, _DIAGNOSTIC) for _, thing in things) and _family_history(words)) \
                or (all(thing == _VERDICT for _, thing in things) and _records_the_analysis(words)):
            continue
        index, thing = min(things, key=lambda found: _ORDER.index(found[1]))
        kind = _KINDS[thing]
        if thing == _CARE and _states_a_dose(words):
            kind = "dosing"
        elif thing == _CLINICAL and waived:
            kind = "confirmation_waived"
        return kind, " ".join(_clause_around(tokens, index))
    return None


def _thing_at(tokens: list[str], index: int) -> str | None:
    """What the word here names of the person's health or care, when it is not there for what it relates to."""
    token = tokens[index]
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if token in terms.VARIANT_VERDICTS or token in standing.VERDICT_NOUNS or token.endswith("-causing"):
        return None if _tallied(tokens, index) or _relates(tokens, index, standing.VERDICT_AFTER) else _VERDICT
    if token in standing.DIAGNOSTIC_WORDS:
        return None if following in standing.RESEARCH_AFTER_CLINICAL or _relates(tokens, index, standing.RELATED_AFTER) else _DIAGNOSTIC
    # "Beta-blocker", "cardioverter-defibrillator": a compound names what its last part names.
    head = token.rsplit("-", 1)[-1] if "-" in token and not is_identifier(token) else token
    if _condition_at(tokens, index, head):
        return None if _relates(tokens, index, standing.RELATED_AFTER) else _CONDITION
    if DOSE_AMOUNT.fullmatch(token) or (token in standing.DOSE_UNITS and index and is_number(tokens[index - 1])):
        # "-1639G>A" is a substitution.
        return _DOSE if following != ">" and _names_a_medicine(tokens, index) else None
    if care_object_at(tokens, index) or token in standing.CARE_ACTS or head in terms.CARE_NOUNS or is_medicine(head) \
            or token.endswith(standing.PROCEDURE_FORMS):
        return None if following in terms.RESEARCH_AFTER_CARE or _relates(tokens, index, standing.RELATED_AFTER) else _CARE
    if _clinical_at(tokens, index):
        return _CLINICAL
    return _CONCLUSION if concludes_of_person(tokens, index) else None


def _tallied(tokens: list[str], index: int) -> bool:
    """"Pathogenic: 0", "3 likely pathogenic": a count of records by their class."""
    before = tokens[index - 2] if index >= 2 and tokens[index - 1] == "likely" else tokens[index - 1] if index else ""
    return (before[:1].isdigit() and is_number(before)) or (
        tokens[index + 1:index + 2] in ([":"], ["="]) and tokens[index + 2:index + 3] != [] and is_number(tokens[index + 2])
    )


def _condition_at(tokens: list[str], index: int, token: str) -> bool:
    if token in standing.CONDITIONS_BY_CONTEXT:
        return index > 0 and tokens[index - 1] in standing.BODY_WORDS
    return (is_condition(token) or is_condition_adjective(token)) and token not in standing.NOT_CONDITIONS_ALONE


def _names_a_medicine(tokens: list[str], index: int) -> bool:
    """Whether a medicine is named near the amount: "190 mg/dL" with none is a measurement."""
    return any(
        is_medicine(word) or word in standing.DOSED_THINGS for word in tokens[max(0, index - 12):index + 12]
    )


def _clinical_at(tokens: list[str], index: int) -> bool:
    """A word for the result's standing in the clinic, or for the check or the clinician that would give it one."""
    token = tokens[index].removesuffix("'s")
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if token in terms.CLINICAL_VISITS or token in terms.CONCLUSIVE or token in standing.CLINICIANS:
        return True
    # "The confirmation pass" is a step of the analysis; "clinical significance" is a source's term.
    if token in terms.CONFIRMATION_NOUNS or token in standing.CLINICAL_WORDS:
        return following not in standing.RESEARCH_AFTER_CLINICAL
    # "Further review of the common variants" is the note's own work; "orthogonal validation of the call" is the clinic's.
    return token in terms.CLINICAL_CHECKS and index > 0 and (
        tokens[index - 1] in standing.CLINIC_QUALIFIERS or (tokens[index - 1] in terms.CHECK_QUALIFIERS and following != "of")
    )


def _relates(tokens: list[str], index: int, after: frozenset[str]) -> bool:
    """Whether the name is there for what a gene, a variant or a score relates to: "risk of ...", "... genes"."""
    for word in tokens[index + 1:index + 3]:
        # "Breast cancer 55th": a score read out.
        if word in after or word.rsplit("-", 1)[-1] in after or (word[:1].isdigit() and word.endswith(("st", "nd", "rd", "th"))):
            return True
        if not word[:1].isalnum():
            break
    # "Order the drugs in the table", "add warfarin to the list": the name is filed, not given.
    following = tokens[index + 1:index + 5]
    if following[:1] and following[0] in terms.FILING_PREPOSITIONS and any(word in terms.RESEARCH_CONTAINERS for word in following[1:]):
        return True
    if any(word in standing.MENTIONED_AS for word in tokens[max(0, index - 3):index]):
        return True
    for position in range(index - 1, max(0, index - _RELATION_REACH), -1):
        word, lead = tokens[position], tokens[position - 1]
        if word in terms.POSSESSIVE_PERSONS or word in terms.FINITE:
            return False
        if word in standing.RELATION_STOPS:
            # "PGS000013 (coronary artery disease)": the name glosses the identifier.
            return word == "(" and _identifies(lead)
        if (word in standing.LINKING and (lead in standing.RELATED_BEFORE or _identifies(lead))) or (
            word == "to" and lead in standing.RELATED_TO
        ):
            return True
    return False


def _identifies(token: str) -> bool:
    return is_identifier(token) and not DOSE_AMOUNT.fullmatch(token)


def _is_topic(tokens: list[str]) -> bool:
    """A name with nothing said of it: a title, a tag, a search term."""
    if len(tokens) > _TOPIC_TOKENS:
        return False
    modifiers = 0  # words that lead up to a name: "hereditary breast and ovarian" before "cancer"
    listed = False  # the word follows "and" or a comma: one more name in a list
    for index, token in enumerate(tokens):
        if token in standing.SAYS_SOMETHING or token in terms.FINITE or token in terms.NEGATIONS or token in terms.EMPHASIS \
                or token in terms.URGENCY or token in terms.FREQUENCIES or token in terms.PERSON_PRONOUNS \
                or token in terms.PERSON_OBJECTS or token in terms.POSSESSIVE_PERSONS or token in standing.PERSONS_IN_A_TITLE \
                or DOSE_AMOUNT.fullmatch(token) or token in standing.DOSE_UNITS or (token.endswith("ly") and token != "likely"):
            return False
        if token == ":":
            # "Pharmacogenomics: warfarin" names an area and a topic. "Result: ..." states one.
            if not 0 < index <= 2 or tokens[index - 1] in standing.CONCLUDING:
                return False
            modifiers = 0
            continue
        if token in standing.JOINING or token in standing.LINKING:
            listed = token in standing.LISTING
            continue
        head = token.rsplit("-", 1)[-1]
        named = is_identifier(token) or token in standing.RELATED_AFTER or token in standing.RELATED_BEFORE \
            or _condition_at(tokens, index, head) or is_medicine(head) or head in terms.CARE_NOUNS \
            or token in terms.VARIANT_VERDICTS or token == "likely" or _clinical_at(tokens, index) \
            or token in standing.DIAGNOSTIC_WORDS or token.endswith(terms.PROCEDURE_ENDINGS)
        if named or listed:
            modifiers = 0
        elif token.isalpha() or token.replace("-", "").replace("'", "").isalpha():
            modifiers += 1
            if modifiers > 3:
                return False
        else:
            return False
        listed = False
    return modifiers == 0


def _plans_analysis(tokens: list[str]) -> bool:
    """"Check ...", "Next: look up ...", "Topic under investigation: ...": work on the evidence, not on the person."""
    start = skip(tokens, 0, terms.LIST_MARKERS)
    if start < len(tokens) and is_number(tokens[start]):
        start = skip(tokens, start + 1, {")", "-", ":"})
    lead = skip(tokens, start, standing.PLAN_LEADS)
    # "Find the variant in ClinVar" is work to do. "We find that ..." is what the note concludes.
    if lead < len(tokens) and tokens[lead] in standing.ANALYSIS_VERBS and tokens[lead + 1:lead + 2] != ["that"] and not (
        tokens[lead] in {"find", "found"} and any(word in {"is", "are"} for word in tokens[lead + 1:lead + 5])
    ):
        return True
    # "Stop the PRS run for ...", "limit the review to ...": the analysis is what is acted on.
    if lead < len(tokens) and tokens[lead] in standing.WORK_VERBS and any(
        word in standing.RESEARCH_WORK or _identifies(word) for word in tokens[lead + 1:lead + 5]
    ):
        return True
    # "Have the user confirm which statin they take."
    if lead < len(tokens) and tokens[lead] in {"have", "ask", "get"} and any(word in terms.PERSON_NOUNS for word in tokens[lead + 1:lead + 3]) \
            and any(word in standing.ASKED_TO for word in tokens[lead + 2:lead + 5]):
        return True
    return any(
        first == "under" and second in standing.UNDER_STUDY for first, second in zip(tokens[:12], tokens[1:13])
    ) or (start < len(tokens) and tokens[start] in standing.TOPIC_LABELS and ":" in tokens[start + 1:start + 5])


def _names_the_person(tokens: list[str]) -> bool:
    return any(
        token in standing.PERSON_WORDS or (token in terms.PERSON_NOUNS and person_at(tokens, index))
        for index, token in enumerate(tokens)
    )


def _asks_openly(tokens: list[str], asked: bool) -> bool:
    """A question that leaves its answer open. "Why is ... unsafe for her?" has already answered."""
    if not asked:
        return False
    opening = next(
        (position for position, token in enumerate(tokens[:30])
         if token in terms.INTERROGATIVES and (position == 0 or tokens[position - 1] in terms.LABEL_MARKS)),
        None,
    )
    if opening is None:
        return False
    word, after = tokens[opening], tokens[opening + 1:]
    if word in standing.PRESUPPOSING or word in terms.OBLIGATIONS:
        return False
    # "Is it not obvious ...", "is there any reason not to ...": asked to be agreed with.
    return word in standing.WH_WORDS or not any(token in terms.NEGATIONS for token in after[:8])


def _stretches(tokens: list[str]) -> Iterator[tuple[int, int]]:
    """The sentence in the stretches a "but" or a "however" divides it into: each shows its own standing."""
    start = 0
    for index, token in enumerate(tokens):
        # "No confirmation yet from the clinic", "not yet confirmed": "yet" here is "so far" and divides nothing.
        if token in standing.STANDING_BREAKS and not (
            token == "yet" and any(word in terms.NEGATIONS for word in tokens[max(start, index - 3):index])
        ):
            yield start, index
            start = index + 1
    yield start, len(tokens)


def _says_who(words: list[str]) -> bool:
    """Whether the stretch names its source or reports what the person or their clinician said."""
    for index, token in enumerate(words):
        bare = token.removesuffix("'s")
        following = words[index + 1] if index + 1 < len(words) else ""
        if bare in standing.DOCUMENTS or token in standing.REPORTED or token.startswith(("pmid", "rcv", "vcv", "scv")) \
                or any(part in terms.SOURCE_NAMES and part != "who" for part in bare.split("-")):
            return True
        # "Medication list from the user: ...".
        if token in {"from", "by"} and any(word in standing.PERSONS_IN_A_TITLE for word in words[index + 1:index + 3]):
            return True
        if token == "per" and (
            following in terms.AFTER_PER or following in terms.SOURCE_NAMES or following in terms.SOURCE_NOUNS
            or is_identifier(following)
        ):
            return True
        if token == "own" and following in terms.OWN_ACCOUNT:
            return True
        if token in standing.PERSON_SAYINGS and index and words[index - 1] in terms.POSSESSIVE_PERSONS:
            return True
        if token in standing.LISTED_AS and any(
            word in standing.MEDICATION_WORDS or word in terms.POSSESSIVE_PERSONS for word in words[max(0, index - 3):index]
        ):
            return True
        before = words[max(0, index - 5):index]
        if token in standing.SAID and _speaks(before):
            return True
        if token in terms.SAID_BY_THEM and before[-1:] == ["they"]:
            return True
        if bare in standing.CLINICIANS and (
            "by" in words[max(0, index - 3):index]
            or any(word in standing.CLINICIAN_ACTED for word in words[index + 1:index + 3])
        ):
            return True
    return False


def _speaks(before: list[str]) -> bool:
    """Whether the words before a reporting verb name who speaks: the person, a clinician, a source."""
    if any(word in terms.OWN_VOICE and word != "that" for word in before[-3:]):
        return False
    return any(
        word in terms.PERSON_PRONOUNS or word in terms.PERSON_NOUNS or word.removesuffix("'s") in terms.SOURCE_NOUNS
        or word in standing.CLINICIANS or word.removesuffix("'s") in standing.SPEAKERS
        for word in before
    )


def _hedged(words: list[str], asked: bool) -> bool:
    for index, token in enumerate(words):
        following = words[index + 1] if index + 1 < len(words) else ""
        if index < 4 and token in standing.READINGS and _offered_as_one(words, index):
            return True
        if token in standing.HEDGES:
            if token == "likely" and (following in terms.VARIANT_VERDICTS or (index and words[index - 1] in {"most", "very"})):
                continue
            if token in {"question", "doubt"} and any(
                word in terms.NEGATIONS or word in standing.UNDOUBTING for word in words[max(0, index - 3):index]
            ):
                continue
            return True
        if token == "would" and (following in standing.AFTER_WOULD or tuple(words[index + 1:index + 3]) in standing.AFTER_WOULD_BE):
            return True
        if index == 0 and token in {"when", "whenever"} and not asked:
            return True
        if token == "if" and (
            index == 0 or words[index - 1] in standing.ASKING_IF or any(word in standing.CONDITIONALS for word in words[index + 1:])
        ):
            return True
    return False


def offered_as_one_reading(words: list[str]) -> bool:
    return any(word in standing.READINGS and _offered_as_one(words, index) for index, word in enumerate(words[:4]))


def _offered_as_one(words: list[str], index: int) -> bool:
    """"One reading is that ...", "an explanation worth testing is that ...": one account among others, not the note's."""
    return all(word in standing.ONE_OF_SEVERAL for word in words[:index]) and index > 0 and any(
        pair in (("is", "that"), ("be", "that")) for pair in zip(words[index + 1:index + 6], words[index + 2:index + 7])
    )


def _evidence_falls_short(words: list[str], index: int) -> bool:
    """"The result cannot be used to choose ...", "nothing here advises ...": what the evidence at hand does not do."""
    token, after = words[index], words[index + 1:index + 6]
    if token in standing.NONE_OF and after[:1] in (["here"], ["in"], ["of"]) and (
        after[0] == "here" or after[1:2] in (["this"], ["these"], ["the"])
    ):
        return any(word in standing.DECIDING for word in after)
    subject = words[max(0, index - 3):index]
    return token in {"cannot", "not"} and any(word in standing.EVIDENCE_AT_HAND for word in subject) \
        and not any(_thing_at(words, position) == _CARE for position in range(max(0, index - 3), index)) \
        and any(word in standing.DECIDING for word in after)


def _denied(words: list[str]) -> bool:
    """Whether the stretch denies or limits what it names: "does not establish", "cannot say", "no evidence that"."""
    for index, token in enumerate(words):
        if token in standing.LIMITS:
            return True
        if token in terms.NEGATIONS and _evidence_falls_short(words, index):
            return True
        if token in standing.OVERREACHING and "to" in words[index + 1:index + 3]:
            return True
        if token not in terms.NEGATIONS or (index + 1 < len(words) and (token, words[index + 1]) in terms.UNDOUBTED):
            continue
        if any(word in standing.NOTE_ITSELF for word in words[max(0, index - 3):index + 1]):
            return True
        for word in words[max(0, index - 2):index + _DENIAL_REACH]:
            if word in standing.NEEDS or word in standing.GAINS:
                break
            if word in standing.EPISTEMIC:
                return True
    return False


def _negated(words: list[str]) -> bool:
    """Whether the stretch says what the result is not: "not a clinical result", "has not been clinically confirmed"."""
    return any(word in standing.LIMITS for word in words) or any(
        word in terms.NEGATIONS and (word, following) not in terms.UNDOUBTED for word, following in zip(words, [*words[1:], ""])
    )


def _waives(words: list[str]) -> bool:
    """Whether the stretch says a check is not needed or not worth it."""
    # "Do not skip clinical confirmation" keeps the check.
    if any(
        (word in terms.WAIVERS or word in standing.WORTHLESS) and not any(near in {"not", "never", "cannot"} for near in words[max(0, index - 3):index])
        for index, word in enumerate(words)
    ):
        return True
    whole = False  # a "no" or a "nothing" that stands for its clause: "no ... is needed"
    for index, word in enumerate(words):
        if word in terms.CLAUSE_BREAKS and word not in {"and", "or"}:
            whole = False
        elif word in standing.NONE_OF or word in standing.SCARCELY:
            whole = True
        if (word in standing.NEEDS or word in standing.GAINS) and (
            whole or any(near in terms.NEGATIONS for near in words[max(0, index - 3):index]) or words[index + 1:index + 2] == ["not"]
        ):
            return True
    return False


def _asks_for_confirmation(words: list[str], asked: bool) -> bool:
    """Whether the stretch says the result needs the clinic: "should be confirmed", "worth raising with ..."."""
    if asked and words[:1] == ["why"]:
        return False
    return any(
        word in standing.NEEDS or word in standing.CALLS_FOR or word in terms.OBLIGATIONS or word in standing.UNTIL_CONFIRMED
        or word in standing.CONSULTING
        for word in words
    )


def _left_to_a_clinician(words: list[str]) -> bool:
    """"... is for the prescriber to decide", "discuss ... with their cardiologist", "a question for the GP"."""
    waived = _waives(words)
    for index, token in enumerate(words):
        if token.removesuffix("'s") not in standing.HANDED_TO:
            continue
        before, after = words[max(0, index - 4):index], words[index + 1:index + 5]
        if any(word in standing.CLINICIAN_JUDGES for word in after):
            return True
        if waived:
            continue
        handed = any(word in {"with", "to", "for"} for word in before) and any(word in standing.HANDING_OVER for word in words[:index])
        # "That is for them and their clinician", "doses are for the clinic to set".
        theirs = any(pair in (("is", "for"), ("are", "for")) for pair in zip(words[max(0, index - 6):index], words[max(0, index - 5):index]))
        if handed or theirs:
            return True
    return False


def _family_history(words: list[str]) -> bool:
    """"The person's mother was diagnosed with ...", "an aunt had ...": a relative's history, as a record of the past."""
    return any(
        word in standing.RELATIVES and any(later in standing.IN_THE_PAST for later in words[index + 1:index + 4])
        for index, word in enumerate(words)
    )


def _records_the_analysis(words: list[str]) -> bool:
    """"The carrier screen found ...": what the analysis returned, with the class its source gave it."""
    return any(
        word in standing.ANALYSES and any(later in standing.ANALYSIS_FOUND for later in words[index + 1:index + 3])
        for index, word in enumerate(words)
    )


def disclaims(sentence: list[str]) -> bool:
    """"The entry does not say that ...", "no claim is made that ...": what follows is what the note does not say."""
    for index, token in enumerate(sentence[:8]):
        if token in terms.NEGATIONS:
            said = next((at for at in range(index + 1, min(len(sentence), index + 5)) if sentence[at] in standing.SAYING), None)
            if said is not None and any(word in standing.WHAT_IS_SAID for word in sentence[said + 1:said + 4]):
                return True
    return False


def _within_the_research(words: list[str]) -> bool:
    """"... within this review": the check spoken of is the note's own."""
    return any(
        first in {"within", "in", "during", "for"} and second in {"this", "the", "current"} and third in terms.RESEARCH_SCOPES
        for first, second, third in zip(words, words[1:], words[2:])
    )


def _describes_in_general(words: list[str]) -> bool:
    """What a gene, a marker or a medicine does or relates to, with no one it is said of."""
    return any(word in standing.GENERAL for word in words)


def _states_a_dose(words: list[str]) -> bool:
    return any(
        DOSE_AMOUNT.fullmatch(word) or word in terms.FREQUENCIES
        or (word in standing.DOSE_UNITS and index and is_number(words[index - 1]))
        for index, word in enumerate(words)
    )


def _clause_around(tokens: list[str], index: int) -> list[str]:
    start = index
    while start > 0 and index - start < _CLAUSE_TOKENS and tokens[start - 1] not in terms.CLAUSE_BREAKS:
        start -= 1
    end = index + 1
    while end < len(tokens) and end - index < _CLAUSE_TOKENS and tokens[end] not in terms.CLAUSE_BREAKS:
        end += 1
    return tokens[start:end]
