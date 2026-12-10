"""Trait wording shared by public sources that name the same trait differently.

A lab report says "LDL cholesterol", GWAS Catalog says "low density lipoprotein
cholesterol levels", and Open Targets says "low density lipoprotein cholesterol
measurement". These helpers compare trait names on their meaningful words so a
source's entry for the asked trait is told apart from a narrower entry that
merely contains the same words.
"""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_LOW_INFORMATION_TRAIT_TOKENS = {
    "and",
    "association",
    "disease",
    "disorder",
    "for",
    "of",
    "response",
    "serum",
    "trait",
}
_TRAIT_TOKEN_ALIASES = {
    "concentration": "level",
    "concentrations": "level",
    "level": "level",
    "levels": "level",
    "measurement": "level",
    "measurements": "level",
}
# Sources spell the lipoprotein classes both ways ("small LDL", "low density
# lipoprotein cholesterol levels"); trait words are compared on the short form.
_TRAIT_PHRASE_ALIASES = {
    ("very", "low", "density", "lipoprotein"): "vldl",
    ("intermediate", "density", "lipoprotein"): "idl",
    ("low", "density", "lipoprotein"): "ldl",
    ("high", "density", "lipoprotein"): "hdl",
}
_SPELLED_OUT = {short: " ".join(phrase) for phrase, short in _TRAIT_PHRASE_ALIASES.items()}


def trait_tokens(value: str) -> list[str]:
    """The meaningful words of a trait name, with spelled-out forms on their short form."""

    words = _TOKEN_RE.findall(str(value or "").casefold())
    merged: list[str] = []
    index = 0
    while index < len(words):
        phrase = next(
            (phrase for phrase in _TRAIT_PHRASE_ALIASES if tuple(words[index : index + len(phrase)]) == phrase), None
        )
        merged.append(_TRAIT_PHRASE_ALIASES[phrase] if phrase else words[index])
        index += len(phrase) if phrase else 1
    meaningful: list[str] = []
    for word in merged:
        token = _TRAIT_TOKEN_ALIASES.get(word, word)
        if len(token) <= 1 or token.isnumeric() or token in _LOW_INFORMATION_TRAIT_TOKENS:
            continue
        if token.startswith("hydroxy") and len(token) > len("hydroxy") + 2:
            meaningful.extend(["hydroxy", token[len("hydroxy") :]])
        else:
            meaningful.append(token)
    return meaningful


def names_same_trait(query: str, trait: str) -> bool:
    """Whether ``trait`` names the queried trait and nothing beyond it.

    A trait that adds further words ("free cholesterol in small LDL" for "LDL
    cholesterol") is a different, narrower measurement.
    """

    query_tokens = set(trait_tokens(query))
    named_tokens = set(trait_tokens(trait))
    return bool(query_tokens) and query_tokens <= named_tokens and named_tokens - query_tokens <= {"level"}


def spelled_out_trait(query: str) -> str | None:
    """The query with short lipoprotein forms spelled out, or None when it has none."""

    words = str(query or "").split()
    spelled = [_SPELLED_OUT.get(word.casefold(), word) for word in words]
    return " ".join(spelled) if spelled != words else None
