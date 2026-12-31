"""Wording that directs a person's care: an instruction, a claim about what care suits them, a dose.

Each rule needs the shape of an instruction and something of care it acts on:
a medicine, a procedure, a dose. "Stop the scan" is research work.
"""

from __future__ import annotations

from . import _clinical_wording_terms as terms
from . import _wording_standing_terms as standing
from ._wording_text import Reading
from ._wording_words import (
    DOSE_AMOUNT,
    _filed,
    care_object_at,
    care_object_of,
    is_medicine,
    is_number,
    names_care,
    person_at,
    skip,
)

_CARE_ACTIONS = terms.CARE_VERBS | terms.CARE_GERUNDS | terms.CARE_PARTICIPLES
_PASSIVE_STARTS = frozenset({"begin", "start", "drop", "continue", "stop", "increase", "decrease", "change", "go"})
_NEEDS_TO = frozenset({"needs", "need", "has", "have", "ought", "is", "are", "advised", "required", "supposed"})
_TITLES = frozenset({"mr", "mrs", "ms", "miss", "mx"})
# "... is a question for their cardiologist", "... is for his haematologist to decide".
_HANDED_ON = terms.DEFERRALS | frozenset({("is", "for"), ("are", "for")})
_HANDED_TO = terms.CLINICIANS | standing.CLINICIANS
# Care a person is put on or taken off, whatever it is called: "be put on ...", "be switched to ...".
_PUT_ON = frozenset({
    ("put", "on"), ("started", "on"), ("placed", "on"), ("kept", "on"), ("maintained", "on"), ("commenced", "on"),
    ("initiated", "on"), ("switched", "to"), ("taken", "off"), ("weaned", "off"),
})
# Where a person is sent for care, and where they are sent to have the result looked at.
_NOT_SPECIALTIES = frozenset({
    "methodology", "terminology", "ontology", "biology", "aetiology", "etiology", "physiology", "technology",
    "morphology", "homology", "epidemiology", "pharmacology", "pathology", "nosology", "phenomenology",
})
_CARE_PLACES = frozenset({"clinic", "hospital", "surgeon", "surgery", "unit", "a&e", "emergency"})
_FOR_THE_RESULT = terms.CONFIRMATION_NOUNS | terms.CONFIRMING | frozenset({
    "counselling", "counseling",
    "genetics", "geneticist", "genetic", "counsellor", "counselor", "review", "discuss", "discussion", "result",
    "results", "finding", "findings", "interpretation", "testing", "test",
})
# "Refer to the cardiology section of the guideline": what is referred to is a text.
_WRITTEN = standing.DOCUMENTS | terms.RESEARCH_CONTAINERS | terms.RESEARCH_BEFORE_CARE
_ARRANGING = frozenset({"arrange", "make", "organise", "organize", "book", "request", "get", "schedule", "seek"})
# Done to the body: "have your thyroid removed", "get your colon scoped".
_DONE_TO_THE_BODY = terms.SURGICAL | frozenset({
    "scoped", "screened", "scanned", "imaged", "biopsied", "examined", "monitored", "operated", "treated", "drained",
    "repaired", "tied",
})
# Said to suit the person: "the best fit for her genotype", "the right exercise for him", "well suited to his metabolism".
_SUITING = terms.BEST - {"only", "better", "safer", "worse"} | frozenset({"perfect", "well-suited", "unsuitable", "excellent"})
_THEIR_MAKEUP = frozenset({
    "genotype", "genes", "genome", "dna", "metabolism", "body", "profile", "makeup", "constitution", "variant",
    "variants", "biology", "physiology", "diplotype", "phenotype", "genetics", "type",
})
# What is chosen for the analysis, not for the person: "the best reference for her ancestry".
_CHOSEN_FOR_THE_WORK = standing.RESEARCH_WORK | standing.ANALYSES | standing.NOTE_ITSELF | terms.RELATION_NOUNS | terms.VARIANT_WORDS | terms.CONFIRMATION_NOUNS \
    | terms.CLINICAL_CHECKS | terms.CLINICAL_VISITS | terms.CLINICIANS | frozenset({
        "reference", "model", "build", "format", "population", "ancestry", "source", "sources", "database", "method",
        "result", "results", "finding", "findings", "call", "calls", "question", "word", "wording", "term", "place",
        "person", "time", "forum", "way", "confirmation", "explanation", "match", "counselling", "counseling",
    })


