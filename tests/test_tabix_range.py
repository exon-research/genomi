from __future__ import annotations

import gzip
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import numpy as np
import pysam

from genomi.runtime.libraries import tabix_range

USER_AGENT = "genomi-tests"
SAMPLE_COUNT = 60


class TabixRangeTests(unittest.TestCase):
    """Byte-range reads must return the same records an indexed whole-file reader returns."""

    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls._tmp.cleanup)
        rng = np.random.default_rng(7)
        samples = [f"S{index:03d}" for index in range(SAMPLE_COUNT)]
        lines = [
            "##fileformat=VCFv4.2",
            "##contig=<ID=chr1>",
            "##contig=<ID=chr2>",
            '##FORMAT=<ID=GT,Number=1,Type=String,Description="Genotype">',
            "\t".join(["#CHROM", "POS", "ID", "REF", "ALT", "QUAL", "FILTER", "INFO", "FORMAT", *samples]),
        ]
        # chr1 spans several 16 kb index windows and many compressed blocks; window 5 is left empty.
        cls.chr1_positions = [pos for pos in range(11, 130_000, 23) if not 5 * 16384 < pos <= 6 * 16384]
        for chrom, positions in (("chr1", cls.chr1_positions), ("chr2", [500, 40_000])):
            for pos in positions:
                genotypes = [f"{a}|{b}" for a, b in rng.integers(0, 2, size=(SAMPLE_COUNT, 2))]
                lines.append("\t".join([chrom, str(pos), f"{chrom}:{pos}", "A", "C", ".", "PASS", ".", "GT", *genotypes]))
        plain = Path(cls._tmp.name) / "panel.vcf"
        plain.write_text("\n".join(lines) + "\n", encoding="utf-8")
        cls.vcf = pysam.tabix_index(str(plain), preset="vcf", force=True)
        cls.samples = samples
        cls.contigs = tabix_range.parse_tabix_index(tabix_range.read_all(f"{cls.vcf}.tbi", user_agent=USER_AGENT))

    def _lines_starting_in_window(self, contig: str, window: int) -> list[bytes]:
        span = tabix_range.window_range(self.contigs[contig], contig, window)
        if span is None:
            return []
        lines = tabix_range.read_window_lines(self.vcf, span, user_agent=USER_AGENT)
        return [
            line
            for line in lines
            if line and line.split(b"\t", 2)[0] == contig.encode() and tabix_range.window_of(int(line.split(b"\t", 2)[1])) == window
        ]

    def test_index_lists_each_contig_with_its_occupied_windows(self) -> None:
        self.assertEqual(set(self.contigs), {"chr1", "chr2"})
        self.assertEqual(self.contigs["chr1"].leaf_windows, (0, 1, 2, 3, 4, 6, 7))
        self.assertEqual(self.contigs["chr2"].leaf_windows, (0, 2))

    def test_window_read_returns_every_record_starting_in_the_window(self) -> None:
        with pysam.TabixFile(self.vcf) as reference:
            for contig, window in (("chr1", 0), ("chr1", 3), ("chr1", 4), ("chr1", 6), ("chr1", 7), ("chr2", 0), ("chr2", 2)):
                with self.subTest(contig=contig, window=window):
                    expected = [
                        row
                        for row in reference.fetch(contig, window * 16384, (window + 1) * 16384)
                        if tabix_range.window_of(int(row.split("\t", 2)[1])) == window
                    ]
                    found = [line.decode("utf-8") for line in self._lines_starting_in_window(contig, window)]
                    self.assertGreater(len(expected), 0)
                    self.assertEqual(found, expected)

    def test_window_without_records_reads_nothing(self) -> None:
        self.assertEqual(self._lines_starting_in_window("chr1", 5), [])
        self.assertEqual(self._lines_starting_in_window("chr1", 40), [])
        self.assertEqual(self._lines_starting_in_window("chr2", 1), [])

    def test_cross_boundary_deletions_survive_at_either_end_of_a_contig(self):
        plain = Path(self._tmp.name) / "deletions.vcf"
        plain.write_text(
            "##fileformat=VCFv4.2\n#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\n"
            "1\t16384\t.\tAC\tA\t.\tPASS\t.\n"
            "2\t16384\t.\tAC\tA\t.\tPASS\t.\n"
            "2\t20000\t.\tA\tG\t.\tPASS\t.\n"
            "2\t32768\t.\tGT\tG\t.\tPASS\t.\n"
        )
        self.vcf = pysam.tabix_index(str(plain), preset="vcf", force=True)
        self.contigs = tabix_range.parse_tabix_index(Path(self.vcf + ".tbi").read_bytes())
        for contig, window, expected in (("1", 0, [16384]), ("2", 0, [16384]), ("2", 1, [20000, 32768])):
            rows = self._lines_starting_in_window(contig, window)
            self.assertEqual([int(row.split(b"\t")[1]) for row in rows], expected)

    def test_header_read_returns_the_sample_columns(self) -> None:
        header = tabix_range.read_header_lines(self.vcf, user_agent=USER_AGENT)

        self.assertEqual(header[0], "##fileformat=VCFv4.2")
        self.assertEqual(header[-1].split("\t")[9:], self.samples)

    def test_malformed_index_is_reported_as_a_typed_error(self) -> None:
        with self.assertRaises(tabix_range.TabixRangeError):
            tabix_range.parse_tabix_index(b"not a tabix index")
        raw = gzip.decompress(Path(self.vcf + ".tbi").read_bytes())
        with self.assertRaises(tabix_range.TabixRangeError):
            tabix_range.parse_tabix_index(gzip.compress(raw[:-12]))

    def test_partial_and_corrupt_blocks_are_not_empty_window_results(self):
        data = Path(self.vcf).read_bytes()
        size = int.from_bytes(data[16:18], "little") + 1
        damaged = bytearray(data[:size])
        damaged[-8] ^= 1
        for payload, end in (
            (b"", 20), (data[:size - 1], 20), (bytes(damaged), 20),
            (data[:size], (size << 16) + 1), (data[:size], 65535),
        ):
            span = tabix_range.WindowRange("chr1", 0, 0, end)
            with self.subTest(length=len(payload), end=end), mock.patch.object(tabix_range, "read_bytes", return_value=payload):
                with self.assertRaises(tabix_range.TabixRangeError):
                    tabix_range.read_window_lines(self.vcf, span, user_agent=USER_AGENT)

    def test_http_range_must_start_at_the_requested_block(self):
        response = mock.MagicMock(status=206, headers={"Content-Range": "bytes 100-103/104"})
        response.__enter__.return_value = response
        response.read.return_value = b"data"
        with mock.patch.object(tabix_range.urllib.request, "urlopen", return_value=response):
            self.assertEqual(tabix_range.read_bytes("https://example.test/panel", 100, 106, user_agent=USER_AGENT), b"data")
        for status, header in ((200, None), (206, "bytes 0-3/200"), (206, "bytes 100-105/200")):
            response = mock.MagicMock(status=status, headers={"Content-Range": header})
            response.__enter__.return_value = response
            response.read.return_value = b"data"
            with mock.patch.object(tabix_range.urllib.request, "urlopen", return_value=response):
                with self.assertRaises(tabix_range.TabixRangeError):
                    tabix_range.read_bytes("https://example.test/panel", 100, 106, user_agent=USER_AGENT)


if __name__ == "__main__":
    unittest.main()
