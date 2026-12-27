"""Optional local accelerators for genome readers."""
from setuptools import Extension, setup

setup(ext_modules=[Extension(
    "genomi.active_genome_index._read_seeds",
    ["src/genomi/active_genome_index/_read_seeds.c"],
    optional=True,
), Extension(
    "genomi.active_genome_index._genome_runs",
    ["src/genomi/active_genome_index/_genome_runs.cpp"],
    language="c++", extra_compile_args=["-std=c++14"], optional=True,
), Extension(
    "genomi.active_genome_index._panel_fields",
    ["src/genomi/active_genome_index/_panel_fields.c"],
    optional=True,
)])
