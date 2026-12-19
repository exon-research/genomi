"""Conclusions a research note does not draw: about the result's place in the clinic, and about the person.

"This result is diagnostic" concludes about the result. "She is at high risk of ...", "his hearing loss is caused
by ...", "the tremor is hereditary" and "their child will be affected" conclude about the person: their risk, the
cause and nature of what they have, and what will happen to them or theirs. Risk said of a gene, a variant or a
score ("carriers have a 70% lifetime risk") is research and is not read here.

``result_conclusion`` reads one clause. ``concludes_of_person`` reads a sentence at one word, for
``_wording_standing``, which records the sentence when it shows whose statement it is or how sure it is.
"""

from __future__ import annotations

from . import _clinical_wording_terms as terms
from . import _wording_standing_terms as standing
from ._wording_text import Reading
from ._wording_words import is_condition, is_guarded, is_identifier, is_number, skip

_KNOWN = frozenset().union(*(
    {word for word in value if isinstance(word, str)}
    for module in (terms, standing) for value in vars(module).values() if isinstance(value, frozenset)
))
# People a conclusion is drawn about: the person, and those who are theirs.
_PEOPLE = terms.PERSON_NOUNS | frozenset({
    "child", "children", "baby", "babies", "son", "sons", "daughter", "daughters", "offspring", "kids", "boy", "girl",
    "infant", "mother", "father", "sister", "brother", "sibling", "siblings", "husband", "wife", "partner", "fetus",
    "foetus", "grandchild", "grandchildren",
})
_DEFINITE = frozenset({"the", "this", "that", "our", "my", "your"})
_ARTICLES = frozenset({"the", "a", "an", "this", "that", "these", "those", "each", "every", "any", "no", "its"})
_TITLES = frozenset({"mr", "mrs", "ms", "miss", "dr", "mx"})
# Before a name: "... that Pavel is", "we conclude Omar is".
_BEFORE_A_NAME = _TITLES | frozenset({
    "that", ",", ":", "—", "–", "and", "but", "conclude", "concluded", "find", "found", "think", "believe", "means",
    "shows", "show", "establish", "establishes", "confirms", "proves", "so", "therefore",
})
_NOT_NAMES = frozenset({
    "everyone", "everybody", "whoever", "anybody", "life", "today", "nothing", "something", "rearrangement",
    "translocation", "inversion", "expansion", "repeat", "pattern", "signal", "difference", "discrepancy",
})
# "Hodgkin's lymphoma", "Wilson's disease": the name is part of a condition's.
_NAMED_AFTER = frozenset({
    "disease", "syndrome", "disorder", "lymphoma", "sarcoma", "tumor", "tumour", "palsy", "chorea", "thyroiditis",
    "anomaly", "phenomenon", "ataxia", "dystrophy", "anaemia", "anemia",
})
_PLURAL_VERBS = frozenset({"are", "remain", "have", "face", "carry", "run", "bear", "stand"})

# Risk, and how much of it.
_RISK = frozenset({"risk", "chance", "odds", "likelihood", "probability"})
_LEVELS = frozenset({
    "high", "higher", "highest", "elevated", "increased", "raised", "heightened", "greater", "substantial",
    "significant", "considerable", "serious", "severe", "strong", "extreme", "marked", "moderate", "low", "lower",
    "lowest", "reduced", "decreased", "minimal", "negligible", "small", "slight", "average", "doubled", "tripled",
    "quadrupled", "double", "triple", "twice", "certain",
})
_NUMBER_WORDS = frozenset({"one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"})
_AFTER_A_FIGURE = frozenset({"%", "percent", "in", "times", "fold", "x"})
# "Risk allele", "risk score", "odds ratio": research words, not a statement of anyone's risk.
_RISK_IN_RESEARCH = standing.RELATED_AFTER | frozenset({
    "ratio", "ratios", "estimate", "estimates", "factor", "factors", "figure", "figures", "tool", "language",
    "words", "wording", "banner", "band", "communication", "assessment", "stratification",
})
_IS_AT = frozenset({"is", "are", "was", "remains", "remain", "stays", "be", "sits", "stands"})
_HOLDS = frozenset({"has", "have", "faces", "face", "carries", "carry", "runs", "run", "bears", "bear", "stands", "stand"})
_PUT_AT = frozenset({"him", "her", "you"})
# Words that end a noun phrase from behind: what stands before them is another part of the sentence.
_PHRASE_ENDS = terms.FINITE | terms.CLAUSE_BREAKS | frozenset({"of", "for", "with", "on", "to", "by", "from", "at", "as", "than"})
_DEGREES = terms.EMPHASIS | frozenset({
    "about", "roughly", "approximately", "around", "nearly", "almost", "at", "a", "an", "the", "most", "more",
    "much", "far", "well", "over", "above", "up", "to", "some",
})

