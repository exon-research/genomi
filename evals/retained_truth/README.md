# Retained read evidence benchmark

The executable measures the reference-support gate in isolation on public, already aligned
Illumina reads. It never selects a user or realigns a genome. It fails on any truth ALT
receiving reference or local-sequence support, or an incorrect returned CFTR pair.

## Reproduce

Use the project Python environment with Genomi's native extensions, pysam and curl.
Run from the repository root in a fresh data directory. The 546,828,681 bytes of pinned
inputs include whole truth VCFs, callable BEDs, indexes and small FASTA and BAM windows.
Omit `--fetch` for offline reruns. The ordinary offline test replays 23 examples directly
from this benchmark, including the allele-dropout regression.

```sh
PYTHONPATH=src python evals/retained_truth/benchmark.py evals/retained_truth/data --fetch --examples evals/retained_truth/examples.json > evals/retained_truth/results.json
python -m pytest -q tests/test_retained_truth.py
```

## Inputs and scope

- [GIAB](https://www.nist.gov/programs-projects/genome-bottle) v4.2.1 and the DeepVariant
  quickstart BAMs cover chr20 10,000,000–10,100,000 (BED coordinates) on GRCh37 for
  HG001 and GRCh38 for HG002 and HG003.
- [DeepVariant case study data](https://console.cloud.google.com/storage/browser/deepvariant/case-study-testdata)
  supply HG002 GRCh38 Q100 v1.1 small variants dated 20250117 and matched high-confidence
  BED plus NovaSeq PCR-free 35× BAM ranges. Test intervals are chr7 117,500,000–117,600,000
  around CFTR and chrX 101,350,000–101,450,000 around GLA. X is haploid here.
  The byte ranges in [inputs.json](inputs.json) use FASTA index boundaries and BAM
  linear-index offsets, with alignment padding. Every input is SHA-256 checked.
- Each target REF plus both 21 bp flanks must lie inside the benchmark BED.
  Test carried short alleles up to 30 bases, including multi-allelic records.
  Generate a substitution and a one-base deletion probe every 251 bases at reference
  sites away from truth variants by at least 50 bp. The two probes share the same site.
- The reference-support function sees only target sequences and evidence. Truth labels
  are held separately for scoring. Use Genomi's native alignment projection, paired
  exact-window matching and per-base counts from the same BAM. Only complete primary
  pairs surviving duplicate and quality filters contribute to paired observations.
  Uniqueness is local to each 104 kb reference slice. The test bypasses upstream
  callset, identity, mask and flank checks to stress the evidence gate. It does not
  estimate clinical sensitivity, validate downstream indel calls or test genome-wide
  alignment and variant discovery. See [GA4GH benchmarking guidance](https://www.nature.com/articles/s41587-019-0054-x).

## Findings

An initial development run incorrectly supported reference at heterozygous HG002
chr7:117528429 T>C. Five retained pairs and eleven Q20 reads supported T, while seven
additional reads failed mapping quality. This motivated abstention on ambiguous mapping.
HG003 chr20 was added after freezing that rule. It is a separate read sample, related
to HG002 and covering the same chromosome 20 region. Of 240 HG003 truth ALTs, 230
provided alternate evidence and 10 conflicting evidence. None passed either support gate.

[Combined results](results.json) across development and held-out samples follow.

| Truth probes | Total | Reference or local support | Alternate evidence | Conflict | Insufficient |
|---|---:|---:|---:|---:|---:|
| Carried SNV | 753 | 0 | 749 | 0 | 4 |
| Carried short non-SNV | 144 | 0 | 90 | 54 | 0 |
| Reference SNV probe | 1,636 | 1,520 | 2 | 7 | 107 |
| Reference deletion probe | 1,636 | 1,508 | 0 | 19 | 109 |

Two reference probes had alternate evidence. A read signal alone cannot establish a
variant call. Local support requires separate haplotype review.

HG002 chr7:117548606 ATG>A,ATGTG (1|2) implies TG10–7T and TG12–7T on the
TG11–7T reference. Both appear in all three CFTR review windows. Of 17 spanning
pairs, only one per tract survived full-window quality filtering. The reviewer
abstained. The same frozen caller also abstains on a second HG002 Illumina 50× library,
with 2/2 strict pairs. For this GRCh37 alignment the 78-base target and flanks
are identical to the GRCh38 reference window.

A separate HG002 Element AVITI library supplied 14 spanning pairs. The frozen
reviewer returned the correct TG10–7T / TG12–7T candidate with 5/3 strict
pairs and 5/6 in each narrower window. These libraries are selected examples
from one individual sharing the same truth combination. They demonstrate a
correct positive control and quality-dependent abstention, without establishing
clinical accuracy or validating 5T genotypes.

## Read depth sensitivity

The benchmark reruns the same observations at three Q20 depth floors.
Only this parameter changes. The original gVCF block policy is outside
this experiment.

| Minimum read depth | Supported reference SNV probes / 1,636 | False reference support / 897 carried variants |
| ---: | ---: | ---: |
| 8 | 1,526 | 0 |
| 9 | 1,523 | 0 |
| 10 (default) | 1,520 | 0 |

Only seven carried variants have a recorded minimum Q20 depth of eight or
nine. This comparison cannot establish equivalent error rates across floors.
