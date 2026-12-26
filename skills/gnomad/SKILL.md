---
name: genomi-gnomad
description: |
  Fetch reusable public population allele frequencies from gnomAD for a
  specific variant. Use when the user asks about allele frequency, MAF,
  population stratification, gnomAD numbers, or rarity of a specific allele.
tools:
  - genomi.invoke
mutating: true
---

# Population Frequency (gnomAD)

Fetch public gnomAD population allele frequencies for one variant. Results
are cached locally in the evidence database so subsequent queries reuse them.

## Activation

To call the tool below, invoke it through the MCP dispatcher:

```
genomi.invoke({
  "tool": "gnomad.fetch_population_frequency",
  "params": {
    "chrom": "19",
    "pos": 44908684,
    "ref": "T",
    "alt": "C",
    "genome_build": "GRCh38"
  }
})
```

The dispatcher validates the params against the underlying tool's input
schema and returns the underlying tool's response with an added
`dispatched_tool` field.

## When to use this skill

- "What is the gnomAD frequency of rs429358?"
- "Is this variant rare in gnomAD?"
- "Allele frequency in African populations for rs1042522."
- Any question that needs MAF, AF, population-stratified counts.

## Boundaries

- Supply the assembly of the exact allele. An omitted build defaults to
  GRCh38 even when a personal profile is selected. The dataset defaults to
  `gnomad_r2_1` for GRCh37 and `gnomad_r4` for GRCh38.
- A coordinate on one assembly cannot be relabelled as another. Resolve a
  conflict before querying. Known incompatible cached API rows are skipped.
- The query uses public population data only. Fresh API records with
  contradictory allele counts, frequencies or homozygote counts fail
  validation. Reuse skips inconsistent cached API rows. A missing row,
  denominator or frequency cannot establish absence or rarity.
- Subsequent queries for the same variant can reuse the local evidence
  store. Check the dataset and population before comparing frequencies.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### gnomad.fetch_population_frequency

**Use when**: The agent needs gnomAD allele frequency, MAF, or population-stratified counts for a specific variant (rsID, chrom/pos/ref/alt, or VCF locus).

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, session); `shared_db` (path, session); `sync_shared` (boolean, default true); `dataset` (string); `genome_build` (string, default GRCh38, session); `api_url` (string, default https://gnomad.broadinstitute.org/api).

**Not for**: Genome-wide rare-variant screening, ad-hoc curated annotations, anything not anchored to a specific variant.

**Example prompts**: What's the gnomAD frequency of rs429358? Is rs1042522 rare in East Asian populations?

**Result semantics**: Returns one `populations` table: allele count, allele number, allele frequency and homozygote count for the global set and each ancestry group, for gnomAD exomes and genomes. Sex-split and reference-subpopulation rows are written to the local evidence database for reuse and counted in `rows_in_evidence_storage`.