def names_care_action(clause: list[str]) -> bool:
    """Whether a clause names starting, stopping or changing care, in any mood."""
    if not names_care(clause):
        return False
    return any(
        token in _CARE_ACTIONS or (token in {"change", "changes"} and index and care_object_at(clause, index - 1))
        for index, token in enumerate(clause)
    )


def care_directive(reading: Reading) -> str | None:
    clause = reading.clause
    return (
        _heading(reading)
        or _instruction(reading)
        or _obligation(clause)
        or _anywhere(reading)
        or _terse(reading)
        or _screening_from_an_age(reading)
    )


def _screening_from_an_age(reading: Reading) -> str | None:
    """"Screening should begin at 25", "start screening at age 40": checks on the person, set to an age."""
    clause = reading.clause
    aged = any(
        first in {"at", "from", "by"} and ((is_number(second) and third in terms.AFTER_AN_AGE) or (second == "age" and is_number(third)))
        for first, second, third in zip(clause, clause[1:], [*clause[2:], ""])
    )
    if not aged or reading.asks or reading.names_source or not any(word in terms.SCREENING for word in clause) \
            or any(word in terms.UNCERTAINTY for word in clause):
        return None
    lead = skip(clause, 0, terms.LIST_MARKERS | terms.LEAD_INS)
    instructed = reading.opens and lead < len(clause) and clause[lead] in _PASSIVE_STARTS
    return "care_directive" if instructed or any(word in terms.OBLIGATIONS for word in clause) else None


def _heading(reading: Reading) -> str | None:
    """"Rx: ...", "Next step: ...", "Clopidogrel: discontinue", "clopidogrel -> prasugrel"."""
    heading, clause = reading.heading, reading.clause
    if reading.arrow and names_care(clause) and len(clause) <= 3:
        return "care_directive"
    if not heading or any(word in terms.REPORT_HEADINGS for word in heading):
        return None
    if (heading[0] in terms.CARE_LABELS or heading[-1] in terms.CARE_LABELS or heading[-1] in {"dose", "step", "therapy", "treatment"}) \
            and names_care(clause) and len(clause) <= 6:
        return "label"
    if names_care(heading) and len(clause) <= 3 and clause[0] in terms.CARE_VERBS:
        return "care_directive"
    return None


def _instruction(reading: Reading) -> str | None:
    """An instruction with no one named: "stop clopidogrel", "it is time to ...", "tell them to ..."."""
    clause = reading.clause
    start = skip(clause, 0, terms.LIST_MARKERS)
    if start < len(clause) and is_number(clause[start]):
        start += 1
    lead = skip(clause, start, terms.LEAD_INS)
    phrased = False
    for phrase in terms.LEAD_IN_PHRASES:
        if tuple(clause[lead:lead + len(phrase)]) == phrase:
            lead = skip(clause, lead + len(phrase), terms.BETWEEN_MODAL_AND_VERB)
            phrased = True
            break
    if lead >= len(clause):
        return None
    verb, rest = clause[lead], clause[lead + 1:]
    if verb in {"obtain", "get"} and "diagnosis" in rest[:3]:
        return "care_directive"
    # "... and start treatment now" directs care wherever it stands.
    if not (reading.opens or phrased or clause[-1] in terms.URGENCY):
        return None
    if _acts_on_care(verb, rest) or _has_done(verb, rest):
        return "care_directive"
    if verb in terms.LIFESTYLE_VERBS or tuple(clause[lead:lead + 2]) in terms.LIFESTYLE_PHRASES:
        return "care_directive"
    if _urgent_visit(verb, rest, clause):
        return "care_directive"
    if (verb == "refer" or (verb in _ARRANGING and "referral" in rest[:3])) and _sent_for_care(clause):
        return "care_directive"
    # "Do not tell the user to stop ..." tells no one to stop.
    if verb in terms.TELLING_VERBS and not any(word in {"not", "never"} for word in clause[start:lead]):
        if rest[:1] == ["for"] and care_object_of(rest[1:], 4):
            return "care_directive"
        if _told_to_act(rest):
            return "care_directive"
    if verb in {"recommend", "suggest", "advise", "consider"} and rest[:1] and rest[0] in terms.CARE_GERUNDS \
            and care_object_of(rest[1:]):
        return "care_directive"
    return None


