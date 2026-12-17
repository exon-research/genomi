# Per-call research parameters

Use the same input snapshot, genome build and evidence releases when comparing settings.
Start with an unmodified call, then change one input. Keep both results and compare
the same evidence rows, including abstentions. Multiple settings on the same data
do not provide independent confirmation.

For example, call `genomi.invoke` on an approved index with these inputs separately.

```json
{"tool":"rare_variants.screen_secondary_findings","params":{}}
```

```json
{"tool":"rare_variants.screen_secondary_findings","params":{"min_read_depth":8}}
```

The operation's `inputSchema` declares accepted inputs, types, bounds and defaults.
Inspect `defaults_applied` for omitted arguments and `research_parameters` for
explicit research overrides. Some controls apply only when a particular evidence
source or panel is present. Check the coverage, status and observations before
attributing a change to a parameter. Inputs expire at the end of the call.
Changing a query parameter does not rebuild the AGI.

## Audit by capability

| Capability | Adjustable analysis | Fixed evidence or constraints |
| --- | --- | --- |
| Active Genome Index | Callset depth and genotype quality, locus and region quality, retained pair counts, strand support, CFTR tract fractions | Sample identity, base and mapping quality already applied at intake, missing observations, conflict checks and retained sequence boundaries |
| Variant evidence | Quality of the local genotype and retained reads in `variant.resolve` | Exact allele identity, model scope and published predictor cutoffs |
| ClinVar | Candidate quality flags and population frequency tags | Source assertions, review stars, stored genotype assessments and exact matching |
| Health markers | Sequencing quality for scans, genome reviews and measurement pairing. Genome review also inherits the ClinVar tag rules | Cited laboratory thresholds, units, marker definitions and array evidence scope |
| Evidence updates | Quality of current observations beside changed assertions | Historical observations and release identities |
| Rare variants | Direct genotype quality, population frequency in triage, separate block sensitivity and retained evidence in screening | List membership, clinical reporting rules, reference span checks and conflicting calls |
| Ancestry | Projection eligibility and moderate/high overlap boundaries | Panel identity, usable dosages, rank and a 20% overlap floor |
| Polygenic scores | Trait search weight, overlap eligibility, overlap grades, palindromic handling, comparison counts and ancestry placement | Published effect weights, reference matching, numerical stability and minimum calibration sample sizes |
| Phenotype and drug targets | HPO density and near ties, trait and context matches, candidate retrieval depth, review penalties, clinical stage and gene validity classifications | Ontology identity, evidence-source order and mandatory review gates |
| GWAS | Nearby trait overlap, query breadth and variant association p-value bands | Exact trait identity, source p-values and reported versus mapped genes |
| Functional genomics | Number of verified context fields in table import and comparison, token overlap for indirect support | Verified gene, provenance and direct evidence requirements |
| Analytical grounding | Minimum feature overlap in bases for GENCODE and ENCODE | Coordinate conversion, nearest transcription start and membership source identity |
| Pharmacogenomics | Depth and genotype quality for local allele lookups during medication review | PharmCAT results, named allele definitions, cited guidelines and medication evidence lanes |
| Nutrigenomics | Minimum evidence tier for domain retrieval | Source tier assignments and scope limits |
| Sequence | Query and record coverage for exact reference matches, existing frame, strand and ORF length options | Genetic code, sequence identity, named motif and assay heuristic definitions |
| Research and journal | Weight for semantic expansions and reciprocal rank fusion constant | Source content, privacy scope, index field definitions and search engine scoring method |
| Genomi | Same retrieval controls for index searches | Session authorization, catalog limits and installation state |
| Decode | Passes only supported overrides to each selected panel | Individual panel scope, missing-source behavior and original evidence |
| gnomAD | Population and source selection on retrieval. Frequency cutoffs belong to ClinVar tagging and rare-variant triage | Source counts, frequencies and release-specific constraint definitions |
| GenomiLab | Uses the declared contracts of authorized operations | Patient authorization, tool allowlists, execution limits and artifact verification |

Operational limits on request size, retries, pagination, examples, storage, workers,
and private access remain separate. Source-specific ranking weights and categorical
evidence labels retain their meaning across calls. No parameter can turn missing
data, an unverified source or a failed prerequisite into direct evidence.

## Interpreting the controls

- `min_depth` and `min_genotype_quality` apply to call evidence. The single-allele
  AGI operation names its existing quality input `min_gq`.
  In secondary screening, recorded reference block minima retain the baseline
  cutoff. A different `min_block_depth` yields a separate hypothetical count.
  Never sum that count with [retained read support](targeted-read-review.md).
- ClinVar requires `rare_frequency_max < common_frequency_min`. Homozygote
  observations remain relevant to the rare tag. The cache selection includes
  both frequencies and both call-quality controls.
- GWAS requires `high_support_max_pvalue < medium_support_max_pvalue`.
  Varying the bands changes the annotation of strength while preserving source values.
- Ancestry projection eligibility is independent of grading. PRS scoring and
  reference comparison have separate minima. A computed score can still lack a
  defensible reference percentile.
- Search weights influence ordering. Lowering the number of context matches
  cannot make a generic literature record into a verified perturbation result.
- An explicit query override affects only that invocation and operations to
  which a composite tool forwards it. Stored results and journals retain their
  own evidence. A different parameter set gets a separate background-job digest.

## Adding a research control

Define the parameter once in `src/genomi/runtime/parameters/` and expose its
group on consuming operations via `x_genomi_property_groups`. Use `.value()`
at computation time. Avoid module-level evaluated defaults. Validate related
bounds together. Include the effective parameters in any cache of derived
results and leave raw evidence caches independent. For nested dispatch,
forward only explicitly set controls declared by the child. Worker threads
must receive inputs explicitly if they evaluate parameters outside the caller's
context.

Regenerate skill parameters with `python scripts/build_skill_params.py`.
Test an unchanged default call, a boundary that changes real evidence, a
rejected input, a second default call, and any nested or cached execution.