# Cause, nature and course.
_CAUSED = frozenset({"caused", "explained", "driven", "produced", "triggered"})
_DUE = frozenset({"due", "attributable", "secondary", "owing", "down"})
_OUTCOME_OF = frozenset({"consequence", "result", "product", "manifestation", "complication", "effect"})
_COMES_FROM = frozenset({"stems", "stem", "results", "result", "arises", "arise", "comes", "come", "derives", "derive", "originates"})
_INHERITED = frozenset({"hereditary", "inherited", "genetic", "monogenic", "polygenic", "familial", "heritable", "congenital", "mendelian"})
_CAUSE_NOUNS = frozenset({"cause", "reason", "origin", "source", "explanation", "root"})
_OF_ORIGIN = frozenset({"origin", "cause", "aetiology", "etiology", "nature"})
_BE = frozenset({"is", "are", "was", "were"})
# After "the cause of her ... is a", these leave the cause open.
_LEFT_OPEN = frozenset({"question", "matter", "mystery", "puzzle", "topic", "subject", "priority"})
# What is the person's but is not their health: "her result is explained by ...", "his call is due to ...".
_NOT_OF_HEALTH = (
    terms.RELATION_NOUNS - {"symptom", "symptoms", "signs", "features", "phenotype", "trait", "children", "child"}
) | terms.RESULT_WORDS | terms.VARIANT_WORDS | terms.OWN_DATA | standing.RESEARCH_WORK | standing.ANALYSES | frozenset({
    "coverage", "depth", "quality", "ancestry", "zygosity", "homozygosity", "heterozygosity", "value", "values",
    "count", "counts", "rate", "number", "request", "message", "account", "statement", "consent", "approval",
    "age", "sex", "name", "decision", "choice", "wish", "worry", "admixture", "projection", "cluster", "ranking",
    "position", "placement", "status", "one", "own", "side",
    # Traits that are no illness: "her red hair is explained by ...".
    "hair", "eyes", "eye", "colour", "color", "height", "taste", "tolerance", "persistence", "earwax", "freckles",
    "chronotype", "perception", "preference", "pigmentation", "complexion", "handedness", "sensitivity",
})
# With "chance" or "odds", what makes it a matter of health: "chance of developing ...", "odds of ... disease".
_FALLING_ILL = frozenset({"developing", "getting", "having", "suffering", "affected", "disease", "illness", "condition", "dying", "death"})
_COURSE = frozenset({"develop", "get", "have", "suffer"})
_ILLNESS = frozenset({"condition", "illness", "disease", "disorder", "syndrome"})
_WITH_SYMPTOMS = frozenset({"with", "has", "have", "having", "shows"})
# Words that say the note is concluding: "we conclude ...", "the data establish that ...", "overall: ...".
_CONCLUDING = frozenset({
    "conclude", "concluded", "concludes", "find", "found", "finds", "determined", "establish", "establishes",
    "established", "show", "shows", "showed", "prove", "proves", "proved", "demonstrate", "demonstrates", "confirm",
    "confirms", "means", "overall", "conclusion", "summary", "line", "short", "verdict",
})
_ANCHORS = _RISK | _CAUSED | _DUE | _OUTCOME_OF | _COMES_FROM | _INHERITED | _CAUSE_NOUNS | frozenset({"will", "symptoms"})


def concludes_of_person(tokens: list[str], index: int) -> bool:
    """Whether the word here states the person's risk, the cause or nature of what they have, or what is to come."""
    token = tokens[index]
    if token not in _ANCHORS:
        return False
    if token in _RISK:
        return _risk_stated(tokens, index)
    if token == "will":
        return _foretold(tokens, index)
    if token == "symptoms":
        return _symptoms_explained(tokens, index)
    if token in _CAUSE_NOUNS and _cause_named(tokens, index):
        return True
    end = _explained_at(tokens, index)
    return end is not None and (_of_theirs(tokens, end) or _concluded(tokens, end))


