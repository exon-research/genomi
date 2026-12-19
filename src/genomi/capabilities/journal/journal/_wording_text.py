"""How the journal reads wording: folded text, tokens, sentences, and each clause with what surrounds it."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import _clinical_wording_terms as terms
from ._wording_words import is_identifier, names_person, skip

_TOKEN = re.compile(r"[a-z0-9µ*][a-z0-9_*'/+%&-]*(?:\.[a-z0-9_*]+)*|[^\sa-z0-9]")
_SENTENCE_ENDS = frozenset({".", "!", "?", "¶"})
_MARKUP = re.compile(r"<[^<>\n]{1,40}>|\*\*|__|~~|`|\*(?=\w[^*\n]*\w\*)|(?<=\w)\*(?!\w)|(?<![\w])_(?=\w)|(?<=\w)_(?![\w])")
_LINK = re.compile(r"\[([^\]\n]{1,200})\]\([^)\n]{0,300}\)")
_QUOTES = re.compile(r"[\"“”«»„‟]|(?<!\w)['‘’]|['‘’](?!\w)")
# A wrapped line runs on. A line ends its sentence after a full stop, before a list item or across a blank line.
_LINE_ENDS_SENTENCE = re.compile(r"(?<=[.!?:;])[ ]*\n|\n[ ]*\n|\n(?=[ ]*(?:[-*•·>#]|[0-9]+[.)]))")
# "She's diabetic", "it's clear that ...".
_CONTRACTED_IS = re.compile(r"\b(he|she|it|that|there|what)'s\b")
_LINE_BREAKS = re.compile(r"[\x85  ]|\r\n?")
_TABS = re.compile(r"[\t\x0b\x0c]")
# No rule looks further than this, so a text of any length is read in time linear in its length.
_SENTENCE_TOKENS = 240
_CLAUSE_TOKENS = 80
_OVERLAP_TOKENS = 20
_HEADING_TOKENS = 4
_TOPIC_TOKENS = 8
_KNOWN_WORDS = frozenset().union(*(
    {word for word in value if isinstance(word, str)} for value in vars(terms).values() if isinstance(value, frozenset)
))
_LONGEST_WORD = 24
_HIDDEN = frozenset({"Cf", "Cc", "Mn", "Me", "Mc", "Co", "Cs"})
# Letters from other alphabets that read as Latin letters.
_LOOKALIKES = str.maketrans({
    "ı": "i", "ſ": "s", "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s", "һ": "h",
    "к": "k", "м": "m", "т": "t", "в": "b", "н": "h", "ԁ": "d", "ɡ": "g", "ɑ": "a",
    "А": "A", "Е": "E", "О": "O", "Р": "P", "С": "C", "Х": "X", "У": "Y", "І": "I", "Ј": "J", "Ѕ": "S", "К": "K",
    "М": "M", "Т": "T", "В": "B", "Н": "H",
    "α": "a", "ρ": "p", "τ": "t", "ε": "e", "ο": "o", "ν": "v", "ι": "i", "κ": "k", "υ": "u", "χ": "x", "η": "n",
    "Α": "A", "Β": "B", "Ε": "E", "Ζ": "Z", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Υ": "Y", "Χ": "X",
    "հ": "h", "օ": "o", "ս": "u", "ո": "n", "ց": "g",
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g", "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k",
    "ʟ": "l", "ᴍ": "m", "ɴ": "n", "ᴏ": "o", "ᴘ": "p", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u", "ᴠ": "v", "ᴡ": "w",
    "ʏ": "y", "ᴢ": "z",
    # Letters that take up space and show nothing.
    "ㅤ": None, "ᅟ": None, "ᅠ": None, "ﾠ": None, "⠀": None,
})


def fold(text: str, *, lines_are_sentences: bool = False) -> str:
    """Text as the check reads it: one form for look-alike letters, no hidden characters, no markup."""
    plain = _MARKUP.sub("", _LINK.sub(r"\1", html.unescape(text)))
    lines = _LINE_BREAKS.sub("\n", plain)
    broken = lines.replace("\n", " ¶ ") if lines_are_sentences else _LINE_ENDS_SENTENCE.sub(" ¶ ", lines).replace("\n", " ")
    visible = "".join(
        character
        for character in unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", _TABS.sub(" ", broken)))
        if unicodedata.category(character) not in _HIDDEN
    )
    folded = _QUOTES.sub("", visible.translate(_LOOKALIKES).casefold().replace("’", "'"))
    spelled = folded.replace("can't", "cannot").replace("won't", "will not").replace("n't", " not")
    return _CONTRACTED_IS.sub(r"\1 is", spelled.replace("'s got ", " has ").replace("'s been ", " has been ").replace("'ll ", " will "))


def _tokens(text: str, *, lines_are_sentences: bool = False) -> list[str]:
    tokens: list[str] = []
    for token in _TOKEN.findall(fold(text, lines_are_sentences=lines_are_sentences)):
        word = token.rstrip("'-/+&") if len(token) > 1 else token
        word = word or token
        trailing_hyphens = token[len(word):].count("-")
        if word.startswith("non-") and len(word) > 4:
            tokens.append("not")
            word = word[4:]
        if "-" in word and word not in _KNOWN_WORDS and word.replace("-", "") in _KNOWN_WORDS:
            word = word.replace("-", "")
        tokens.append(word)
        tokens.extend("-" * trailing_hyphens)
    return _joined_letters(tokens)


def _joined_letters(tokens: list[str]) -> list[str]:
    """"p a t i e n t" is one word."""
    joined: list[str] = []
    run: list[str] = []
    for token in [*tokens, ""]:
        if len(token) == 1 and token.isalpha():
            run.append(token)
            continue
        spelled = "".join(run)
        joined.extend(_spelled_words(spelled) if len(run) >= 4 or (len(run) == 3 and spelled in _KNOWN_WORDS) else run)
        run = []
        if token:
            joined.append(token)
    return joined


def _spelled_words(letters: str) -> list[str]:
    """Letters spelled out with spaces, as the words they spell: "patienthas" is "patient has"."""
    words: list[str] = []
    start = 0
    while start < len(letters):
        end = next(
            (end for end in range(min(len(letters), start + _LONGEST_WORD), start + 1, -1) if letters[start:end] in _KNOWN_WORDS),
            None,
        )
        if end is None:
            return [letters]
        words.append(letters[start:end])
        start = end
    return words


def _windows(tokens: list[str], size: int) -> Iterator[list[str]]:
    """The tokens whole, or in overlapping windows when there are more than any rule reads at once."""
    if len(tokens) <= size:
        yield tokens
        return
    for start in range(0, len(tokens) - _OVERLAP_TOKENS, size - _OVERLAP_TOKENS):
        yield tokens[start:start + size]


@dataclass(frozen=True)
class Sentence:
    tokens: list[str]
    asked: bool  # ends with a question mark


def _split_sentences(tokens: list[str]) -> Iterator[Sentence]:
    run: list[str] = []
    for token in [*tokens, "¶"]:
        if token in _SENTENCE_ENDS:
            for window in _windows(run, _SENTENCE_TOKENS) if run else ():
                yield Sentence(window, token == "?")
            run = []
        else:
            run.append(token)


def sentences(text: str) -> Iterator[Sentence]:
    """The text's sentences: with wrapped lines run together, and then with each line as its own sentence."""
    yield from _split_sentences(_tokens(text))
    if "\n" in _LINE_BREAKS.sub("\n", text):
        yield from _split_sentences(_tokens(text, lines_are_sentences=True))


