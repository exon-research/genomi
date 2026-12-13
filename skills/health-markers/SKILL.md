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

Use one approved, single-sample genome. For a broad first pass call
`health_markers.review_genome` once. For specific markers use
`health_markers.scan_markers` with the relevant domains.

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

**Params**: none.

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

List the curated established health-marker domains, their markers, the lab measurements Genomi accepts beside them with units and cited thresholds, and what a marker screen does not cover.

**Params**: none.

**Use when**: The user asks which well-known health markers Genomi checks, which lab measurements it can set beside them, or before describing the scope of a first-pass screen.

**Not for**: Reading a personal genome. Rare-variant, pharmacogenomic, or polygenic questions.

**Example prompts**: Which health markers do you look for? Does Genomi check Factor V Leiden?

**Result semantics**: Public catalog metadata only; it says nothing about any person.

### health_markers.scan_markers

Scan an approved Active Genome Index for every curated established health marker and report effect-allele copies with the cited evidence for each.

**Params**: `agi_path` (path, session); `domain_ids` (array of alzheimer_disease_apoe | venous_thrombosis | hfe_hemochromatosis | alpha_1_antitrypsin_deficiency | lipoprotein_a | coronary_artery_disease_9p21 | type_2_diabetes_tcf7l2); `reference_fasta` (path, session).

**Use when**: The user asks whether they carry APOE ε4, Factor V Leiden, prothrombin G20210A, HFE C282Y/H63D, alpha-1 antitrypsin Pi*Z/Pi*S, or the Lp(a), 9p21, or TCF7L2 markers.

**Not for**: Rare or ClinVar-classified variants (`clinvar.scan_candidates`), medication response, polygenic scores, diagnosis, or an overall risk estimate.

**Example prompts**: What does my DNA say about my health? What is my APOE type? Do I have Factor V Leiden?

**Result semantics**: Each marker is single-marker evidence. A marker whose `call_state` is not `genotype_observed` is not evidence that the effect allele is present or absent.

### health_markers.relate_measurements

Set user-supplied lab measurements beside the curated marker genotype that bears on each one in an approved Active Genome Index, and compare them where a cited threshold supports it.

**Params**: `measurements` (array of object, required); `agi_path` (path, session); `reference_fasta` (path, session).

**Use when**: The user shares a ferritin, transferrin saturation, Lp(a), LDL cholesterol, alpha-1 antitrypsin, HbA1c, or fasting glucose result and wants to know how it relates to their HFE, LPA, APOE, SERPINA1, or TCF7L2 genotype.

**Not for**: Lab values outside the declared analytes, diagnosis, treatment or monitoring decisions, estimating a lab value from a genotype, or measurements the user has not supplied in this conversation.

**Example prompts**: I have two copies of C282Y and my ferritin was 180 in March, what does that mean? My Lp(a) came back at 190 nmol/L; do my genes explain it? My HbA1c is 5.9%, do I carry the TCF7L2 risk allele?

**Result semantics**: Each pairing puts one dated, user-supplied value beside one genotype class. `comparison` is made only where a cited threshold or interval supports it; `not_compared`, a genotype that was `not_assessed`, and an analyte in `analytes_not_supplied` are not findings about the person.

