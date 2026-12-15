# One Active Genome Index for a set of genome files

**Status** — Proposed import contract. The current release accepts a single source, including supported paired reads. This proposal adds a manifest to the existing import operation. It requires a new AGI schema and reader support before activation. CRAM decoding, joined import and alignment depth queries are future work.

## One explicit import

Extend `genomi.parse_source` to accept a manifest as the value of `source`. Keep the existing path form. A caller supplies exact local paths in one session. Never discover additional genomes by searching a directory or grouping common filename prefixes.

A synthetic example of a Sequencing.com delivery follows.

```json
{
  "source": {
    "members": [
      {"path": "/example/run.snp-indel.genome.vcf.gz", "role": "small_calls"},
      {"path": "/example/run.cnv.vcf.gz", "role": "copy_number"},
      {"path": "/example/run.sv.vcf.gz", "role": "structural"},
      {"path": "/example/run.1.fq.gz", "role": "reads_1", "pair": "lane1"},
      {"path": "/example/run.2.fq.gz", "role": "reads_2", "pair": "lane1"}
    ]
  }
}
```

An aligned delivery may also include a BAM or CRAM with role `alignment`. Index sidecars belong to the alignment. Allow an explicit sample selector for multi-sample records. When adding members to an existing approved AGI, pin the parent snapshot and verify its artifact digest before staging. Require a new session grant for the resulting revision. Do not activate intermediate member imports as separate users or genomes.

## Admission and publication

1. Resolve access and probe content locally. Validate headers, sample columns, read groups, FASTQ pairing and read names. Split mixed VCF records by type. File suffixes are hints. An archive member must be explicitly selected when ambiguous. Treat identical digests with incompatible roles as errors. Deduplicate repeated members.
2. Verify contig dictionaries, assembly, reference sequence digests when available and an identical reference for CRAM decoding. Use the managed local reference and disable remote sequence retrieval. Block mixed assemblies, ambiguous contigs and missing prerequisites. A reference name alone cannot prove a CRAM reference match.
3. Bind one individual. Check selected sample IDs and read groups, then compare callable, independent fingerprint sites across sources when available. Contradictions block publication. Insufficient evidence requires explicit sample association and a recorded provenance link. A shared filename, placeholder sample ID, or selected profile alone cannot authorize joining. CNV and SV files with no fingerprint loci require sample or delivery linkage. Preserve uncertainty.
4. Hash each member and the sorted manifest of member digests, sample selectors, roles, pair links, lineage, parent snapshot and reference identity. Keep paths out of identity, logs and presented results. Include parser settings and tool versions in the build key. Use the key for a single resumable job and lock. A re-ordered input set must reuse the job. Check member identity again before publication.
5. Build immutable member partitions under staging. Record verified checkpoints per member. Reuse compatible parent partitions only within the same authorized context. Retry missing work without rewriting completed members. Publish one manifest, one artifact digest and one AGI snapshot atomically after all requested partitions validate. Use compare-and-swap on the parent revision. A crash, cancellation or changed parent leaves the previous selection readable. Background jobs expose the standard check operation.

## Reader and evidence model

A single reader opens the verified snapshot. The manifest binds typed partitions by member digest and local ordinal. All downstream consumers use reader methods. Cache keys include the snapshot, selected sample, evidence scope and relevant library release. A change to a member invalidates dependent results.

| Partition | Contents | Scope |
| --- | --- | --- |
| Small calls | Selected GT, allele, phasing, quality, filters, raw provider fields | Direct allele evidence |
| Reference blocks | Closed intervals, ploidy, minimum depth, quality basis | Conservative bounds across the span |
| Copy number | Segment, copy number, uncertainty, caller and quality | Dosage evidence, independent of small calls |
| Structural events | Event ID, breakends, mates, boundaries, uncertainty and filters | Event evidence and unresolved overlaps |
| Aligned reads | Local immutable indexed alignments or verified derived depth tiles | Position-specific read support at a declared filter policy |
| Paired reads | Pair identity, digest and derivation lineage | Raw input for optional alignment |
| Arrays and bundles | Probe or bundle identity, observed alleles and missingness | Only directly represented calls |

Keep each observation with its member and derivation lineage. Preserve provider rules per record. Normalise comparable alleles on the verified reference while retaining original representation. Coalesce compatible duplicates for counting, retain contributing observations, and flag discordant genotypes. Avoid double counting one event represented in both CNV and SV files. Uncertain breakpoints remain uncertain. Explicit no-calls and overlapping events block automatic reference inference. No CNV or SV result enters a small-variant-only report as a new positive or a negative.

## Depth and conflict decisions

- Prefer compatible indexed alignments over re-aligning the same FASTQ pair. If only reads exist, run the existing managed alignment workflow once after resources and compute are authorized. Never add depths from a VCF, its BAM and its original reads. Match lineage before treating two alignments as independent.
- Keep raw block minimum and measured per-position depth separate. Record mapping and base quality filters, duplicate and secondary read rules, paired-read overlap handling, ploidy, reference digest and caller. Tile covered intervals with explicit gaps and no-calls. Derive evidence during import so later sessions need no raw paths.
- A block minimum of 8–9 with a strict floor of 10 is limited evidence. CNV and SV files cannot fill missing depth. Alignment depth alone cannot turn it into a confident genotype. Require validated, sample-matched genotype evidence across the complete reference span, acceptable quality, no conflicting ALT and no unresolved overlapping event. Missing evidence stays unassessed.
- A direct high-quality deletion can be observed without reference calls inside its own deletion. Distinguish an uncovered interval, invalid filters, missing quality, insufficient minimum depth, conflicting evidence and an overlapping deletion. Report per-gene counts and keep limited evidence outside the strict assessed total.
- Carry readiness by partition in the evidence envelope. A complete small-call partition cannot establish structural or dosage completeness. Registry, journal and background-job access remain snapshot-scoped. No private member labels or paths in public fixtures.

## Release gates

Start with sample-matched VCF, CNV and SV import. Add local BAM and CRAM depth partitions and then paired-read derivation. Each stage must refuse unsupported roles explicitly. Require public fixtures covering one five-file delivery, a BAM plus its matching CRAM, a second sample with the same prefix, a mismatched reference, incomplete pairs, duplicate files, failed imports, concurrent retries and parent revision changes. Exercise per-source provider rules, direct and conflicting calls, per-base gaps, masked deletions, array-only loci, and downstream ClinVar, secondary findings, variant lookup, PRS, ancestry, pharmacogenomics and decode. Verify a restart, revoked access and attempts to read the previous revision.