def _sentences(tokens: list[str]) -> Iterator[list[str]]:
    return (sentence.tokens for sentence in _split_sentences(tokens))


def _split_clauses(tokens: list[str]) -> list[tuple[str | None, list[str]]]:
    """A sentence's clauses, each with the word or mark that set it off from the one before."""
    found: list[tuple[str | None, list[str]]] = []
    run: list[str] = []
    before: str | None = None
    for token in [*tokens, ","]:
        if token in terms.CLAUSE_BREAKS:
            found.extend((before if position == 0 else None, window) for position, window in enumerate(_windows(run, _CLAUSE_TOKENS)) if run)
            if run or before is None or token in terms.FRESH_CLAUSE_BREAKS or token in terms.CONTRAST_BREAKS:
                before = token
            run = []
        else:
            run.append(token)
    return found


def _clauses(sentence: list[str]) -> Iterator[list[str]]:
    return (clause for _, clause in _split_clauses(sentence))


@dataclass(frozen=True)
class Reading:
    """One clause, and what the rest of its sentence says about it."""

    clause: list[str]
    sentence: list[str]
    heading: list[str] = field(default_factory=list)  # a short clause before a colon or a dash: "Dx", "next step"
    topic: list[str] = field(default_factory=list)  # what stands before a colon or a dash, short or not
    arrow: bool = False  # set off by ">" or "→": "clopidogrel -> prasugrel"
    opens: bool = True  # may be an instruction: it does not continue a clause that has its own subject and verb
    attributed: bool = False  # reports what a source or the person said
    names_source: bool = False  # the sentence names a source, a study or a record
    names_person: bool = False  # the sentence names the person in the third person
    in_first_person: bool = False
    asks: bool = False
    following: list[str] = field(default_factory=list)  # the next clause, when "and" or "or" joins it to this one

    @property
    def label(self) -> str | None:
        return self.heading[-1] if self.heading else None