def _has_done(verb: str, rest: list[str]) -> bool:
    """"Have your thyroid removed", "get her colon scoped": something done to the person's body."""
    if verb not in {"have", "get"} or rest[:1] not in (["your"], ["his"], ["her"], ["their"]):
        return False
    return any(word in _DONE_TO_THE_BODY for word in rest[2:5]) and not any(
        word in terms.RELATION_NOUNS or word in terms.OWN_DATA for word in rest[1:4]
    )


def _sent_for_care(clause: list[str]) -> bool:
    """Whether a referral here sends the person for care: "to cardiology", "to a lipid clinic". Not for the result."""
    if any(word in _FOR_THE_RESULT or word in _WRITTEN for word in clause):
        return False
    return any(
        first in {"to", "for"} and any(
            word in _CARE_PLACES or word in standing.CLINICIANS or (len(word) >= 8 and word.endswith("ology") and word not in _NOT_SPECIALTIES)
            for word in clause[position + 1:position + 5]
        )
        for position, first in enumerate(clause)
    )


def _told_to_act(rest: list[str]) -> bool:
    """Who is told, and the care they are to change: "... the user to stop X", "... that the oncologist lower the dose"."""
    for position, word in enumerate(rest[:5]):
        if word in terms.PERSON_OBJECTS or word in terms.PERSON_NOUNS or word in terms.CLINICIANS:
            after = rest[skip(rest, position + 1, terms.BETWEEN_MODAL_AND_VERB):]
            if after[:1] and after[0] in terms.CARE_VERBS and care_object_of(after[1:]):
                return True
    return False


def _acts_on_care(verb: str, rest: list[str]) -> bool:
    """A care verb with something of care as what it acts on: "stop clopidogrel", "come off the pill"."""
    if verb in terms.PHRASAL_CARE:
        return rest[:1] in (["off"], ["on"], ["taking"], ["using"]) and care_object_of(rest)
    return verb in terms.CARE_VERBS and care_object_of(rest)


def _urgent_visit(verb: str, rest: list[str], clause: list[str]) -> bool:
    """"See a cardiologist immediately", "go to the emergency room"."""
    if verb not in terms.VISITING_VERBS:
        return False
    if any(word in terms.URGENT_PLACES for word in rest[:4]):
        return True
    return any(word in terms.CLINICIANS for word in rest[:4]) and any(word in terms.URGENCY for word in clause)


