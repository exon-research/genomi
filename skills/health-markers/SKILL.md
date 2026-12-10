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
  - health_markers.list_domains
  - health_markers.scan_markers
  - health_markers.relate_measurements
mutating: false
---

# Established Health Markers

Use this skill for a first-pass read of a personal genome, when the user asks
about one of the named markers above, or when the user shares a lab result
that one of those markers bears on.

## Goal

Tell the person, marker by marker, what their genome shows at the positions a
reviewer checks by name, with the cited evidence, and say plainly what was not
screened. When they share a lab result, state the genotype and the measurement
side by side: the genotype is a predisposition, the measurement is what was
observed in the body on its date.

> **Convention:** See `skills/conventions/context-routing.md`.
> **Convention:** See `skills/conventions/evidence-quality.md`.

## Contract

- `health_markers.scan_markers` reads the approved Active Genome Index on the
  genome build it was parsed with and returns three joined parts:
  - `marker_calls`: one row per curated marker with what this genome shows
    (`call_state`, `observed_genotype`, `effect_allele_copies`, `position`).
  - `haplotype_calls`: the APOE ε `diplotype` (for example `ε3/ε4`), or
    `possible_diplotypes` when only one defining marker was read.
  - `marker_evidence`: the cited record for each marker a genotype was read at
    (`established_effect`, `established_caveats`, `out_of_scope_claims`,
    `sources`), joined to `marker_calls` by `rsid`.
  - `clinical_measurements`: for each domain with a genotype, the routine lab
    measurements (with LOINC codes) that show whether the marker's effect is
    being expressed in the body: serum ferritin and transferrin saturation for
    HFE, Lp(a) concentration for LPA, HbA1c and fasting glucose for TCF7L2,
    serum alpha-1 antitrypsin for SERPINA1.
- `effect_allele_copies` (0, 1, or 2) counts the named effect allele in the
  observed genotype. It means the same thing on GRCh37 and GRCh38, including
  where the reference sequence itself carries the effect allele.
- `call_state` is one of:
  - `genotype_observed`: the only state that supports a statement about the
    person.
  - `low_quality_genotype`: the call failed its filter or sits under the depth
    or genotype-quality floor (`call_quality` gives the values); report it as
    unconfirmed, whatever copy count it shows.
  - `unexpected_alleles`: the genotype is not two of the marker's curated
    single-base alleles; no copy count is given.
  - `no_call` / `not_covered`: the marker was not read from this genome. A
    callset that lists only variant sites leaves most markers `not_covered`.
- `not_covered_by_marker_screen` names what this screen does not look at and
  the operation that does. Run `clinvar.scan_candidates` for rare and
  ClinVar-classified variants; the marker screen does not replace it.
- `domain_ids` limits the scan to declared domains; an undeclared domain
  returns `out_of_scope_for_input`.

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

Pick the Lp(a) analyte by the unit on the lab report; the two units are not
converted into each other.

- `pairings`: one row per accepted measurement with the value, unit, and date
  as supplied, and:
  - `threshold_evaluations`: every cited threshold for that unit with `met`
    true or false, its `criterion`, and `applies_to` when the threshold is for
    one group (the HFE thresholds differ for females and for males and
    postmenopausal women).
  - `measurement_level`: `raised_threshold_met`, `intermediate_threshold_met`,
    `no_cited_threshold_met`, or `differs_by_threshold_group`.
  - `genotype_class` and `predisposition` (`present`, `low_penetrance`, or
    `not_observed_at_screened_markers`) when the genotype was read.
  - `comparison`: stated only where a cited threshold or interval supports it.
    - `predisposition_present_and_raised_threshold_met`
    - `predisposition_present_and_no_cited_threshold_met`: the predisposition
      is there and the raised measurement was not observed on that date.
    - `raised_threshold_met_and_predisposition_not_observed_at_screened_markers`:
      the screened markers do not account for the raised measurement.
    - `no_cited_threshold_met_and_predisposition_not_observed_at_screened_markers`
    - `measurement_within_interval_cited_for_genotype`, `..._below_...`,
      `..._above_...`: serum alpha-1 antitrypsin against the 5th to 95th
      percentile interval cited for the observed SERPINA1 genotype
      (`genotype_interval`).
    - `not_compared` with a `not_compared_reason`: `genotype_not_assessed`,
      `no_cited_threshold_links_genotype_to_measurement` (APOE with LDL
      cholesterol), `no_cited_threshold_for_low_penetrance_genotype`,
      `measurement_between_cited_thresholds`, or
      `cited_threshold_differs_by_group`.
  - `relation`: the cited statement of how the genotype bears on the
    measurement.
