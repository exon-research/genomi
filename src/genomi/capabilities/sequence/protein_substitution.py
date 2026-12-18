"""Check one protein substitution against supplied reference sequences."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .sequence import CODON_TABLE, _normalize_sequence

THREE_LETTER_RESIDUES = {
    "ALA": "A",
    "ARG": "R",
    "ASN": "N",
    "ASP": "D",
    "CYS": "C",
    "GLN": "Q",
    "GLU": "E",
    "GLY": "G",
    "HIS": "H",
    "ILE": "I",
    "LEU": "L",
    "LYS": "K",
    "MET": "M",
    "PHE": "F",
    "PRO": "P",
    "SER": "S",
    "THR": "T",
    "TRP": "W",
    "TYR": "Y",
    "VAL": "V",
    "SEC": "U",
    "PYL": "O",
    "TER": "*",
}
_RESIDUES = frozenset(THREE_LETTER_RESIDUES.values())
_SUBSTITUTION = re.compile(r"(?:p\.)?\(?([A-Za-z]{1,3}|\*)([1-9][0-9]*)([A-Za-z]{1,3}|\*)\)?")
_CODING_CHANGE = re.compile(r"(?:c\.)?([1-9][0-9]*)([ACGT])>([ACGT])", re.IGNORECASE)


def verify_protein_substitution(
    *,
    protein_sequence: str,
    substitution: str,
    coding_sequence: str | None = None,
    coding_change: str | None = None,
) -> dict[str, Any]:
    protein = _normalize_protein(protein_sequence)
    reference_residue, position, alternate_residue = _parse_substitution(substitution)
    if bool(coding_sequence) != bool(coding_change):
        raise ValueError("coding_sequence and coding_change must be supplied together")

    observed = protein[position - 1] if position <= len(protein) else None
    reference_matches = observed == reference_residue
    verification: dict[str, Any] = {
        "position": position,
        "reference_residue": reference_residue,
        "alternate_residue": alternate_residue,
        "observed_residue": observed,
        "position_in_sequence": observed is not None,
        "reference_residue_matches": reference_matches,
        "reference_sequence_sha256": _sha256(protein),
    }
    if reference_matches and alternate_residue != "*":
        verification["alternate_sequence_sha256"] = _sha256(
            protein[: position - 1] + alternate_residue + protein[position:]
        )
    checks = [reference_matches]
    result: dict[str, Any] = {
        "operation": "verify_protein_substitution",
        "status": "completed",
        "query": {
            "substitution": f"{reference_residue}{position}{alternate_residue}",
            "protein_length": len(protein),
        },
        "verification": verification,
    }
    if coding_sequence and coding_change:
        coding_check = _coding_check(
            _normalize_sequence(coding_sequence),
            coding_change,
            protein=protein,
            position=position,
            reference_residue=reference_residue,
            alternate_residue=alternate_residue,
        )
        result["query"]["coding_change"] = coding_check.pop("coding_change")
        result["coding_check"] = coding_check
        checks.extend(
            coding_check[key]
            for key in (
                "coding_sequence_translates_to_protein",
                "reference_base_matches",
                "codon_position_matches",
                "encodes_substitution",
            )
        )
    result["verified"] = all(checks)
    result["notes"] = [
        "Compares the supplied sequences only; the reference source and version are the caller's to record.",
        "Uses the standard nuclear genetic code.",
    ]
    return result


def _coding_check(
    coding: str,
    coding_change: str,
    *,
    protein: str,
    position: int,
    reference_residue: str,
    alternate_residue: str,
) -> dict[str, Any]:
    match = _CODING_CHANGE.fullmatch(str(coding_change or "").strip())
    if not match:
        raise ValueError("coding_change must be a single-base substitution such as c.524G>A")
    base_position = int(match.group(1))
    reference_base, alternate_base = match.group(2).upper(), match.group(3).upper()
    if base_position > len(coding):
        raise ValueError("coding_change position exceeds the coding sequence")
    codon_number = (base_position - 1) // 3 + 1
    codon_start = (codon_number - 1) * 3
    reference_codon = coding[codon_start : codon_start + 3]
    offset = base_position - 1 - codon_start
    alternate_codon = reference_codon[:offset] + alternate_base + reference_codon[offset + 1 :]
    translated = "".join(
        CODON_TABLE.get(coding[index : index + 3], "X") for index in range(0, len(coding) - 2, 3)
    )
    reference_translation = CODON_TABLE.get(reference_codon, "X")
    alternate_translation = CODON_TABLE.get(alternate_codon, "X")
    return {
        "coding_change": f"c.{base_position}{reference_base}>{alternate_base}",
        "coding_sequence_translates_to_protein": translated.rstrip("*") == protein,
        "observed_base": coding[base_position - 1],
        "reference_base_matches": coding[base_position - 1] == reference_base,
        "codon_number": codon_number,
        "codon_position_matches": codon_number == position,
        "reference_codon": reference_codon,
        "alternate_codon": alternate_codon,
        "reference_codon_residue": reference_translation,
        "alternate_codon_residue": alternate_translation,
        "encodes_substitution": (
            reference_translation == reference_residue and alternate_translation == alternate_residue
        ),
    }


def _normalize_protein(sequence: str) -> str:
    normalized = "".join(residue for residue in str(sequence or "").upper() if not residue.isspace()).rstrip("*")
    if not normalized:
        raise ValueError("protein_sequence is required")
    invalid = sorted(set(normalized) - (_RESIDUES - {"*"}))
    if invalid:
        raise ValueError("protein_sequence contains unsupported residues: " + ", ".join(invalid))
    return normalized


def _parse_substitution(substitution: str) -> tuple[str, int, str]:
    match = _SUBSTITUTION.fullmatch(str(substitution or "").strip())
    if not match:
        raise ValueError("substitution must look like R175H or p.Arg175His")
    reference, alternate = _residue(match.group(1)), _residue(match.group(3))
    if reference == "*" or reference == alternate:
        raise ValueError("substitution must replace one residue with a different residue or a stop")
    return reference, int(match.group(2)), alternate


def _residue(token: str) -> str:
    upper = token.upper()
    residue = upper if len(upper) == 1 else THREE_LETTER_RESIDUES.get(upper)
    if residue not in _RESIDUES:
        raise ValueError(f"unsupported residue: {token}")
    return residue


def _sha256(sequence: str) -> str:
    return hashlib.sha256(sequence.encode("ascii")).hexdigest()