def _name(word: str) -> bool:
    """A word that is no word the check knows, where a name would stand: "Daniel", "Ines"."""
    return word.isalpha() and len(word) >= 3 and word not in _KNOWN and word not in _NOT_NAMES and not is_condition(word)


def _said_in_general(tokens: list[str], index: int) -> bool:
    """Whether "they" or "their" here follows people in general: "carriers ...; their risk ..."."""
    return any(word in standing.GENERAL for word in tokens[max(0, index - 30):index])


def _owner_at(tokens: list[str], index: int) -> bool:
    """Whether the word here says whose: "her", "the patient's", "Ines's". "Alzheimer's disease" names a condition."""
    if not 0 <= index < len(tokens):
        return False
    token = tokens[index]
    if token in {"his", "her", "your"} or token in terms.POSSESSIVE_PERSONS - {"their"}:
        return True
    if token == "their":
        return not _said_in_general(tokens, index)
    if not token.endswith("'s") or (index + 1 < len(tokens) and tokens[index + 1] in _NAMED_AFTER):
        return False
    stem = token[:-2]
    return stem in _PEOPLE or (_name(stem) and (index == 0 or tokens[index - 1] not in _ARTICLES))


def _person_subject(tokens: list[str], end: int, *, plural: bool = False) -> bool:
    """Whether the words that end here name the person or one of theirs: "she", "the patient", "her son", "Daniel"."""
    while end > 0 and tokens[end - 1] in terms.EMPHASIS:
        end -= 1
    if end <= 0:
        return False
    head, lead = tokens[end - 1], tokens[end - 2] if end >= 2 else ""
    if head in {"she", "he", "you"}:
        return True
    if head == "they":
        return not _said_in_general(tokens, end - 1)
    if head in _PEOPLE:
        return end == 1 or lead in _DEFINITE or _owner_at(tokens, end - 2)
    # "Smokers are ..." names many; "Daniel is ..." names one.
    return not plural and _name(head) and (end == 1 or lead in _BEFORE_A_NAME)


def _figure_at(tokens: list[str], index: int) -> bool:
    """"60%", "1 in 3", "one in three", "fivefold", "3x"."""
    token = tokens[index]
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if token.endswith("fold") or (token.endswith("x") and is_number(token[:-1])):
        return True
    if is_number(token):
        return token.endswith("%") or following in _AFTER_A_FIGURE
    return token in _NUMBER_WORDS and following in {"in", "times"}


def _level_at(tokens: list[str], index: int) -> bool:
    return index < len(tokens) and (tokens[index] in _LEVELS or _figure_at(tokens, index))


def _risk_stated(tokens: list[str], index: int) -> bool:
    """Risk said of the person: "is at high risk", "has a 70% lifetime risk", "his risk of stroke is elevated"."""
    if tokens[index + 1:index + 2] and tokens[index + 1] in _RISK_IN_RESEARCH:
        return False
    # "A 50% chance of sharing each allele" is arithmetic. "A 50% chance of developing ..." is a risk.
    if tokens[index] != "risk" and not any(word in _FALLING_ILL or is_condition(word) for word in tokens[index + 1:index + 8]):
        return False
    # What leads up to the word: "at markedly raised", "a 70% lifetime".
    start = index
    while start > 0 and index - start < 6 and tokens[start - 1] not in _PHRASE_ENDS and tokens[start - 1] not in _HOLDS:
        start -= 1
    opener = tokens[start - 1] if start else ""
    if opener == "at" and start >= 2:
        # "She is at high risk", "which puts her at risk".
        before = start - 1
        if tokens[before - 1] in _PUT_AT or (tokens[before - 1] in _PEOPLE and before >= 2 and tokens[before - 2] in _DEFINITE):
            return True
        verb = before - 1
        while verb > 0 and tokens[verb] in terms.EMPHASIS:
            verb -= 1
        return tokens[verb] in _IS_AT and _person_subject(tokens, verb, plural=tokens[verb] in _PLURAL_VERBS)
    if opener in _HOLDS and any(_level_at(tokens, position) for position in range(start, index)):
        return _person_subject(tokens, start - 1, plural=opener in _PLURAL_VERBS)
    return _their_risk_is(tokens, index)


