# Auditing a partial polygenic score

Can a researcher tell which terms contributed, how much of the published
weight was represented, and what remains unresolved? These checks exercise
the local evidence returned for arbitrary additive scoring files.

## Inspect coverage before scoring

For a score already imported into the session and an approved genome,
send the following to `genomi.invoke` with the selected PGS ID.

```json
{"tool":"prs.check_score_overlap","params":{"pgs_id":"PGS000001","term_status":"unresolved","order_by":"absolute_weight","limit":5}}
```

`sample_qc` describes the entire score. The filter and pagination change
only the returned terms. `missing` and `excluded` have separate reasons.
`unresolved` includes both. A successful audit can identify a score with
insufficient overlap to calculate. A reference-only call, an observed
zero effect dosage and an absent site have different evidentiary meaning.

For measured terms, inspect the weights, effect alleles and dosage used
in the raw sum. Absolute ordering preserves the sign of each contribution.

```json
{"tool":"prs.check_score_overlap","params":{"pgs_id":"PGS000001","term_status":"matched","order_by":"absolute_contribution","limit":5}}
```

Use `score_terms.next_offset` with the same filters and approved inputs
to continue. A scoring file can assign more than one term to a locus.
Retain each original file row when reconciling a score. When builds
differ, inspect the build on each row. Dropped liftover terms retain
their original coordinates.

## Worked example

| Coefficient | Effect copies | Contribution |
| ---: | ---: | ---: |
| 0.50 | 2 | 1.00 |
| 1.00 | unknown | unresolved |
| −0.25 | unknown | unresolved |
| 2.00 | 0 | 0.00 |

Two of the four terms match. Their absolute weights sum to 2.50 of
3.75, giving 66.7% absolute weight coverage. The observed sum is 1.
Independent dosages from zero to two bound the additional contribution
between −0.50 and 2.00. This arithmetic fixture uses reduced readiness
thresholds in tests. A four-term file alone cannot pass normal scoring QC.

Weight coverage describes coefficient magnitude, not variance explained.
The bounds describe independent mathematical extremes for diploid
autosomal terms. They do not estimate likely genotypes, account for
linkage or quantify disease risk. A file with skipped rows cannot
support full-file bounds. A zero weight total has no defined fraction.

## Verification

- `PYTHONPATH=src:. python -m pytest -q -W error tests/test_prs_accounting.py tests/test_prs_calculation.py`
  checks the worked example, row order, paging, missingness, reference
  calls, zero weights, invalid score files and build changes.
- The [public VCF checks](public_vcf/README.md) compare every PGS000001
  term and the whole-score totals against an independent bcftools reading.
- The [historical simulation experiment](https://github.com/exon-research/genomi/blob/070519d048563508ba51208dbdb419dba8c14ae1/evals/score_sensitivity.md)
  applies only to that pinned revision. Its accuracy and runtime figures
  do not measure the current evidence tools.
