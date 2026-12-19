"""What single words name to the journal's wording check: a person, a medicine, a condition, a variant."""

from __future__ import annotations

import re

from . import _clinical_wording_terms as terms

DOSE_AMOUNT = re.compile(r"[0-9]+(?:\.[0-9]+)?(?:mg|mcg|µg|ug|g|ml|iu)")
_NUMBER = re.compile(r"[0-9]+(?:[.,][0-9]+)?%?")
_GUARD_REACH = 6


def skip(words: list[str], index: int, skipped: frozenset[str] | set[str]) -> int:
    while index < len(words) and words[index] in skipped:
        index += 1
    return index


def is_identifier(token: str) -> bool:
    return (
        "_" in token
        or ("." in token and not token.replace(".", "").isdigit())
        or (any(character.isdigit() for character in token) and any(character.isalpha() for character in token))
    )


def is_number(token: str) -> bool:
    return bool(_NUMBER.fullmatch(token))


def person_at(clause: list[str], index: int) -> bool:
    """Whether the word here names the person the note is about, as the one acting or described."""
    token = clause[index]
    if token in terms.PERSON_PRONOUNS:
        return True
    return token in terms.PERSON_NOUNS and (
        index == 0 or clause[index - 1] in terms.PERSON_DETERMINERS or clause[index - 1] in terms.OWNED_THINGS
    )


def names_person(clause: list[str]) -> bool:
    return any(person_at(clause, index) for index in range(len(clause)))


def is_medicine(token: str) -> bool:
    return token in terms.MEDICINES or (
        len(token) >= 7 and token.endswith(terms.MEDICINE_STEMS) and not is_identifier(token)
        and token not in terms.NOT_MEDICINES
    )


def is_condition(token: str) -> bool:
    # "MODY3", "SCA3": a numbered form of a condition.
    token = token.rstrip("0123456789") if len(token.rstrip("0123456789")) >= 3 else token
    if token in terms.CONDITIONS or (token.endswith("s") and token[:-1] in terms.CONDITIONS):
        return True
    return len(token) >= 7 and token.endswith(terms.CONDITION_ENDINGS) and token not in terms.NOT_CONDITIONS \
        and not is_identifier(token)


def is_condition_adjective(token: str) -> bool:
    """"Diabetic", "thalassemic", "cirrhotic": a condition, as what a person is said to be."""
    if token in terms.CONDITION_ADJECTIVES:
        return True
    if token in terms.NOT_CONDITION_ADJECTIVES:
        return False
    return (token.endswith("emic") and is_condition(token[:-1] + "a")) or (token.endswith("otic") and is_condition(token[:-3] + "sis"))


def names_condition(words: list[str]) -> bool:
    return any(is_condition(word) for word in words)


def names_variant(words: list[str]) -> bool:
    return any(word in terms.VERDICT_SUBJECTS or is_identifier(word) for word in words)


def care_object_at(words: list[str], index: int) -> bool:
    """Whether the word here names something of care: a medicine, a procedure, a dose. "Drug label" names a label."""
    following = words[index + 1] if index + 1 < len(words) else ""
    return following not in terms.RESEARCH_AFTER_CARE and _care_word(words, index)


def _care_word(words: list[str], index: int) -> bool:
    token = words[index]
    if token in terms.DOSE_UNITS and index and is_number(words[index - 1]):
        return True
    return (
        token in terms.CARE_NOUNS
        or is_medicine(token)
        or bool(DOSE_AMOUNT.fullmatch(token))
        or (len(token) >= 8 and token.endswith(terms.PROCEDURE_ENDINGS) and token not in terms.NOT_PROCEDURES)
    )


def names_care(words: list[str]) -> bool:
    return any(care_object_at(words, index) for index in range(len(words)))


def care_object_of(words: list[str], reach: int = 7) -> bool:
    """Whether the words open with something of care as what is acted on: "the usual dose of ...", "to prasugrel"."""
    for index, word in enumerate(words[:reach]):
        if word in terms.OBJECT_ENDS or word in terms.RESEARCH_BEFORE_CARE or word in terms.SAYING:
            return False
        if _care_word(words, index):
            # "Change the dose column", "add warfarin to the list": what is acted on is the research material.
            return care_object_at(words, index) and not _filed(words[index + 1:index + 5])
    return False


def _filed(words: list[str]) -> bool:
    """Whether the words put what came before them in the research material: "to the list", "from the lookup queue"."""
    return bool(words) and words[0] in terms.FILING_PREPOSITIONS and any(
        word in terms.RESEARCH_CONTAINERS for word in words[1:]
    )


def is_guarded(clause: list[str], start: int, end: int) -> bool:
    """Whether the statement between these positions is hedged, asked or denied, as the words around it read."""
    window = _without_emphasis(clause[max(0, start - _GUARD_REACH):end + 4])
    if any(token in terms.UNCERTAINTY for token in window):
        return True
    if any(token in terms.QUESTION_AUXILIARIES for token in clause[max(0, start - 1):start + 1]):
        return True
    return sum(_denies(window, position) for position in range(len(window))) % 2 == 1


def _without_emphasis(window: list[str]) -> list[str]:
    """The words without "no doubt" and "without question", which neither doubt nor deny."""
    if "doubt" not in window and "question" not in window:
        return window
    pairs = list(zip(window, window[1:]))
    return [
        token for position, token in enumerate(window)
        if not (pairs[position:position + 1] and pairs[position] in terms.UNDOUBTED)
        and not (position and pairs[position - 1] in terms.UNDOUBTED)
    ]


def _denies(window: list[str], position: int) -> bool:
    """Whether the word here denies. "Is it not obvious that ..." asserts; "it is not certain that ..." denies."""
    if window[position] not in terms.NEGATIONS:
        return False
    asserted = window[position + 1:position + 2] and window[position + 1] in terms.RHETORICAL
    return not asserted or window[max(0, position - 1):position] in (["is"], ["was"], ["are"])
