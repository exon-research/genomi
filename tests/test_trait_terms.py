from __future__ import annotations

import unittest

from genomi.capabilities.phenotype.targets import resolve_trait_entries
from genomi.retrieval.trait_terms import names_same_trait, spelled_out_trait, trait_tokens


class TraitTermsTests(unittest.TestCase):
    def test_sources_naming_one_trait_differently_compare_equal(self) -> None:
        self.assertEqual(trait_tokens("Low density lipoprotein cholesterol levels"), ["ldl", "cholesterol", "level"])
        self.assertTrue(names_same_trait("LDL cholesterol", "low density lipoprotein cholesterol measurement"))
        self.assertTrue(names_same_trait("LDL cholesterol", "LDL cholesterol levels"))

    def test_a_narrower_measurement_is_a_different_trait(self) -> None:
        self.assertFalse(names_same_trait("LDL cholesterol", "free cholesterol in small LDL"))
        self.assertFalse(names_same_trait("LDL cholesterol", "very low density lipoprotein cholesterol measurement"))

    def test_short_lipoprotein_forms_are_spelled_out_for_search(self) -> None:
        self.assertEqual(spelled_out_trait("LDL cholesterol"), "low density lipoprotein cholesterol")
        self.assertIsNone(spelled_out_trait("asthma"))


class TraitEntryResolutionTests(unittest.TestCase):
    def test_the_entry_naming_the_trait_leads_narrower_search_hits(self) -> None:
        searches: list[str] = []

        def fake_fetch(query: str, variables: dict) -> dict:
            searches.append(variables["query"])
            if variables["query"] == "LDL cholesterol":
                hits = [
                    {"id": "EFO_0022295", "name": "free cholesterol in small LDL measurement", "entity": "disease", "score": 9.0},
                    {"id": "EFO_0022251", "name": "cholesterol in large LDL measurement", "entity": "disease", "score": 8.0},
                ]
            else:
                hits = [
                    {"id": "EFO_0004611", "name": "low density lipoprotein cholesterol measurement", "entity": "disease", "score": 7.0},
                    {"id": "EFO_0022295", "name": "free cholesterol in small LDL measurement", "entity": "disease", "score": 3.0},
                ]
            return {"data": {"search": {"hits": hits}}}

        entries = resolve_trait_entries(fake_fetch, "LDL cholesterol", limit=10)

        self.assertEqual(searches, ["LDL cholesterol", "low density lipoprotein cholesterol"])
        self.assertEqual(
            [(entry["id"], entry["trait_match"]) for entry in entries],
            [
                ("EFO_0004611", "exact_trait_match"),
                ("EFO_0022295", "nearby_trait_match"),
                ("EFO_0022251", "nearby_trait_match"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
