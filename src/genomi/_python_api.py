"""Public Python entry points. Discovery must work without scientific imports or session access."""

_APIS = {
    "genomi.Callsets": (
        "Compare authorized local indexed VCFs, gVCFs and BED masks. "
        "base_calls gives flat base and dosage rows for pandas, including reference blocks and misses. "
        "join_sites returns full records. iter_alleles scans ALT observations."
    ),
    "genomi.GenotypePanel": (
        "Indexed VCF to NumPy. Use `with genomi.GenotypePanel(path, genome_build=build) as p` and "
        "`p.batches(chrom, positions=sites)` for genotypes, dosage and FORMAT. "
        "p.phase_blocks(chrom) links reported copies. "
        "GenotypePanel.align joins samples and alleles across files, flags duplicates and exposes allele_field for depths. "
        "p.arrays shares temporary matrices."
    ),
    "genomi.project_haplotypes": (
        "Project local diploid VCF calls onto supplied reference sequence, allowing uncertain phase."
    ),
    "genomi.GenomeTables": (
        "Join sites and export annotations and score evidence for one approved genome in the current session."
    ),
}

PYTHON_HELP = (
    "Local Python APIs when `import genomi` is available. Use only authorized data. "
    "See Python help for signatures and examples.\n"
    + "\n".join(f"{name}  {description}" for name, description in _APIS.items())
)


def python_matches(query: str) -> dict[str, str]:
    """Match all literal terms without suggesting an operation or dispatching code."""
    terms = query.casefold().split()
    return {
        name: description
        for name, description in _APIS.items()
        if all(term in f"python {name} {description}".casefold() for term in terms)
    }
