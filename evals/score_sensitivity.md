# Partial polygenic score sensitivity

A missing call in a variant-only genome has unknown dosage. A matched call
with zero copies of the effect allele is a genuine observation. Both can
add zero to the raw sum, yet losing an observed zero is one of the outcomes
when sampling matched loci.

## Two different checks

`prs.calculate_score` separates the observed contribution on each autosome
from the minimum and maximum extra contribution of unresolved terms. These
extrema vary each unknown dosage independently from zero to two. They are
mathematical bounds under a diploid additive model. They do not impute
genotypes or describe a probability distribution.

The optional `call_loss` parameter asks a separate question. Suppose exactly
k currently matched loci became unavailable. If each subset were equally
likely, how often would the partial raw sum change beyond a stated threshold?
For an approved sample and an imported additive score, an example request is

```json
{"tool":"prs.calculate_score","params":{"pgs_id":"PGS000004","call_loss":{"lost_counts":[3,5,10],"thresholds":[0.05,0.1]}}}
```

The signed change is the negative sum of the lost contributions. For each
threshold, subtract the two strict tail counts from the total number of
subsets to count changes within the inclusive band. Sampling is without
replacement, includes repeated values and zero contributions, and excludes
already unresolved loci. It makes no claim about actual platform dropout,
population percentiles, disease or treatment.

The distribution uses exact integer counts on a common decimal grid.
Large state spaces, counts above the exact JSON integer range and ambiguous
multi-term loci return a scoped refusal. An unavailable sensitivity analysis
leaves the underlying score and overlap QC visible.

## Reproducibility

Run `PYTHONPATH=src:. python -m pytest -q -W error tests/test_prs_sensitivity.py`.
The tests enumerate all subsets on small signed examples and check the
import, genotype and result contracts. The [public VCF checks](public_vcf/README.md)
use a second published score across five real callsets.

The sibling GenomiBench score study uses [PGS000004](https://www.pgscatalog.org/score/PGS000004/)
and the pinned public GIAB GRCh38 inputs from this repository. On December
13, 2026, Genomi matched 143 of 313 loci in HG001 and 149 in HG002. An
independent polynomial calculation agreed with every signed tail count.
An offline extension verified HG003 and HG004, with 159 and 152 matches.

In two paired tasks, Gemini 4 Hydrogen with decoded contributions alone
recovered 0 of 36 cells within 0.01 percentage point and 25 within one
point. With Genomi's signed tails it recovered 36 at both tolerances.
Estimated API cost was $0.121836 and $0.0418185 respectively, excluding
local compute. These are dependent quantities from two samples and one
score. This comparison measures fixed evidence preparation. A separate
solver can also recover the exact probabilities without Genomi.

## Equal access to code execution

With the same Python sandbox, bcftools, VCF projections, weights and
decoded contributions available to both arms, the previous accuracy gap
disappeared. On the same HG001 and HG002 inputs both programs recovered
36/36 uniform-loss percentages and 36/36 gap-conditioned percentages
within 0.01 percentage point. Only the assisted program had Genomi.

A gap is a maximal run of consecutive unresolved score positions. A
chromosome boundary, a distance above the specified maximum or a matched
call breaks the run. For example, this request keeps the number of gaps
unchanged after losing five calls and attributes the resulting shifts
to the loss of each matched locus.

```json
{"tool":"prs.calculate_score","params":{"pgs_id":"PGS000004","call_loss":{"lost_counts":[5],"thresholds":[0.1],"gap_condition":{"max_distance_bp":1000000,"count_change":0},"by_locus":true}}}
```

A loss can connect two existing gaps. It can also create a new gap. The
condition applies to the net change across the whole score. Every
`by_locus` entry uses the subset count containing that locus, so these
denominators can differ. A zero denominator has no conditional estimate.
Summed across all loci, the denominators equal five times the eligible
subset count in this example.

An independent enumerator found 2,284,228 eligible subsets in HG001
and 1,723,455 in HG002. All 292 per-locus denominators and strict
outside-band counts agreed with Genomi through MCP. The Genomi program
returned all 292 percentages within tolerance. Neither baseline execution
completed within the original resource budget. With four times the CPU
allowance, the unchanged programs both recovered all 292 cells. Genomi
took 15.50 seconds across the two samples and the baseline took 269.35
seconds. See GenomiBench's `CODE_STUDY.md` for costs and the stopping rule.

Run `PYTHONPATH=src:. python -m pytest -q tests/test_prs_coverage_gaps.py`
for exhaustive checks on small layouts. Gap analysis requires complete
coordinates and one term per locus. When the scoring file has harmonized
coordinate columns, both must be populated on each usable row. Reimport
older score caches with `prs.import_scoring_file` so the coordinate basis
can be verified. This change does not require parsing the genome again.

## Multi-threshold sensitivity by locus

To compare the loss of each measured call under several levels of missingness,
send one request with an array of loss sizes and an array of tolerances.

```json
{"tool":"prs.calculate_score","params":{"pgs_id":"PGS000004","call_loss":{"lost_counts":[8,9,10],"thresholds":[0.05,0.1,0.15],"gap_condition":{"max_distance_bp":1000000,"count_change":0},"by_locus":true}}}
```

The scenarios share a single distribution of loss counts, gap changes and
signed score changes. A block consists of adjacent matched targets joined by
the distance rule. Original unresolved anchors are fixed. Losses of two
neighbours within a block have a joint effect on the gap count. Across
blocks these effects add. To recover the distribution outside each block,
subtract all its nonempty loss patterns in order of increasing loss count.
The empty pattern contributes exactly once. Reinsert only the patterns
containing each locus to obtain its conditional counts. The computation
uses bounds on both the number of patterns and histogram work. Long
linked runs can instead use direct conditioning within its work bound.

For every signed tail and denominator, summing over loci must recover
exactly k times the whole-panel count. An independent prefix/suffix
calculation in GenomiBench verified every denominator and all 2,628
outside-band counts for HG001 and HG002 through the MCP interface.
The largest scenario had 31,829,002,273 eligible subsets in HG001.
The validation concerns these conditional counts only. It does not
validate any probability model for actual platform failures.

## Joint loss and coverage fragmentation

An overlapping window can represent several nearby targets that become
unavailable together. For example, to condition on losing a window of
three matched targets as part of eight, nine or ten losses, with two
additional unresolved regions across the genome, use

```json
{"tool":"prs.calculate_score","params":{"pgs_id":"PGS000004","call_loss":{"lost_counts":[8,9,10],"thresholds":[0.05,0.1,0.15],"gap_condition":{"max_distance_bp":1000000,"count_change":2},"by_locus":true,"window_size":3}}}
```

Order the matched targets on each chromosome. An entry keyed by the first
position lists all required positions. Previously unresolved targets do
not count toward window size. They still affect the number of gaps. The
distance cutoff applies to gaps only. These are windows in assay order,
with no assumption about linkage disequilibrium or physical span.

The calculation removes the distributions of all blocks touching the
window. It then includes each required site and allows all possible
combinations of additional losses in the flanks. Each row has its own
denominator. Some loss patterns contain multiple windows and others
contain none. Summing across overlapping windows therefore cannot
recover the unconditional probability. The tests compare every window
against explicit masks across multiple chromosomes and net gap changes.
