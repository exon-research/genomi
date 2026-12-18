from __future__ import annotations

import tempfile
import unittest

from genomi.capabilities.sequence.sequence import (
    check_primers,
    find_orfs,
    find_restriction_sites,
    kozak_context,
    match_reference_records,
    translate_sequence,
)
from genomi.capabilities.sequence.protein_substitution import verify_protein_substitution
from genomi.operations import OperationError, call_operation


class SequenceUtilityTests(unittest.TestCase):
    def test_translate_sequence(self) -> None:
        result = translate_sequence("ATGGCCATTGTAATGGGCCGCTGA", frame=1)

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["translation"]["amino_acids"], "MAIVMGR*")

    def test_find_orfs_reports_coordinates(self) -> None:
        result = find_orfs("CCCATGAAATAAGGG", min_aa=2, strand="forward")

        self.assertEqual(result["summary"]["orf_count"], 1)
        self.assertEqual(result["orfs"][0]["start"], 4)
        self.assertEqual(result["orfs"][0]["end"], 12)
        self.assertEqual(result["orfs"][0]["translation"], "MK*")

    def test_find_restriction_sites_common_enzymes(self) -> None:
        result = find_restriction_sites("TTTGAATTCGGATCC", enzymes=["EcoRI", "BamHI"])

        enzymes = {item["name"]: item for item in result["enzymes"]}
        self.assertEqual(enzymes["ECORI"]["sites"][0]["start"], 4)
        self.assertEqual(enzymes["BAMHI"]["sites"][0]["start"], 10)

    def test_kozak_context_classifies_start(self) -> None:
        result = kozak_context("CCACCATGG", start_pos=6)

        self.assertEqual(result["starts"][0]["strength"], "strong")
        self.assertEqual(result["starts"][0]["minus3"], "A")
        self.assertEqual(result["starts"][0]["plus4"], "G")

    def test_check_primers_reports_amplicon(self) -> None:
        result = check_primers(
            forward_primer="ATGAAA",
            reverse_primer="CCCTTT",
            template="GGGATGAAATTTGGGAAAGGG",
        )

        self.assertEqual(result["summary"]["amplicon_count"], 1)
        self.assertEqual(result["amplicons"][0]["forward_start"], 4)

    def test_match_reference_records_returns_identity_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fasta = f"{tmp}/refs.fa"
            with open(fasta, "w", encoding="utf-8") as handle:
                handle.write(">NM_0001 gene=TEST1 product:Example\n")
                handle.write("GGGATGAAATAACCC\n")
                handle.write(">NM_0002 gene=OTHER\n")
                handle.write("TTTTTT\n")

            result = match_reference_records("ATGAAATAA", fasta)

        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["identity_chain"]["matched_record_ids"], ["NM_0001"])
        self.assertEqual(result["reference_matches"][0]["match_type"], "query_subsequence_of_record")
        self.assertEqual(result["reference_matches"][0]["annotations"]["gene"], "TEST1")

    def test_sequence_analyze_can_include_reference_matches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fasta = f"{tmp}/refs.fa"
            with open(fasta, "w", encoding="utf-8") as handle:
                handle.write(">NM_0001 gene=TEST1\nGGGATGAAATAACCC\n")

            result = call_operation("sequence.analyze", {"sequence": "ATGAAATAA", "reference_fasta": fasta})

        self.assertEqual(result["analyses"]["reference_matches"]["status"], "matched")
        self.assertEqual(result["analyses"]["reference_matches"]["identity_chain"]["matched_record_ids"], ["NM_0001"])

    def test_sequence_operations_are_registered(self) -> None:
        result = call_operation("sequence.translate", {"sequence": "ATGTAA"})

        self.assertEqual(result["translation"]["amino_acids"], "M*")


class ProteinSubstitutionTests(unittest.TestCase):
    PROTEIN = "MKRHLLW"
    CODING = "ATGAAACGTCATCTGCTGTGGTAA"

    def test_substitution_matching_the_reference_is_verified_with_digests(self) -> None:
        result = verify_protein_substitution(protein_sequence=self.PROTEIN, substitution="R3H")

        self.assertTrue(result["verified"])
        self.assertEqual(result["query"], {"substitution": "R3H", "protein_length": 7})
        verification = result["verification"]
        self.assertEqual(verification["observed_residue"], "R")
        self.assertEqual(len(verification["reference_sequence_sha256"]), 64)
        self.assertNotEqual(verification["reference_sequence_sha256"], verification["alternate_sequence_sha256"])

    def test_three_letter_and_one_letter_notation_agree(self) -> None:
        short = verify_protein_substitution(protein_sequence=self.PROTEIN, substitution="R3H")
        long = verify_protein_substitution(protein_sequence=self.PROTEIN, substitution="p.(Arg3His)")

        self.assertEqual(short["verification"], long["verification"])

    def test_reference_mismatch_reports_the_observed_residue(self) -> None:
        result = verify_protein_substitution(protein_sequence=self.PROTEIN, substitution="K3H")

        self.assertEqual(result["status"], "completed")
        self.assertFalse(result["verified"])
        self.assertFalse(result["verification"]["reference_residue_matches"])
        self.assertEqual(result["verification"]["observed_residue"], "R")

    def test_position_past_the_sequence_is_reported(self) -> None:
        result = verify_protein_substitution(protein_sequence=self.PROTEIN, substitution="R30H")

        self.assertFalse(result["verified"])
        self.assertFalse(result["verification"]["position_in_sequence"])
        self.assertIsNone(result["verification"]["observed_residue"])

    def test_coding_change_that_encodes_the_substitution(self) -> None:
        result = verify_protein_substitution(
            protein_sequence=self.PROTEIN,
            substitution="R3H",
            coding_sequence=self.CODING,
            coding_change="c.8G>A",
        )

        self.assertTrue(result["verified"])
        check = result["coding_check"]
        self.assertTrue(check["coding_sequence_translates_to_protein"])
        self.assertEqual((check["reference_codon"], check["alternate_codon"]), ("CGT", "CAT"))
        self.assertEqual(check["codon_number"], 3)

    def test_coding_change_that_encodes_a_different_residue(self) -> None:
        result = verify_protein_substitution(
            protein_sequence=self.PROTEIN,
            substitution="R3H",
            coding_sequence=self.CODING,
            coding_change="c.8G>T",
        )

        self.assertFalse(result["verified"])
        self.assertEqual(result["coding_check"]["alternate_codon_residue"], "L")
        self.assertFalse(result["coding_check"]["encodes_substitution"])

    def test_nonsense_substitution(self) -> None:
        result = verify_protein_substitution(
            protein_sequence=self.PROTEIN,
            substitution="p.Trp7Ter",
            coding_sequence=self.CODING,
            coding_change="c.21G>A",
        )

        self.assertTrue(result["verified"])
        self.assertEqual(result["coding_check"]["alternate_codon_residue"], "*")

    def test_operation_asks_for_input_when_the_substitution_is_malformed(self) -> None:
        with self.assertRaises(OperationError) as raised:
            call_operation(
                "sequence.verify_protein_substitution",
                {"protein_sequence": self.PROTEIN, "substitution": "R3"},
            )
        self.assertEqual(raised.exception.code, "needs_input")

        result = call_operation(
            "sequence.verify_protein_substitution",
            {"protein_sequence": self.PROTEIN, "substitution": "R3H"},
        )
        self.assertTrue(result["verified"])


if __name__ == "__main__":
    unittest.main()