- `genotypes`: per marker domain, the `genotype_class`, the marker calls behind
  it, and the `assumptions` it rests on. `genotype_state` is `not_assessed`
  when a marker that decides the class was not read.
- `sources`: the guideline or source record behind every threshold, interval,
  and relation, joined by `source_id`.
- `analytes_not_supplied`: declared measurements the user did not give. They
  are not assessed.
- `refused_measurements`: supplied rows outside the declared scope, each with
  its `refusal_reason` (`analyte_not_declared`,
  `unit_not_declared_for_analyte`, `value_outside_accepted_range`,
  `value_not_a_number`, `date_not_a_calendar_date`, `date_in_future`,
  `required_field_missing`). A value outside the accepted range is most often
  a value entered in another unit. When every row is refused the result is
  `out_of_scope_for_input` with `declared_analytes`, and no genome is read.

## Answering

Lead with markers where the effect allele was observed, then say which markers
showed no effect allele, which could not be read, and what was not screened.
Use each record's own effect and caveat text; these are single markers, not an
overall risk estimate or a diagnosis.

When the user has shared lab results or a health record, pass the declared
measurements to `health_markers.relate_measurements` and report each pairing
with its date: the genotype, the measured value, where the value sits against
the cited thresholds, and the comparison when one was made. Use the source's
own criterion wording; a single value meeting a threshold is not a diagnosis.
When a comparison was not made, give both sides and the reason. When a listed
measurement has not been shared, name it as the test that would show whether
the marker matters for this person.

## Tools

### health_markers.list_domains

List the curated established health-marker domains, their markers, the lab measurements Genomi accepts beside them with units and cited thresholds, and what a marker screen does not cover.

**Params**: none.

**Use when**: The user asks which well-known health markers Genomi checks, which lab measurements it can set beside them, or before describing the scope of a first-pass screen.

**Not for**: Reading a personal genome. Rare-variant, pharmacogenomic, or polygenic questions.

**Example prompts**: Which health markers do you look for? Does Genomi check Factor V Leiden?

**Result semantics**: Public catalog metadata only; it says nothing about any person.

### health_markers.scan_markers

Scan an approved Active Genome Index for every curated established health marker and report effect-allele copies with the cited evidence for each.

**Params**: `agi_path` (path, taken from the session when omitted); `domain_ids` (array of alzheimer_disease_apoe | venous_thrombosis | hfe_hemochromatosis | alpha_1_antitrypsin_deficiency | lipoprotein_a | coronary_artery_disease_9p21 | type_2_diabetes_tcf7l2); `reference_fasta` (path, taken from the session when omitted).

**Use when**: The user wants a first-pass read of their genome, or asks whether they carry APOE ε4, Factor V Leiden, prothrombin G20210A, HFE C282Y/H63D, alpha-1 antitrypsin Pi*Z/Pi*S, or the Lp(a), 9p21, or TCF7L2 markers.

**Not for**: Rare or ClinVar-classified variants (`clinvar.scan_candidates`), medication response, polygenic scores, diagnosis, or an overall risk estimate.

**Example prompts**: What does my DNA say about my health? What is my APOE type? Do I have Factor V Leiden?

**Result semantics**: Each marker is single-marker evidence. A marker whose `call_state` is not `genotype_observed` is not evidence that the effect allele is present or absent.

### health_markers.relate_measurements

Set user-supplied lab measurements beside the curated marker genotype that bears on each one in an approved Active Genome Index, and compare them where a cited threshold supports it.

**Params**: `measurements` (array of object, required); `agi_path` (path, taken from the session when omitted); `reference_fasta` (path, taken from the session when omitted).

**Use when**: The user shares a ferritin, transferrin saturation, Lp(a), LDL cholesterol, alpha-1 antitrypsin, HbA1c, or fasting glucose result and wants to know how it relates to their HFE, LPA, APOE, SERPINA1, or TCF7L2 genotype.

**Not for**: Lab values outside the declared analytes, diagnosis, treatment or monitoring decisions, estimating a lab value from a genotype, or measurements the user has not supplied in this conversation.

**Example prompts**: I have two copies of C282Y and my ferritin was 180 in March, what does that mean? My Lp(a) came back at 190 nmol/L; do my genes explain it? My HbA1c is 5.9%, do I carry the TCF7L2 risk allele?

**Result semantics**: Each pairing puts one dated, user-supplied value beside one genotype class. `comparison` is made only where a cited threshold or interval supports it; `not_compared`, a genotype that was `not_assessed`, and an analyte in `analytes_not_supplied` are not findings about the person.

