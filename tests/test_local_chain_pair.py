"""Reciprocal SNV mappings from an explicitly supplied pair of local chains."""

import gzip
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from genomi.runtime.liftover import CHAIN_FILES, LiftoverConfigurationError, LocalChainPair

# A gap at source position 3, a reverse-strand placement and an MT alias.
FORWARD = """chain 10 chr1 100 + 0 5 chr2 100 + 10 15 1
2 1 1
2

chain 10 chr1 100 + 5 8 chr2 100 - 20 23 2
3

chain 10 chrM 100 + 0 5 chrM 100 + 0 5 3
5

"""
REVERSE = """chain 10 chr2 100 + 10 15 chr1 100 + 0 5 1
2 1 1
2

chain 10 chr2 100 + 77 80 chr1 100 - 92 95 2
3

chain 10 chrM 100 + 0 5 chrM 100 + 0 5 3
5

"""


class LocalChainPairTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.forward = self.directory / CHAIN_FILES["GRCh37", "GRCh38"]
        self.reverse = self.directory / CHAIN_FILES["GRCh38", "GRCh37"]
        self.forward.write_bytes(gzip.compress(FORWARD.encode()))
        self.reverse.write_bytes(gzip.compress(REVERSE.encode()))

    def test_reciprocal_points_preserve_contig_style_and_orientation(self):
        pair = LocalChainPair(str(self.directory), "hg19", "b38")
        self.assertEqual((pair.source_build, pair.target_build), ("GRCh37", "GRCh38"))
        self.assertEqual(pair.map_position(" chr1 ", 1), ("chr2", 11, "+"))
        self.assertEqual(pair.map_position("1", np.uint32(5)), ("2", 15, "+"))
        self.assertEqual(pair.map_position("1", 6), ("2", 80, "-"))
        self.assertEqual(pair.map_position("1", 8), ("2", 78, "-"))
        for name in ("M", "MT", "chrM", "chrMT"):
            self.assertEqual(pair.map_position(name, 2), (name, 2, "+"))
        reverse = LocalChainPair(self.directory, "38", "37")
        self.assertEqual(reverse.map_position("chr2", 78), ("chr1", 8, "-"))
        self.assertEqual(reverse.chain_sha256, pair.chain_sha256[::-1])

    def test_invalid_inputs_and_unmapped_positions(self):
        pair = LocalChainPair(self.directory, "37", "38")
        for pos in (None, True, 1.0, 1.5, "1", 0, -1, 3, 9):
            with self.subTest(pos=pos):
                self.assertIsNone(pair.map_position("1", pos))
        for name in (None, "", " ", 1, "chrX"):
            with self.subTest(name=name):
                self.assertIsNone(pair.map_position(name, 1))

    def test_lower_scoring_competing_hit_in_either_direction(self):
        for path, extra in (
            (self.forward, "chain 5 chr1 100 + 0 1 chr2 100 + 50 51 4\n1\n"),
            (self.reverse, "chain 5 chr2 100 + 10 11 chr1 100 + 50 51 4\n1\n"),
        ):
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + gzip.compress(extra.encode()))
                pair = LocalChainPair(self.directory, "37", "38")
                self.assertIsNone(pair.map_position("1", 1))
                self.assertEqual(pair.map_position("1", 2), ("2", 12, "+"))
                path.write_bytes(original)

    def test_missing_or_inexact_return_hit(self):
        for source, target in (
            ("chr3", "chr1 100 + 0 1"),
            ("chr2", "chr3 100 + 0 1"),
            ("chr2", "chr1 100 + 1 2"),
            ("chr2", "chr1 100 - 99 100"),
        ):
            with self.subTest(source=source, target=target):
                chain = f"chain 10 {source} 100 + 10 11 {target} 1\n1\n"
                self.reverse.write_bytes(gzip.compress(chain.encode()))
                pair = LocalChainPair(self.directory, "37", "38")
                self.assertIsNone(pair.map_position("1", 1))

    def test_replacement_is_seen_by_new_pair_only(self):
        first = LocalChainPair(self.directory, "37", "38")
        forward = hashlib.sha256(self.forward.read_bytes()).hexdigest()
        reverse = hashlib.sha256(self.reverse.read_bytes()).hexdigest()
        self.assertEqual(first.chain_sha256, (forward, reverse))
        self.reverse.write_bytes(gzip.compress(REVERSE.replace("chr1", "chr3").encode()))
        second = LocalChainPair(self.directory, "37", "38")
        updated = hashlib.sha256(self.reverse.read_bytes()).hexdigest()
        self.assertEqual(second.chain_sha256, (forward, updated))
        self.assertIsNone(second.map_position("1", 1))
        self.assertEqual(first.map_position("1", 1), ("2", 11, "+"))

    @patch("genomi.runtime.liftover.liftover_preflight", side_effect=AssertionError)
    @patch("pyliftover.liftover.open_liftover_chain_file", side_effect=AssertionError)
    def test_requires_explicit_local_resources(self, *_):
        with self.assertRaises(ValueError):
            LocalChainPair(self.directory, "hg19", "37")
        with self.assertRaises(ValueError):
            LocalChainPair(self.directory, "CHM13", "38")
        with self.assertRaises(ValueError):
            LocalChainPair("", "37", "38")
        pair = LocalChainPair(self.directory, "37", "38")
        self.assertEqual(pair.map_position("1", 1), ("2", 11, "+"))
        self.reverse.write_bytes(gzip.compress(b""))
        with self.assertRaises(LiftoverConfigurationError):
            LocalChainPair(self.directory, "37", "38")
        self.reverse.unlink()
        with self.assertRaises(FileNotFoundError):
            LocalChainPair(self.directory, "37", "38")
