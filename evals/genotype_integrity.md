# Can the same genotype support the same conclusion after re-encoding?

An alternate listed in a VCF can be absent from the sample. A genotype
with one unresolved copy cannot establish the complete dosage, even when
another copy is readable. Both distinctions matter when interpreting a
marker, reviewing rare variants or computing a score.

## Public call check

[The runner](public_vcf/genotype_integrity.py) verifies the HG003 GRCh38
VCF and index against the [pinned GIAB hashes](public_vcf/inputs.json).
It asks bcftools for the ordered allele strings at every anchor on
chr8 from 15,000,000 through 16,000,000, outside the standard public
VCF benchmark windows. There are 2,388 diploid sites and 2,412 listed
alternates. Each projection uses an isolated home, a new index, a synthetic
sample name and fixed passing depth and quality to isolate decoding.

- **Original** keeps the sequence alleles and GT from the source.
- **Equivalent** lowercases sequence letters, reverses the ALT list,
  remaps each index, and writes the explicit leading unphased separator
  supported by [VCF 4.5](https://samtools.github.io/hts-specs/VCFv4.5.pdf).
  Both copies must still match the independent decoding of the original.
- **Invalid copy** replaces the second index with one beyond the ALT list.
  The site must be a no-call, allele support must withhold a count and
  reference inference, and dosage must be missing. These are injected
  failures. The original public file did not contain these errors.

The same script ran against [2409c0f](https://github.com/exon-research/genomi/commit/2409c0f)
and the schema 8 implementation. Each cell counts checks passed before
and after the change. A site-state check asks whether the locus is called.
Support also checks the actual allele sequence and count. The observations
share source data and are correlated.

| Projection | Site state out of 2,388 | Allele support out of 2,412 | Dosage out of 2,412 |
| --- | ---: | ---: | ---: |
| Original | 2,388 → 2,388 | 2,412 → 2,412 | 2,412 → 2,412 |
| Equivalent | 2,388 → 2,388 | 0 → 2,412 | 0 → 2,412 |
| Invalid copy | 0 → 2,388 | 0 → 2,412 | 2,412 → 2,412 |

The [five-callset regression suite](public_vcf/README.md) also passed,
including 49,439 exact ALT dosages, 40,932 marker dosages, 1,406
multiallelic lookups, 1,418 ClinVar record checks and 385 score terms.
bcftools warned about index file timestamps. All supplied data and index
hashes matched the pinned manifest.

## Reference coverage

The [synthetic tests](../tests/test_genotype_integrity.py) check single-copy,
mixed-phase and partially missing calls, inferred quality, offset numbering,
named reference sites, region coverage, and MCP presentation. In particular,
an overlapping no-call must leave a gap in reference coverage and a missing
score term. A long reference block must still be found when many short
spans begin closer to the target.

[The timing probe](reference_panel.py) builds 12,000 nine-base reference
blocks separated by one-base gaps. It measures three bulk reads of either one
site or 1,500 sites, verifies every call and dosage, and reports median elapsed
seconds for each operation. The span queries now search an indexed panel by
interval. They can visit all spans for a small panel. Index construction,
evidence retrieval from external sources, model usage and report writing are
excluded.

On the development machine, the same three-read probe produced these
medians. The older site-state query repeatedly searched for a few nearest
spans. The difference is specific to this synthetic distribution and
SQLite's query plan. The machine had other work running.

| Operation | Sites | 2409c0f seconds | Schema 8 seconds |
| --- | ---: | ---: | ---: |
| Site states | 1 | 0.0832 | 0.0044 |
| Site states | 1,500 | 57.387 | 0.0343 |
| Dosage | 1 | 0.0095 | 0.0081 |
| Dosage | 1,500 | 0.0588 | 0.0741 |

The larger dosage run was slower in that comparison. A dosage-only
recheck in old, new, new, old order gave seven-read medians of 0.0551,
0.0629, 0.0490 and 0.0717 seconds. The direction changed with run order.
There is no reliable dosage speed advantage in these measurements.

## Reproduce

Use the project's Python environment, bcftools and the prepared public
directory described in [the public VCF instructions](public_vcf/README.md).

```sh
PYTHONPATH=src:. python evals/public_vcf/genotype_integrity.py /tmp/genomi-public-vcf
PYTHONPATH=src:. python evals/public_vcf/benchmark.py /tmp/genomi-public-vcf
PYTHONPATH=src:. python evals/reference_panel.py
PYTHONPATH=src:. python -m pytest -q tests/test_genotype_integrity.py tests/test_variant_effect_predictions.py
```

Schema 8 changes the meaning of stored call kinds and observed alleles.
A new parse from the approved source is required before querying older
indexes. A no-call is a limitation of this evidence. It does not establish
which allele is absent. No agent outcome or cost advantage follows from
these tool tests.