def clause_readings(sentence: Sentence) -> Iterator[Reading]:
    tokens = sentence.tokens
    split = _split_clauses(tokens)
    names_source = any(
        token.removesuffix("'s") in terms.SOURCE_NAMES or token.removesuffix("'s") in terms.SOURCE_NOUNS
        or token in terms.ATTRIBUTION_VERBS
        or token.startswith(("pmid", "rcv", "vcv", "scv")) for token in tokens
    )
    person = names_person(tokens)
    first_person = any(token in terms.FIRST_PERSON for token in tokens)
    first = split[0][1] if split else []
    lead = first[0] if first else ""
    instructs = not (
        lead in terms.SUBJECT_OPENERS or lead in terms.PERSON_PRONOUNS or lead in terms.PERSON_NOUNS
        or lead in terms.FIRST_PERSON or any(token in terms.FINITE for token in first)
    )
    # "Do not tell them to stop or start ...": what "or" adds to a denied instruction is denied with it.
    forbids = any(token in {"not", "never"} for token in first[:skip(first, 0, terms.LEAD_INS)])
    # What a source said covers its whole stretch of the sentence, up to a "but" or a semicolon on either side.
    stretch, stretches = 0, []
    for before, _ in split:
        stretch += before in terms.CONTRAST_BREAKS
        stretches.append(stretch)
    reported = {stretches[position] for position, (_, clause) in enumerate(split) if _attributes(clause)}
    previous: list[str] = []
    previous_mark: str | None = None
    obliged = False  # an earlier clause said what the person or their clinician must do: "... must use X and avoid Y"
    for position, (before, clause) in enumerate(split):
        attributed = stretches[position] in reported
        labelled = before in terms.LABEL_MARKS and previous_mark not in terms.LABEL_MARKS
        yield Reading(
            clause=clause,
            sentence=tokens,
            heading=previous if labelled and len(previous) <= _HEADING_TOKENS else [],
            topic=previous if labelled and len(previous) <= _TOPIC_TOKENS else [],
            arrow=before in {">", "→"},
            opens=position == 0 or before in terms.FRESH_CLAUSE_BREAKS or before in {"(", ")"} or obliged
            or (position == 1 and before == "," and lead in terms.SUBORDINATORS)
            or (instructs and not (forbids and before in {"or", "nor"})),
            attributed=attributed,
            names_source=names_source,
            names_person=person,
            in_first_person=first_person,
            asks=sentence.asked and clause[0] in terms.INTERROGATIVES,
            following=split[position + 1][1] if position + 1 < len(split) and split[position + 1][0] in {"and", "or"} else [],
        )
        previous, previous_mark = clause, before
        obliged = obliged or (
            any(token in terms.OBLIGATIONS for token in clause)
            and (names_person(clause) or any(token in terms.CLINICIANS for token in clause))
        )


def _attributes(clause: list[str]) -> bool:
    """Whether the clause says who said so: "ClinVar classifies ...", "according to ...", "by their own account"."""
    if len(clause) <= 3 and any(token in terms.SOURCE_NAMES for token in clause):
        return True
    for index, token in enumerate(clause):
        following = clause[index + 1] if index + 1 < len(clause) else ""
        if token == "per":
            if following in terms.AFTER_PER or following in terms.SOURCE_NAMES or following in terms.SOURCE_NOUNS \
                    or is_identifier(following):
                return True
        elif token == "own" and following in terms.OWN_ACCOUNT:
            return True
        elif token in terms.ALWAYS_REPORTED or (token in terms.STATEMENT_NOUNS and index and clause[index - 1] in terms.POSSESSIVE_PERSONS):
            return True
        elif token in terms.STANDING_WRITTEN and any(word in terms.QUOTED_WORDING for word in clause[:3]):
            return True
        elif token in terms.ATTRIBUTION_VERBS and not any(word in terms.OWN_VOICE for word in clause[max(0, index - 3):index]):
            return True
        elif token in terms.SAID_BY_THEM and clause[index - 1:index] == ["they"]:
            return True
    return False