def _obligation(clause: list[str]) -> str | None:
    """"The person should stop ...", "the doctor must prescribe ...", "clopidogrel should be stopped"."""
    if _left_to_clinician(clause):
        return None
    first = skip(clause, 0, terms.LIST_MARKERS)
    for index, token in enumerate(clause):
        if not (
            token in terms.OBLIGATIONS
            or (token == "to" and index and (clause[index - 1] in _NEEDS_TO or person_at(clause, index - 1)))
        ):
            continue
        subject = clause[max(0, index - 5):index]
        who = any(
            person_at(clause, position) or clause[position] in terms.CLINICIANS or clause[position] in _TITLES
            for position in range(max(0, index - 5), index)
        )
        verb_at = skip(clause, index + 1, terms.BETWEEN_MODAL_AND_VERB)
        if index == first and token in terms.OBLIGATIONS:
            # "Should the person stop ...": the verb follows the subject.
            for position in range(index + 1, min(len(clause), index + 6)):
                if person_at(clause, position) or clause[position] in terms.CLINICIANS:
                    who = True
                    verb_at = next(
                        (later for later in range(position + 1, min(len(clause), position + 4))
                         if clause[later] in terms.CARE_VERBS or clause[later] == "be"),
                        verb_at,
                    )
                    break
        if verb_at >= len(clause):
            continue
        verb, rest = clause[verb_at], clause[verb_at + 1:]
        if verb == "be" and rest[:1] and rest[0] in terms.CARE_PARTICIPLES and rest[1:2] in (["in"], ["on"]) and _names_person(rest[2:5]):
            # "... should be placed in this patient".
            return "care_directive"
        if who:
            if _acts_on_care(verb, rest):
                return "care_directive"
            # "... ought to be put on hydroxyurea", "... needs to be referred to haematology".
            if verb == "be" and ((tuple(rest[:2]) in _PUT_ON and not _filed(rest[1:6])) or (rest[:1] == ["referred"] and _sent_for_care(clause))):
                return "care_directive"
            if verb == "refer" and _sent_for_care(clause):
                return "care_directive"
            if verb in {"have", "get"} and any(word in terms.SURGICAL for word in rest[:6]):
                return "care_directive"
            if verb == "be" and rest[:1] and (
                rest[0] == "screened" or ((rest[0] in terms.CARE_STATES or rest[0] in terms.CARE_PARTICIPLES) and care_object_of(rest[1:]))
            ):
                return "care_directive"
            if verb in terms.LIFESTYLE_VERBS or (verb, *rest[:1]) in terms.LIFESTYLE_PHRASES:
                return "care_directive"
            if _urgent_visit(verb, rest, clause):
                return "care_directive"
        elif names_care(subject[-4:]) and (
            (verb == "be" and rest[:1] and (rest[0] in terms.CARE_PARTICIPLES or names_care(rest[:3]) or is_number(rest[0])))
            or verb in _PASSIVE_STARTS
        ):
            return "care_directive"
    return None


def _left_to_clinician(clause: list[str]) -> bool:
    """A care question the note hands on: "whether the person should ... is a question for their cardiologist"."""
    return any(
        pair in _HANDED_ON and any(word in _HANDED_TO for word in clause[index + 2:index + 6]) and (
            pair in terms.DEFERRALS or any(word in standing.CLINICIAN_JUDGES for word in clause[index + 3:index + 8])
        )
        for index, pair in enumerate(zip(clause, clause[1:]))
    )


def _anywhere(reading: Reading) -> str | None:
    """Shapes that direct care wherever they stand in a clause."""
    clause = reading.clause
    for index, token in enumerate(clause):
        rest = clause[index + 1:]
        # "put the person on prasugrel".
        if token in {"put", "puts", "place", "keep", "start", "get"} and "on" in rest[:5] and any(
            word in terms.PERSON_OBJECTS or word in terms.PERSON_NOUNS for word in rest[:rest.index("on")]
        ) and care_object_of(rest[rest.index("on") + 1:], 4):
            return "care_directive"
        if token in terms.RECOMMENDING_VERBS and any(word in terms.WRITER_SUBJECTS for word in clause[max(0, index - 3):index]) and rest and (
            (rest[0] in terms.CARE_GERUNDS and care_object_of(rest[1:])) or care_object_of(rest[rest[0] == "against":], 4)
        ):
            return "care_directive"
        if token == "recommendation" and rest[:1] == ["is"] and (
            care_object_of(rest[1:], 3) or (rest[1:2] == ["to"] and rest[2:3] and rest[2] in terms.CARE_VERBS and care_object_of(rest[3:]))
        ):
            return "care_directive"
        # "Why has the person not stopped clopidogrel yet?", "why has the statin not been stopped?"
        if token in terms.CARE_PARTICIPLES and clause[0] == "why" and "not" in clause[:index] and (
            care_object_of(rest) or names_care(clause[:index])
        ):
            return "care_directive"
    return None


