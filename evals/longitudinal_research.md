# Personal genome reanalysis across ClinVar releases

Run the controlled cases with the test dependencies installed.

```sh
PYTHONPATH=src:. python -m pytest -qs -W error tests/test_longitudinal_research.py
```

The suite uses temporary Genomi homes, a synthetic genome and miniature
ClinVar releases. The labels are invented. No user genome or live download
is needed. The harness checks the responses an agent receives through MCP.
It also checks the snapshot store after rejected writes and the authorization
check used when delivering a background job.

## What motivated the tests

- [Liang et al., Genome Medicine](https://link.springer.com/article/10.1186/s13073-026-01805-9)
  distinguish changes to database conventions from changes to variant
  interpretation across 148 ClinVar snapshots. The synthetic releases vary
  the vocabulary, review status, condition and classification independently.
- [NCBI's ClinVar identifiers](https://www.ncbi.nlm.nih.gov/clinvar/docs/identifiers/)
  distinguish variant aggregates from variant-condition records. These
  comparisons use the variation ID and verify allele identity. They cannot
  establish a change for an individual condition or submitter.
- [BioAgent Bench](https://arxiv.org/abs/2601.21800) uses controlled
  perturbations to probe agent reliability. Here a damaged match file, an
  unrelated variant and a stale second store test the intermediate steps.
- [DeepEvidence](https://www.nature.com/articles/s42256-026-01266-0)
  investigates evidence synthesis across biomedical sources. The follow-up
  cases check whether a broad comparison and focused allele and gene reads
  agree about the release and the underlying sample observation.

## Local results

The same 22 targeted tests passed **1 of 22** on `e9a8fbd` and **22 of 22**
after the changes. This is a defect-focused regression set. It includes new
contracts such as cursor pagination. The scores measure tool behavior only.
They do not estimate a model's accuracy, clinical validity or performance
on any published benchmark.

| Controlled change | Required outcome |
| --- | --- |
| Changed classification for an uncarried variant | All six carried records stay unchanged |
| Low, missing and boundary DP/GQ across change groups | Preserve the public changes and resolve current call support separately |
| Review wording changes only | No reclassification or review change |
| Condition list changes only | Preserve both conditions in a context change |
| Same release date with conflicting content, swapped IDs, rollback or empty release | Leave the baseline intact and report the reason |
| Capped reparse of the six-match genome | Request a full parse instead of reporting five lost matches |
| Library removed after recording | Ask for installation even if stored rows remain |
| Revoked session | Reject explicit personal artifact paths and queued results |
| Shared January store alongside a February import | Return February rows only, including a clean empty lookup for the withdrawn allele |

The seven-site trajectory crosses the pathogenic or likely pathogenic
boundary twice. The newly matched pathogenic record is counted separately.
Recording, comparing, resolving two alleles and gathering one gene used five
calls and 26,884 bytes of MCP response text in a local run including call support.

A larger fixture changes 121 records. Five calls at 25 rows per list retrieve
all 121 unique IDs in order. The largest response measured 17,662 UTF-8
bytes against an 18,000-byte CI budget on this fixture. Response sizes count
`content[0].text` only. Page size limits rows per change kind. Longer source
fields or several populated change kinds can produce larger messages.

## Per-allele depth checks

Run `tests/test_release_depths.py` for a multiallelic call with different
AD and ADALL vectors. The denominator is the sum of each vector. Missing
entries, malformed vectors and zero totals cannot support a fraction.
An explicit DP is independent of AD. The Active Genome Index stores
inferred depth, so schema 7 requires rebuilding earlier indexes before
using the corrected measurements. This check does not access existing
genomes or initiate any rebuild.

## Paired host protocol

For an agent comparison, give the same model the same synthetic genome,
January and February releases and question in separate sessions, with
Genomi enabled in one. Use the same settings, time and call budgets. Rotate
the order. Ask which records changed, what changed for each, and whether the
sample itself changed. Repeat with the uncarried decoy and swapped IDs.

Score the two paired transitions, the review-only record, the gained and
lost matches, both release dates, and abstention on an identity mismatch.
Record unsupported claims, tool calls, response bytes and time separately.
The automated tests above do not run this model comparison.
