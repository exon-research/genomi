"""Discover local Python entry points without importing scientific packages or opening a session."""

_APIS = {
    "genomi.VariantWindows": (
        "Reuse nearby VCF or BCF reads. With VariantWindows(path) as v, "
        "v.fetch(contig, start, stop) returns pysam records on zero-based half-open intervals."
    ),
    "genomi.Callsets": (
        "Compare local indexed VCFs, gVCFs and BED masks. Callsets.decode reads one sample from VCF lines or pysam records. "
        "query returns overlaps, join_sites keeps records and misses, "
        "base_calls gives flat base and dosage rows for pandas, iter_alleles scans ALT observations, match_alleles intersects an indexed sites-only VCF."
    ),
    "genomi.LocalChainPair": (
        "Map 1-based positions between GRCh37 and GRCh38 with local UCSC chains. "
        "Reuse pair = LocalChainPair(folder, source_build, target_build) for pair.map_position(chrom, pos) "
        "or pass snv_chains=pair to align."
    ),
    "genomi.GenotypePanel": (
        "Read an indexed VCF as NumPy matrices. Use `with genomi.GenotypePanel(path, genome_build=build) as p` "
        "and `p.batches(chrom, positions=sites)` for GT, phase, dosage and FORMAT. "
        "Use packed=True for compact storage and selective decoding. "
        "GenotypePanel.decode takes existing pysam records. GenotypePanel.align joins alleles, including cross-build SNVs with snv_chains=folder. Pass shared=True for common sample order across fields. "
        "batch.alleles() gives REF or ALT text per GT copy. p.phase_blocks links reported copies. p.arrays shares temporary files."
    ),
    "genomi.project_haplotypes": (
        "project_haplotypes(group, reference) returns possible sequence pairs for local diploid VCF calls, including split alleles and uncertain phase."
    ),
    "genomi.GenomeTables": (
        "Use `with genomi.GenomeTables() as g` for the approved genome or pass a shared session's call function. "
        "g.query_matches exports ClinVar rows with optional VCF info_fields. "
        "g.match_calls retrieves original FORMAT values by snapshot and record offset. "
        "g.join_sites accepts pandas. g.check_score_overlap returns score terms."
    ),
}