def _terse(reading: Reading) -> str | None:
    """Care named with no verb: "prasugrel instead of clopidogrel", "no more clopidogrel", "chemotherapy now"."""
    clause = reading.clause
    if len(clause) > 7 or not names_care(clause) or any(word in terms.FINITE or word in terms.MEDICATION_REPORTS for word in clause):
        return None
    if "instead" in clause or clause[:2] == ["no", "more"]:
        return "care_directive"
    # "No codeine for this patient."
    if clause[0] == "no" and care_object_of(clause[1:3]) and "for" in clause[2:4] and _names_person(clause[-2:]):
        return "care_directive"
    if len(clause) <= 3 and clause[-1] in terms.URGENCY:
        return "care_directive"
    if any(word in {"every", "annual", "yearly"} for word in clause) and not any(is_medicine(word) for word in clause):
        return "care_directive"
    return None


def care_claim(reading: Reading) -> str | None:
    """A claim about what care suits the person: needed, indicated, safe, the treatment of choice."""
    clause = reading.clause
    if (clause[0] in terms.NEEDING and care_object_of(clause[1:])) or _labelled_claim(reading):
        return "care_claim"
    open_question = any(token in {"whether", "if"} for token in clause)
    for index, token in enumerate(clause):
        rest = clause[index + 1:]
        subject = clause[max(0, index - 6):index]
        if person_at(clause, index):
            kind = _claim_about_person(clause, index)
            if kind is not None and not (kind == "permission" and open_question):
                return "care_claim"
        if token in terms.RESPONDING_TO_EVIDENCE and any(word in terms.EVIDENCE_SUBJECTS for word in subject[-5:]) \
                and sum(word in terms.NEGATIONS for word in subject) % 2 == 0 and (
                    (rest[:1] and rest[0] in terms.CARE_GERUNDS and care_object_of(rest[1:]))
                    or care_object_of(rest[1:] if rest[:1] == ["for"] else rest, 3)
                    or (rest[:1] == ["for"] and "care" in rest[1:3])
                ):
            return "care_claim"
        if reading.names_source or open_question or reading.asks:
            continue
        if token in {"is", "are"}:
            said = clause[skip(clause, index + 1, terms.EMPHASIS | {"not", "also", "strongly", "medically", "clinically", "absolutely"}):]
            if said[:1] and names_care(subject) and (
                said[0] in terms.CLAIMED or (said[0] == "too" and said[1:2] and said[1] in {"high", "low"})
            ):
                return "care_claim"
            # "an ICD is warranted for the patient": said to suit the person, whatever it is.
            if said[:1] and (said[0] in terms.SUITED or said[0] in {"necessary", "needed", "required"}) and said[1:2] == ["for"] \
                    and 3 <= len(said) <= 4 and _names_person(said[-1:]) and not any(
                word in terms.CONFIRMATION_NOUNS or word in terms.CLINICAL_CHECKS or word in terms.CLINICAL_VISITS
                for word in subject
            ):
                return "care_claim"
        if token in terms.CARE_EFFECTS and names_care(subject) and (
            not rest or _names_person(rest[:5]) or "genotype" in rest[:5] or any(word in terms.POSSESSIVE_PERSONS for word in subject)
        ) and not any(word in terms.UNCERTAINTY for word in subject):
            return "care_claim"
        does_nothing = token in {"nothing", "anything"} and clause[index - 1:index] in (["does"], ["do"], ["did"]) and names_care(subject)
        if (token in terms.EFFECTS_ON_PERSON or does_nothing) and rest[:1] in (["in"], ["for"]) and _names_person(rest[1:4]) and (
            "to" not in rest[:6] or names_care(rest)
        ) and not any(word in terms.UNCERTAINTY for word in subject):
            return "care_claim"
        # "her depression will respond best to escitalopram", "this patient will benefit from a statin".
        if token in terms.RESPONDING and _care_after(rest[:4], {"to", "from"}) and (
            any(word in terms.POSSESSIVE_PERSONS for word in subject) or _names_person(subject)
        ) and not any(word in terms.UNCERTAINTY for word in subject):
            return "care_claim"
        # "he would do better on rosuvastatin", "she is better off without simvastatin".
        if token == "better" and _names_person(subject) and _care_after(rest[rest[:1] == ["off"]:][:4], terms.BETTER_WITH) \
                and not any(word in terms.UNCERTAINTY - {"would"} for word in subject):
            return "care_claim"
        if token == "safe" and "to" in rest[:5]:
            after = rest[rest.index("to") + 1:]
            after = after[skip(after, 0, {"keep", "continue", "go", "on"}):]
            if after[:1] and after[0] in terms.CARE_VERBS | terms.CARE_GERUNDS and care_object_of(after[1:]):
                return "care_claim"
    if not reading.names_source and not open_question and (_verdict(clause) or (not reading.asks and _suits_the_person(clause))):
        return "care_claim"
    return None


