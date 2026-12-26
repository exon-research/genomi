"""Source identity for a local release and for a same-date subset."""

from hashlib import sha256
from unittest.mock import patch

from genomi.capabilities.clinvar import static_annotation

from genomi.interfaces.presentation import present_result
from genomi.operations import OperationError, call_operation
from genomi.runtime.paths import genomi_data_root
from tests.test_rare_variant_assessment import SCREEN, TRIAGE, _target, _vcf
from tests.test_rare_variants import RareVariantTestCase


class RareVariantReleaseTests(RareVariantTestCase):
    def test_reports_identify_the_matched_local_file_even_when_the_release_date_is_repeated(self):
        self._parse("fixture.vcf", _vcf("1 100 . A G . PASS . GT:DP:GQ 0/1:25:70"))
        library = genomi_data_root() / "resources" / "clinvar" / "GRCh38" / "clinvar.vcf.gz"
        observed = set()
        for rows in ([_target(100)], [_target(100), _target(250)]):
            self._install_clinvar(rows)
            expected = sha256(library.read_bytes()).hexdigest()
            observed.add(expected)
            for op in (TRIAGE, SCREEN):
                with self.subTest(operation=op, records=len(rows)):
                    response = call_operation("genomi.invoke", {"tool": op, "params": {}})
                    public = present_result("genomi.invoke", response)
                    self.assertEqual(public["status"], "completed")
                    sources = public["evidence_envelope"]["coverage"]["libraries"]
                    matched, = [source for source in sources if source["library"] == "clinvar-grch38"]
                    self.assertEqual(matched["state"], "installed")
                    self.assertEqual(matched["release"], "2026-01-01")
                    self.assertEqual(matched.get("source_sha256"), expected)
        self.assertEqual(len(observed), 2)

    def test_a_rebind_between_matching_and_annotation_requires_a_new_review(self):
        self._parse("sample.vcf", _vcf("1 100 . A G . PASS . GT:DP:GQ 0/1:25:70"))
        self._install_clinvar([_target(100)])
        match = static_annotation.match_static_clinvar_from_active_genome_index

        def switch(*args, **kwargs):
            original = match(*args, **kwargs)
            self._install_clinvar([_target(250)])
            match(*args, **kwargs)
            return original

        with patch.object(static_annotation, "match_static_clinvar_from_active_genome_index", switch):
            with self.assertRaises(OperationError) as error:
                call_operation(TRIAGE, {})
        self.assertEqual(error.exception.code, "source_unavailable")
        fresh = call_operation(TRIAGE, {})
        self.assertEqual(fresh["status"], "completed")
        self.assertEqual(fresh["candidates"], [])