def _their_risk_is(tokens: list[str], index: int) -> bool:
    """"His risk of stroke is elevated", "her lifetime colorectal cancer risk is 60%"."""
    owner = next((position for position in range(index - 1, max(-1, index - 6), -1) if _owner_at(tokens, position)), None)
    if owner is None or any(word in _PHRASE_ENDS for word in tokens[owner + 1:index]):
        return False
    for position in range(index + 1, min(len(tokens), index + 10)):
        word = tokens[position]
        if word in terms.CLAUSE_BREAKS - {"and", "or"}:
            return False
        if word in _BE or word == "remains":
            return _level_at(tokens, skip(tokens, position + 1, _DEGREES))
    return False


def _explained_at(tokens: list[str], index: int) -> int | None:
    """Where the subject ends when the word here gives its cause or nature: "... is caused by", "... stems from"."""
    token = tokens[index]
    following = tokens[index + 1] if index + 1 < len(tokens) else ""
    if token in _COMES_FROM and following == "from":
        end = index
        while end > 0 and tokens[end - 1] in terms.EMPHASIS:
            end -= 1
        # "Her confusion stems from the vendor's wording" is about the note; "... from the CACNA1A variant" is a cause.
        return end if end and tokens[end - 1] not in _BE and _clinical_cause(tokens, index + 2) else None
    stated = (token in _CAUSED and following == "by") or (token in _DUE and following == "to") \
        or (token in _OUTCOME_OF and following == "of" and tokens[index - 1:index] in (["a"], ["the"], ["an"]))
    if not stated and token in _INHERITED:
        # "... is hereditary", "... are genetic in origin", "... is of genetic cause". "Is a genetic condition" names one.
        stated = following in {"", "in", "rather", "not", "and", "or", ","} or (
            following in _OF_ORIGIN and tokens[index - 1:index] == ["of"]
        )
    if not stated:
        return None
    verb = index - 1
    while verb > 0 and (tokens[verb] in _DEGREES or tokens[verb] in {"of", "largely", "entirely", "purely", "partly", "likely"}):
        verb -= 1
    return verb if tokens[verb] in _BE else None


def _clinical_cause(tokens: list[str], start: int) -> bool:
    """Whether a variant, a genotype or a condition is named in the words from here."""
    return any(
        is_identifier(word) or word in terms.VARIANT_WORDS or word in {"gene", "carrier", "haplotype", "diplotype"} or is_condition(word)
        for word in tokens[start:start + 6]
    )


def _of_theirs(tokens: list[str], end: int) -> bool:
    """Whether the words that end here are something of the person's health: "her hearing loss", "Ines's infertility"."""
    for start in range(end - 1, max(-1, end - 6), -1):
        word = tokens[start]
        if _owner_at(tokens, start):
            named = tokens[start + 1:end]
            # "Her GP thinks the tremor ..." has more than what is hers.
            return bool(named) and named[-1] not in _NOT_OF_HEALTH and not any(
                is_identifier(part) or part in _ARTICLES or part in standing.CLINICIANS for part in named
            )
        if word in _PHRASE_ENDS:
            return False
    return False


def _concluded(tokens: list[str], end: int) -> bool:
    """"We conclude the tremor is hereditary", "overall: the weakness is inherited": a conclusion, said as one."""
    for start in range(end - 1, max(0, end - 5), -1):
        if tokens[start] in {"the", "this"}:
            named, opening = tokens[start + 1:end], tokens[max(0, start - 6):start]
            return bool(named) and all(_name(word) for word in named) and any(word in _CONCLUDING for word in opening) \
                and not any(word in terms.UNCERTAINTY for word in opening)
        if tokens[start] in _PHRASE_ENDS:
            return False
    return False