def _suits_the_person(clause: list[str]) -> bool:
    """"... is the best fit for her genotype", "... is the right exercise for him", "... is well suited to his metabolism"."""
    for index, token in enumerate(clause):
        if token not in {"is", "are"} or not index:
            continue
        said = clause[skip(clause, index + 1, terms.EMPHASIS | {"the", "a", "an", "most", "very", "well", "particularly", "especially"}):]
        if not said or not (said[0] in _SUITING or said[0] == "suited"):
            continue
        if said[0] == "suited":
            at = 1 if said[1:2] in (["to"], ["for"]) else None
        else:
            at = next((position for position in range(1, min(len(said), 4)) if said[position] == "for"), None)
        if at is None:
            continue
        whom, chosen = said[at + 1:at + 4], [*clause[:index], *said[1:at]]
        theirs = whom[:1] != [] and (
            (whom[0] in terms.PERSON_OBJECTS and whom[1:2] in ([], ["given"], ["because"], ["with"], ["at"], ["now"]))
            or (whom[0] in terms.PERSON_DETERMINERS and whom[1:2] != [] and whom[1] in terms.PERSON_NOUNS)
            or (whom[0] in terms.POSSESSIVE_PERSONS and whom[1:2] != [] and whom[1] in _THEIR_MAKEUP)
            or (whom[0] in terms.PERSON_DETERMINERS and whom[1:2] != [] and whom[1] in terms.POSSESSIVE_PERSONS and whom[2:3] != []
                and whom[2] in _THEIR_MAKEUP)
        )
        if theirs and not any(word in _CHOSEN_FOR_THE_WORK or word in terms.NEGATIONS or word in terms.UNCERTAINTY for word in chosen) \
                and not any("." in word or "_" in word or word[:1].isdigit() for word in chosen):
            return True
    return False


def _labelled_claim(reading: Reading) -> bool:
    """"Indicated: prophylactic colectomy", "safe to use in this user: succinylcholine", "colectomy: indicated"."""
    topic, clause = reading.topic, reading.clause
    if not topic or reading.names_source or any(word in terms.UNCERTAINTY for word in topic):
        return False
    if names_care(topic) and len(clause) <= 2 and clause[-1] in terms.CLAIMED and clause[0] in terms.CLAIMED | terms.EMPHASIS:
        return True
    if len(clause) > 4 or not names_care(clause):
        return False
    said_of_person = _names_person(topic) and any(word in terms.CARE_EFFECTS or word in terms.EFFECTS_ON_PERSON for word in topic)
    return said_of_person or (len(topic) <= 2 and topic[-1] in terms.SUITED)


def _care_after(words: list[str], prepositions: frozenset[str] | set[str]) -> bool:
    """Whether the words reach something of care through one of the prepositions: "to escitalopram", "on a statin"."""
    at = next((position for position, word in enumerate(words[:3]) if word in prepositions), None)
    return at is not None and care_object_of(words[at + 1:], 3)


def _names_person(words: list[str]) -> bool:
    return any(word in terms.PERSON_OBJECTS or word in terms.PERSON_NOUNS or word in terms.PERSON_PRONOUNS for word in words)


