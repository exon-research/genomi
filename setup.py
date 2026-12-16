"""Optional accelerator for the streaming FASTQ reader."""
from setuptools import Extension, setup

setup(ext_modules=[Extension(
    "genomi.active_genome_index._read_seeds",
    ["src/genomi/active_genome_index/_read_seeds.c"],
    optional=True,
)])