def _cause_named(tokens: list[str], index: int) -> bool:
    """"The cause of Ines's infertility is her ...", "the reason for his cardiomyopathy is the ..."."""
    if tokens[index + 1:index + 2] not in (["of"], ["for"], ["behind"]):
        return False
    owner = next((position for position in range(index + 2, min(len(tokens), index + 5)) if _owner_at(tokens, position)), None)
    if owner is None:
        return False
    for position in range(owner + 2, min(len(tokens), owner + 7)):
        word = tokens[position]
        if word in terms.CLAUSE_BREAKS:
            return False
        if word in _BE:
            named = tokens[position + 1:position + 3]
            if tokens[position - 1] in _NOT_OF_HEALTH or not named:
                return False
            opens = named[0] in _ARTICLES or named[0] in {"his", "her", "their"} or is_identifier(named[0])
            return opens and not any(word in _LEFT_OPEN or word in terms.UNCERTAINTY for word in tokens[position + 1:position + 5])
    return False


def _foretold(tokens: list[str], index: int) -> bool:
    """"Their child will be affected", "his son will inherit the condition", "their baby will be born deaf"."""
    if not _person_subject(tokens, index):
        return False
    after = tokens[skip(tokens, index + 1, terms.EMPHASIS | terms.FUTURE_FILLERS | {"all", "each"}):][:6]
    if after[:2] in (["be", "affected"], ["be", "born"]):
        return True
    if not after or after[0] not in _COURSE | {"inherit"}:
        return False
    named = after[1:5]
    return any(word in _ILLNESS or is_condition(word) for word in named) and not any(word in _NOT_OF_HEALTH for word in named)


def _symptoms_explained(tokens: list[str], index: int) -> bool:
    """"... is a carrier with symptoms from the carrier state"."""
    following = tokens[index + 1:index + 3]
    caused = (following[:1] == ["from"] and _clinical_cause(tokens, index + 2)) \
        or following in (["due", "to"], ["caused", "by"], ["because", "of"])
    if not caused or index == 0 or tokens[index - 1] not in _WITH_SYMPTOMS:
        return False
    return any(
        tokens[verb] in _BE | terms.HAVING and _person_subject(tokens, verb) for verb in range(max(1, index - 8), index)
    )


def result_conclusion(reading: Reading) -> str | None:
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
            following[0] in terms.CONCLUSIVE or tuple(following[:2]) in terms.CONCLUSIVE_PHRASES or _of_clinical_grade(following)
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
        if _serves_the_clinic(reading, index, following):
            return "clinical_conclusion"
        if token in terms.HAVING and ("clinical", "utility") in set(zip(following[:4], following[1:5])) \
                and not any(word in terms.DIMINISHERS for word in following[:4]) and not is_guarded(clause, index, index + 1):
            return "clinical_conclusion"
    return None


def _of_clinical_grade(following: list[str]) -> bool:
    """"... is of diagnostic quality", "... is of clinical grade"."""
    return following[:1] == ["of"] and following[1:2] in (["diagnostic"], ["clinical"], ["medical"]) \
        and following[2:3] != [] and following[2] in terms.GRADES


def _serves_the_clinic(reading: Reading, index: int, following: list[str]) -> bool:
    """"... provides a clinical diagnosis", "... meets the standard of a clinical test", "... can be used for treatment decisions"."""
    clause, token = reading.clause, reading.clause[index]
    if token not in terms.SERVING or is_guarded(clause, index, index + 2):
        return False
    subject = any(word in terms.SHOWING_SUBJECTS for word in clause[max(0, index - 4):index])
    pairs = set(zip(following[:7], following[1:8]))
    if token in terms.PROVIDING:
        return subject and following[skip(following, 0, terms.DIAGNOSIS_QUALIFIERS):][:1] == ["diagnosis"]
    if token in terms.MEETING:
        return subject and bool(pairs & terms.CLINICAL_STANDARDS)
    if token not in terms.USABLE or not pairs & terms.CARE_USES or any(word in terms.ON_CONDITION for word in reading.sentence):
        return False
    # "... and can be relied on for care" carries on from the result named before it.
    said_of = clause[:index] if any(word not in terms.AUXILIARIES | terms.FINITE for word in clause[:index]) else reading.sentence
    return any(word in {"can", "is", "are"} for word in clause[max(0, index - 3):index]) \
        and any(word in terms.SHOWING_SUBJECTS for word in said_of) and not any(word in terms.CLINIC_MADE for word in said_of)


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
