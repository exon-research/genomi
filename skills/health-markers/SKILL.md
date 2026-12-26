---
name: health-markers
description: |
  First-pass screen of a personal genome for curated, well-established health
  markers: APOE ε2/ε3/ε4, Factor V Leiden, prothrombin G20210A, HFE C282Y/H63D,
  alpha-1 antitrypsin Pi*Z/Pi*S, Lp(a), 9p21, and TCF7L2. Use for "what does my
  DNA say about my health?", for questions about one of these named markers,
  and to set a lab result the user shares (ferritin, transferrin saturation,
  Lp(a), LDL cholesterol, alpha-1 antitrypsin, HbA1c, fasting glucose) beside
  the marker genotype that bears on it.
tools:
  - health_markers.review_genome
  - health_markers.list_domains
  - health_markers.scan_markers
  - health_markers.relate_measurements
mutating: true
---

# Established Health Markers

For public marker effects and citations, use `health_markers.list_domains`
with the relevant `domain_ids`. For a personal question use one approved,
single-sample genome. Call `health_markers.review_genome` for a broad first
pass or `health_markers.scan_markers` for selected domains. Keep the returned
`agi_id` and quality thresholds when following up on a personal result.

## Reading a marker

Join `marker_calls` to cited `marker_evidence` by `rsid`. Start with supported
findings, give their effects and caveats, then summarize unresolved calls
and exclusions. Separate single-marker evidence from overall risk.

- Only `genotype_observed` supports a personal effect-allele count.
  Count the named allele even where it is the reference on this build.
- Report `low_quality_genotype` as unconfirmed. Check `call_quality` for
  failed filters, low or missing depth and genotype quality.
- `unexpected_alleles`, `no_call` and `not_covered` leave the marker
  unresolved. A variant-only file can omit unmeasured or reference sites.
- For APOE, distinguish the observed defining sites from the inferred
  `diplotype`. State the assumption and any missing site. If several
  `possible_diplotypes` remain, preserve the alternatives.
- Use `clinical_measurements` for relevant follow-ups and the listed
  exclusions to explain the limits of the review.

### Measurements beside genotypes

`health_markers.relate_measurements` takes lab values the user supplied in
this conversation, each as `analyte`, `value`, `unit`, and `date`
(`YYYY-MM-DD`), and returns each one beside the genotype of its marker domain.

| `analyte` | Units | Paired genotype |
| --- | --- | --- |
| `serum_ferritin` | µg/L, ng/mL | HFE C282Y / H63D |
| `transferrin_saturation` | % | HFE C282Y / H63D |
| `serum_alpha_1_antitrypsin` | mg/dL, g/L, µmol/L | SERPINA1 Pi*Z / Pi*S |
| `lipoprotein_a_mass` | mg/dL | LPA markers |
| `lipoprotein_a_molar` | nmol/L | LPA markers |
| `hemoglobin_a1c` | %, mmol/mol | TCF7L2 |
| `fasting_glucose` | mg/dL, mmol/L | TCF7L2 |
| `ldl_cholesterol` | mg/dL, mmol/L | APOE ε genotype |

Use the Lp(a) analyte matching the reported unit. Keep mass and molar
values separate. For each accepted pairing give the original value, unit,
date, marker genotype and cited comparison. Check `threshold_evaluations`
for group-specific criteria and `genotype_interval` for SERPINA1.
Link evidence through `source_id`. A threshold alone cannot diagnose disease.

When a comparison is unsupported give `not_compared_reason`. An unassessed
genotype leaves the measurement intact. Explain any `refused_measurements`
using the returned reason. If every row is outside scope, the tool returns
`out_of_scope_for_input` without reading the genome.

## Tools

### health_markers.review_genome

Review all curated markers and a grouped ClinVar inventory on the same approved genome.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `common_frequency_min` (number [0, 1] = 0.01); `rare_frequency_max` (number [0, 1] = 0.001).

**Use when** the user asks for a broad first pass or variants of interest. This
materializes local ClinVar matches when the library is present. For a single
domain, use `health_markers.scan_markers`.

**Result semantics**. Read the marker calls and citations independently of
ClinVar classifications. The ClinVar table shows a sample from each nonempty
group. Compare `emitted` with `selected` and use `clinvar.scan_candidates` for
detail. Each row includes the match basis, call support and review status.
Confirm genotype, inheritance and clinical evidence before interpreting a
candidate. A single copy alone cannot establish carrier status.

Report what could be read, what remains uncertain, and the exclusions in
`not_screened`. If ClinVar is missing, the marker evidence still stands.
Use the supplied installation question only within the user's allowed scope.

### health_markers.list_domains

List the catalog and supported lab measurements, or choose domains for
public marker evidence without reading a genome.

**Params**: `domain_ids` (array of alzheimer_disease_apoe | venous_thrombosis | hfe_hemochromatosis | alpha_1_antitrypsin_deficiency | lipoprotein_a | coronary_artery_disease_9p21 | type_2_diabetes_tcf7l2).

**Not for**: Reading a personal genome. Rare-variant, pharmacogenomic, or polygenic questions.

**Example prompts**: Which health markers do you look for? Does Genomi check Factor V Leiden?

With `domain_ids`, join `domains` to `marker_evidence` by `rsid`. Each record
names the effect allele, coordinates on both supported builds, cited effects,
caveats and claims outside scope. A public record establishes no personal genotype.

### health_markers.scan_markers

**Use when**: The user asks whether they carry APOE ε4, Factor V Leiden, prothrombin G20210A, HFE C282Y/H63D, alpha-1 antitrypsin Pi*Z/Pi*S, or the Lp(a), 9p21, or TCF7L2 markers.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `agi_id` (string, session); `agi_path` (path, session); `domain_ids` (array of alzheimer_disease_apoe | venous_thrombosis | hfe_hemochromatosis | alpha_1_antitrypsin_deficiency | lipoprotein_a | coronary_artery_disease_9p21 | type_2_diabetes_tcf7l2); `reference_fasta` (path, session).

**Not for**: Rare or ClinVar-classified variants (`clinvar.scan_candidates`), medication response, polygenic scores, diagnosis, or an overall risk estimate.

**Example prompts**: What does my DNA say about my health? What is my APOE type? Do I have Factor V Leiden?

**Result semantics**: Each marker is single-marker evidence. A marker whose `call_state` is not `genotype_observed` is not evidence that the effect allele is present or absent.

Choose a named approved genome with `agi_id` or use its approved `agi_path`.
Omitting both uses the approved active genome. Omitting `domain_ids` scans
every domain.

### health_markers.relate_measurements

**Use when**: The user shares a ferritin, transferrin saturation, Lp(a), LDL cholesterol, alpha-1 antitrypsin, HbA1c, or fasting glucose result and wants to know how it relates to their HFE, LPA, APOE, SERPINA1, or TCF7L2 genotype.

**Params**: `measurements` (array of object, required); `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `agi_id` (string, session); `agi_path` (path, session); `reference_fasta` (path, session).

**Not for**: Lab values outside the declared analytes, diagnosis, treatment or monitoring decisions, estimating a lab value from a genotype, or measurements the user has not supplied in this conversation.

**Example prompts**: I have two copies of C282Y and my ferritin was 180 in March, what does that mean? My Lp(a) came back at 190 nmol/L; do my genes explain it? My HbA1c is 5.9%, do I carry the TCF7L2 risk allele?

**Result semantics**: Each pairing puts one dated, user-supplied value beside one genotype class. `comparison` is made only where a cited threshold or interval supports it; `not_compared`, a genotype that was `not_assessed`, and an analyte in `analytes_not_supplied` are not findings about the person.

