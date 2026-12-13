# Public VCF benchmark

This benchmark tests whether a host can recover the right evidence after
Genomi parses real, variant-only VCFs. Each case gets a new temporary Genomi
home. All inputs are public. The benchmark never selects a user's genome.

## Reproduce

Use the project Python environment, curl and bcftools (tested with 1.21).
From the repository root, choose a directory for about 1.3 GiB of public
downloads. The first command fetches missing inputs and checks all SHA-256
digests in [inputs.json](inputs.json). Omit `--fetch` for offline reruns.

```sh
PYTHONPATH=src:. python evals/public_vcf/benchmark.py /tmp/genomi-public-vcf --fetch > results.jsonl
PYTHONPATH=src:. python evals/public_vcf/benchmark.py /tmp/genomi-public-vcf --case HG002_GRCh38
PYTHONPATH=src:. python -m pytest -q tests/test_public_vcf_contract.py
```

The runner emits one JSON object per case. Each check reports
`[passed, attempted]`. A failed check makes the process exit nonzero.
The last command runs the small, offline CI cases with no downloads.
They preserve the allele order, genotypes and coordinates of four HG002
records and exercise a synthetic cross-tool follow-up.

## Scope

- [NIST Genome in a Bottle](https://www.nist.gov/programs-projects/genome-bottle)
  v4.2.1 provides five autosomal callsets for four samples. Genomi parses
  all records in the eight intervals in [sources.py](sources.py) plus the
  loci of [PGS000001](https://www.pgscatalog.org/score/PGS000001/) on each build.
  Each build is evaluated separately. The same numeric interval can cover
  different bases on the two assemblies.
- `bcftools query` independently decodes genotypes to bases with `%TGT`.
  The [checks](checks.py) count allele copies, reconstruct weighted terms
  and join carried alleles to [ClinVar](https://www.ncbi.nlm.nih.gov/clinvar/docs/identifiers/)
  by assembly, chromosome, position, REF and ALT. The ClinVar VCFs are
  restricted to the same intervals and score sites. The comparison checks
  Variation IDs, labels and review statuses, with release changes keyed by ID.
- The runner calls the MCP handler in process and checks the presented
  responses. It also tests the Active Genome Index reader in bulk and
  inspects the materialized ClinVar match records. These are tool checks.
  They do not measure a language model's answer accuracy, clinical validity,
  variant calling sensitivity or genome-wide coverage.

## Measured results

The baseline is the local tree after the [release comparison changes](../longitudinal_research.md)
and before the VCF fixes. Both runs used the same input hashes and probes.
[results.json](results.json) records all check totals. Counts include repeated
observations across samples and assemblies.

| Case | VCF records | ClinVar matches on 2026-12-08 | PGS sites matched out of 77 |
| --- | ---: | ---: | ---: |
| HG001 GRCh38 | 10,011 | 286 | 37 |
| HG002 GRCh38 | 9,382 | 301 | 36 |
| HG003 GRCh38 | 9,484 | 303 | 41 |
| HG004 GRCh38 | 9,343 | 269 | 31 |
| HG002 GRCh37 | 10,516 | 259 | 35 |

| Check | Before | After |
| --- | ---: | ---: |
| Exact ALT dosage | 49,439 / 49,439 | 49,439 / 49,439 |
| Individual ALT lookups at multiallelic sites | 0 / 1,406 | 1,406 / 1,406 |
| Wrong REF leaves support unknown | 60 / 176 | 176 / 176 |
| Wrong REF returns an unassessed MCP result | 0 / 20 | 20 / 20 |
| Shifted deletion targets left unscored | 0 / 1,367 | 1,367 / 1,367 |
| Deletion interiors left unassessed | 0 / 1,367 | 1,367 / 1,367 |
| Synthetic shifted scores blocked | 0 / 5 | 5 / 5 |
| Correct marker dosage | 40,932 / 40,932 | 40,932 / 40,932 |
| Reversed marker references rejected | 0 / 40,932 | 40,932 / 40,932 |
| Cross-spelling genotype support recovered | 0 / 30 | 30 / 30 |
| Cross-spelling region evidence recovered | 0 / 30 | 30 / 30 |
| ClinVar record identity and annotations | 1,418 / 1,418 | 1,418 / 1,418 |

The reversed SNPs are controls paired with a panel built from the observed
calls. They test ancestry marker overlap only. The shifted targets use the
first interior base of a homozygous deletion with no independent anchor.
The runner imports these as a synthetic score under the test ID PGS000000.
For the real score, all five partial weighted sums agreed with the independent
calculation. Each run withheld the percentile because the source omits
reference calls.

Across the four GRCh38 samples, the 2025-12-08 and 2026-12-08 releases
yielded 35 classification changes, two new matches and five lost matches.
These are changes in database records for the same sample data. A classification
change alone does not establish a change in an individual's health.

The 30 allele follow-ups dropped from 425,193 to 408,286 UTF-8 bytes while
recovering the stored evidence under both chromosome spellings. Across all
218 MCP calls, response text grew from 1,850,465 to 1,865,317 bytes as
previously missing matches became visible. The measurement counts
`content[0].text` only. Identifiers and timestamps can affect exact sizes.

## Checking the sample behind each release change

On a subsequent five-callset run, the benchmark independently decoded
FILTER, DP and GQ with bcftools. All **287 of 287** current matches in
the four GRCh38 comparisons agreed on allele identity, quality fields
and support status. All 16 change lists containing current matches were
complete. Lost matches have no current record to assess. The same 218
MCP calls used 1,890,946 bytes with this extra evidence. See
[the synthetic quality controls](../longitudinal_research.md) for cases
near the thresholds or with missing measurements.

## Auditing the terms behind a partial score

The [score audit](../score_sensitivity.md) reads all 77 PGS000001 terms
per callset in pages of up to 25. Across the five callsets, all 385 rows
agreed with the scoring file and independent VCF decoding on coordinates,
alleles, weight and dosage. Each observed contribution matched, and each
unresolved row supplied a reason. Both operations reported the expected
absolute weight fraction in all five cases. All five partial sums and
all five pairs of unresolved contribution bounds agreed. All five
percentiles remained withheld.

Compared with [070519d](https://github.com/exon-research/genomi/commit/070519d048563508ba51208dbdb419dba8c14ae1)
on the same inputs, the five `prs.calculate_score` responses fell from
75,451 to 25,528 UTF-8 bytes. Full evidence retrieval costs more. Reading
all terms plus the five synthetic controls used 25 `prs.check_score_overlap`
calls and 212,905 bytes. The earlier summary and example rows used 10 calls
and 89,138 bytes. These measure MCP response text only. The two runs did
different amounts of work and provide no estimate of Gemini cost savings.