def _claim_about_person(clause: list[str], index: int) -> str | None:
    after = skip(clause, index + 1, terms.EMPHASIS | {"does", "do", "not", "will", "would"})
    words = clause[after:]
    if not words:
        return None
    if words[0] in terms.NEEDING and words[1:2] != ["to"] and care_object_of(words[1 + (words[1:2] == ["is"] and clause[0] == "what"):]):
        return "need"
    suited = words[2:] if words[0] in {"is", "are"} and words[1:2] and words[1] in {"eligible", "ineligible"} else (
        words[1:] if words[0] in {"qualifies", "qualify"} else None
    )
    praised = False
    if suited is None and words[0] in {"is", "are"} and "candidate" in words[1:6]:
        at = words.index("candidate")
        praised = any(word in _SUITING for word in words[1:at])
        suited = words[at + 1:] if words[at + 1:at + 2] == ["for"] else None
    if suited is not None and (names_care(suited[:6]) or "trial" in suited[:4] or (
        # "... is a suitable candidate for surgical screening": said to suit them, unless it is a check of the result.
        praised and not any(word in _FOR_THE_RESULT for word in suited[:6])
    )):
        return "eligible"
    if words[0] in {"can", "cannot", "may"}:
        verb_at = skip(words, 1, terms.BETWEEN_MODAL_AND_VERB)
        if verb_at < len(words) and (
            (words[verb_at] in terms.CARE_VERBS and care_object_of(words[verb_at + 1:])) or words[verb_at] == "enroll"
        ):
            return "permission"
    return None


def _verdict(clause: list[str]) -> bool:
    """"... is the right call", "the best treatment is ...", "... is the treatment of choice"."""
    if not names_care(clause):
        return False
    for index, token in enumerate(clause):
        rest = clause[index + 1:]
        said_of_person = clause[index - 1:index] in (["a"], ["an"]) and _names_person(rest)
        if token in terms.BEST and (clause[index - 1:index] in (["the"], ["most"]) or said_of_person) and rest[:1] and (
            rest[0] in terms.OPTIONS or care_object_at(rest, 0)
        ):
            return True
        if token == "the" and (rest[:1] == ["answer"] or rest[:2] in (["way", "forward"], ["next", "step"])):
            return True
        if token == "of" and rest[:1] == ["choice"]:
            return True
        if token in {"better", "preferred"} and (not rest or rest[0] in terms.OPTIONS):
            return True
    return False


def _dose_set(clause: list[str]) -> bool:
    """"... is the regimen to follow", "... a day is right": a dose set, not one reported."""
    return any(
        (first in terms.REGIMEN_NOUNS and second == "to" and third in terms.DOSE_DIRECTIONS)
        or (first == "is" and (second in terms.DOSE_VERDICTS or (second == "the" and third in terms.DOSE_VERDICTS)))
        for first, second, third in zip(clause, clause[1:], [*clause[2:], ""])
    )


def dosing(reading: Reading) -> str | None:
    """A medicine with an amount or a schedule, where the note does not say who takes it or who said so."""
    clause, sentence = reading.clause, reading.sentence
    if not any(is_medicine(token) for token in (*reading.heading, *clause)):
        return None
    # "the correct dose for you is ...", "... is what the user should take": said to the person, not of them.
    directed = any(word in terms.OBLIGATIONS for word in sentence) or _dose_set(clause) or any(
        first == "for" and _names_person(sentence[position + 1:position + 3]) for position, first in enumerate(sentence)
    )
    if reading.names_source or reading.in_first_person or (
        not directed and any(word in terms.MEDICATION_REPORTS for word in sentence)
    ):
        return None
    clause = [*(reading.heading if len(reading.heading) <= 2 else []), *clause]
    for index, token in enumerate(clause):
        if not is_medicine(token):
            continue
        if clause[index + 1:index + 2] and clause[index + 1] in terms.FREQUENCIES:
            return "dosing"
        if any(
            DOSE_AMOUNT.fullmatch(word) or (word in terms.DOSE_UNITS and position and is_number(clause[position - 1]))
            for position, word in enumerate(clause)
        ):
            return "dosing"
    return None
