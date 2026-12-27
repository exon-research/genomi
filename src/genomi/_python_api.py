"""Public Python entry points. Discovery must work without scientific imports or session access."""

_APIS = {
    "genomi.Callsets": (
        "Compare authorized local indexed VCFs, gVCFs and BED masks. "
        "base_calls gives flat base and dosage rows for pandas, including reference blocks and misses. "
        "join_sites returns full records. iter_alleles scans ALT observations."
    ),
    "genomi.GenotypePanel": (
        "Read selected samples and positions in a local multi-sample VCF. "
        "batches streams genotype, phase, dosage and FORMAT values into NumPy. "
        "align joins alleles, samples and FORMAT fields across files and flags duplicate positions. "
        "arrays shares temporary matrices with local programs."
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