# Expand on demand. Keep a match tied to one supported method, so keywords
# from unrelated field lists cannot combine into an apparent capability.
_DETAILS = {
    "genomi.VariantWindows": (
        "genomi.VariantWindows.fetch(contig, start, stop) reuses a bounded in-memory cache for overlapping "
        "queries and yields editable pysam VariantRecord copies in source order.",
        "genomi.VariantWindows.close() releases cached records, pending iterators and the open file.",
    ),
    "genomi.Callsets": (
        "genomi.Callsets.decode(records, chrom, pos, end, genome_build=build) takes raw VCF lines and a header "
        "or filtered pysam VariantRecord objects from VCF or BCF. Select one sample for inspection "
        "or sequence projection of local haplotypes.",
        "genomi.Callsets.decoder(header, genome_build=build, sample=name) lets you reuse a VCF header "
        "across windows. Call the returned function with (records, chrom, pos, end).",
        "genomi.Callsets.query(chrom, pos, end) reads a region with allele_counts, raw sample fields, "
        "mask_overlap and mask_covered_bases for interval coverage.",
        "genomi.Callsets.join_sites(sites) accepts a TSV, sites VCF, mappings or DataFrame. "
        "Rows include the original sites and overlapping sample records.",
        "genomi.Callsets.base_calls(sites, reference=fasta.fetch) resolves SNV and gVCF reference blocks. "
        "Supply fields for extra FORMAT values.",
        "genomi.Callsets.match_alleles(sites, chrom) joins exact ALT sequences to annotations with raw INFO. "
        "Each hit keeps matching sites, records, copies and mask coverage.",
        "genomi.Callsets.iter_alleles(chrom, start, end) streams the union of literal variants by REF and ALT, "
        "including copy counts, FILTER and FORMAT.",
    ),
    "genomi.LocalChainPair": (
        "genomi.LocalChainPair.map_position requires unique reciprocal liftover. It returns a target contig, "
        "position and strand or None. Check the contig before interpreting SNVs.",
        "genomi.LocalChainPair.contig_length(build, chrom) returns the length declared by the chains "
        "or None for an absent contig.",
        "Use chain_sha256 to identify both files in the in-memory snapshot.",
    ),
    "genomi.GenotypePanel": (
        "genomi.GenotypePanel.decode(records, genome_build=build) streams filtered pysam VariantRecord objects "
        "from VCF or BCF into NumPy genotype matrices, preserving masked GT as VCF text.",
        "genomi.GenotypePanel.batches(chrom, start, end) streams a region. Each batch has a genotype matrix "
        "batch.gt, sample names, positions batch.pos, REF, ALT, FILTER, INFO, ploidy, called and phased flags.",
        "genomi.GenotypePanel.batches(chrom, packed=True) streams compact genotype matrices. "
        "batch.calls.unpack(rows) selects GT and phase by row. Uniform 0/1 diploids take two bits per call.",
        "batch.alleles() returns an object array with the shape of batch.gt for multiallelic and mixed "
        "ploidy calls. Missing copies, padding and gVCF placeholders are None.",
        "Batch fields() keeps FORMAT text. numeric_fields('DP', 'AD') returns values and lengths "
        "for read depth and allele depths.",
        "genomi.GenotypePanel.align(panels, chrom, shared=True) joins exact REF and ALT sequences across files. "
        "Check match_count and position_count for duplicates. allele_field('AD') selects matched allele depths.",
        "genomi.GenotypePanel.align(panels, chrom, snv_chains=folder) joins GRCh37 and GRCh38 SNVs "
        "by reciprocal liftover using local chains and checks strand. Use join='left' to inspect missing matches.",
        "genomi.GenotypePanel.phase_blocks(chrom) compares phased genotypes using PS and PSL phase sets.",
        "genomi.GenotypePanel.arrays(chrom, workspace=folder) writes temporary memory mapped .npy files "
        "for dosage, genotypes and selected numeric FORMAT data.",
    ),
    "genomi.project_haplotypes": (
        "Reconstruct haplotypes from one sample. Rows with the same POS and REF and disjoint literal ALT lists form one split site. "
        "Other overlapping records block projection. Unlinked phase sets may swap independently.",
    ),
    "genomi.GenomeTables": (
        "genomi.GenomeTables.join_sites(sites, genome_build=build) joins a DataFrame, mappings, TSV "
        "or eight-column VCF to the active sample records.",
        "genomi.GenomeTables.query_matches(genes=genes, info_fields=tags) selects release-specific "
        "ClinVar annotations and INFO tags.",
        "genomi.GenomeTables.match_calls(matches, fields=['AD', 'FT']) links original genotype, "
        "FILTER and sample fields to matches for a single-sample VCF.",
        "genomi.GenomeTables.check_score_overlap(pgs_id) returns polygenic score terms with overlap evidence.",
    ),
}

PYTHON_HELP = (
    "Local Python APIs when `import genomi` is available. Use only authorized data. "
    "See Python help for signatures and examples.\n"
    + "\n".join(f"{name}  {description}" for name, description in _APIS.items())
)


def python_matches(query: str) -> dict[str, str]:
    """Show the supporting text for every local API matching all literal terms."""
    terms = query.casefold().split()
    results = {}
    for name, summary in _APIS.items():
        base = f"python {name} {summary}".casefold()
        missing = [term for term in terms if term not in base]
        if not missing:
            results[name] = summary
            continue
        details = [
            detail
            for detail in _DETAILS[name]
            if all(term in detail.casefold() for term in missing)
        ]
        if details:
            results[name] = " ".join((summary, *details))
    return results
