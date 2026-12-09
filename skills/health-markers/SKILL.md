---
name: health-markers
description: |
  First-pass screen of a personal genome for curated, well-established health
  markers: APOE ε2/ε3/ε4, Factor V Leiden, prothrombin G20210A, HFE C282Y/H63D,
  alpha-1 antitrypsin Pi*Z/Pi*S, Lp(a), 9p21, and TCF7L2. Use for "what does my
  DNA say about my health?" and for questions about one of these named markers.
tools:
  - health_markers.list_domains
  - health_markers.scan_markers
mutating: false
---

# Established Health Markers

Use this skill for a first-pass read of a personal genome, or when the user
asks about one of the named markers above.

## Goal

Tell the person, marker by marker, what their genome shows at the positions a
reviewer checks by name, with the cited evidence, and say plainly what was not
screened.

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

## Answering

Lead with markers where the effect allele was observed, then say which markers
showed no effect allele, which could not be read, and what was not screened.
Use each record's own effect and caveat text; these are single markers, not an
overall risk estimate or a diagnosis.

When the user has shared lab results, a health record, or wearable data, set
each value named in `clinical_measurements` beside the genotype for its domain.
The measurement shows current status; the genotype shows predisposition. A
flagged measurement with no effect allele is not explained by these markers,
and an effect allele with a normal measurement is a predisposition that is not
currently expressed. When a listed measurement has not been shared, name it as
the test that would show whether the marker matters for this person.

## Tools

### health_markers.list_domains

List the curated established health-marker domains, their markers, and what a marker screen does not cover.

**Params**: none.

**Use when**: The user asks which well-known health markers Genomi checks, or before describing the scope of a first-pass screen.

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

