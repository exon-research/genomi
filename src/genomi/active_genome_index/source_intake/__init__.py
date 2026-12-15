"""Genome source detection and digitization into an Active Genome Index."""

from __future__ import annotations

from .agi_store import JsonObject
from .arrays import SUPPORTED_CONSUMER_ARRAY_FORMATS, parse_consumer_array_source
from .detection import SourceDetection, detect_source, is_genome_bundle_directory
from .dispatch import (
    SUPPORTED_GENOME_BUNDLE_FORMATS,
    SUPPORTED_SEQUENCING_SOURCE_FORMATS,
    SUPPORTED_SOURCE_FORMATS,
    SUPPORTED_VARIANT_CALLSET_FORMATS,
    parse_source,
)
from .sequencing import parse_bam_source, parse_fastq_source

def load_multi_source(path):
    from .multi_plan import load_multi_source as load
    return load(path)


__all__ = [
    "load_multi_source",
    "JsonObject",
    "SUPPORTED_CONSUMER_ARRAY_FORMATS",
    "SUPPORTED_GENOME_BUNDLE_FORMATS",
    "SUPPORTED_SEQUENCING_SOURCE_FORMATS",
    "SUPPORTED_SOURCE_FORMATS",
    "SUPPORTED_VARIANT_CALLSET_FORMATS",
    "SourceDetection",
    "detect_source",
    "is_genome_bundle_directory",
    "parse_bam_source",
    "parse_consumer_array_source",
    "parse_fastq_source",
    "parse_source",
]
