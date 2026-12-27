---
name: clinvar
description: |
  Build and inspect ClinVar exact-match evidence and candidate inventories.
  Use for clinical labels, VUS/conflict, carrier context, and drug-response rows.
tools:
  - genomi.check_libraries
  - clinvar.match_variants
  - clinvar.query_matches
  - clinvar.scan_candidates
  - variant.gather_allele_context
  - variant.gather_gene_context
mutating: true
---

# ClinVar Evidence

Investigate labels in a person's approved genome. Use
`clinvar.query_matches` for source rows, `clinvar.scan_candidates` for
grouped triage and `health_markers.review_genome` for a combined first pass.
See `skills/conventions/evidence-quality.md`.

## Contract

Matching requires an approved Active Genome Index and a local
`clinvar-grch38` or `clinvar-grch37` library. If `requires_library_install`,
explain the gap and ask before installing. Queries and scans materialize
missing matches. For stale evidence, use the `refresh_genome_matches`
action with the approved `agi_id` and build. Resolve one profile at a time.
Matching retries pending cleanup. `clinvar_compaction.reclaimed_bytes`
counts space recovered.

Read `evidence_envelope.next_actions` for continuations. Pass the supplied
parameters unchanged and reuse a custom `db` if listed in `required_params`.
Restart without a cursor when changing the genome, selection or release.

## Tools

### clinvar.match_variants

Materialize ClinVar matches for the selected genome. Use a private
`output` path for a local JSONL of all matched pairs.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default auto, session); `force` (boolean, default false).

### clinvar.query_matches

Find matching source records before ranking, including disagreements,
repeated observations and unclassified records.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `db` (path, session); `genome_build` (string, default auto, session); `genes` (array of string); `condition_terms` (array of string); `condition_ids` (array of string); `variation_ids` (array of string); `rsids` (array of string); `info_fields` (array of string); `output` (string); `include_trimmed_sample_alleles` (boolean, default false); `cursor` (string).

In a `genomi.tables.GenomeTables` block, `genome.query_matches(**filters)`
iterates the full selection. See `table.result` for release and scope.

- Filters combine with AND on one record, values within each with OR.
  Omit filters for all matches. `genes`, `rsids` and `condition_ids` use
  exact case-insensitive IDs. `variation_ids` takes numeric strings.
- `condition_terms` matches contiguous words in a label, ignoring case
  and punctuation, without expansion. A matching label and ID may
  refer to different conditions.
- Use `info_fields=["CLNACC", "ORIGIN"]` to select exact, case-sensitive
  VCF tags in each record’s `clinvar.info`. This changes the returned
  fields only. It requires a verified sites-only ClinVar release.
  Flags are `true`, dots and vectors stay as written, and absent tags
  have no key. The default set is `MC`, `RS`, `CLNSIGCONF`, `SVTYPE`,
  `CN`, `AF_ESP`, `AF_EXAC` and `AF_TGP`.
- On the same build, `include_trimmed_sample_alleles` also compares called
  A/C/G/T alleles after trimming common suffix then prefix, keeping both
  nonempty. Check `sample_padding`, the original call and `genotype_alts`
  for `trimmed_sample_allele` matches. Only sample alleles are trimmed,
  without left alignment or combining records. Scans, exact exports and
  snapshots are unchanged.
- `page.total` counts pairs of sample calls and source rows. Follow
  `continue_match_query` until `page.remaining` is zero.
- Set `output` to a new private JSONL path and omit `cursor` for all
  selected `match_records`. Keep `match_records_export` (digest and
  count), release and snapshot together.
- For single-sample VCF/gVCF FORMAT fields join `sample_call.record_offset`
  to `active_genome_index.query_records` by `record_offset` within the
  same `agi_snapshot_id`.
- Check `sample_call`, `match_basis`, `locus_issue` and any liftover.
  Only passing calls are matched. Absence cannot establish a reference
  genotype or exclude a condition.
- Cite the local release. Variation links can show newer evidence. VCF
  aggregate classifications cannot be assigned to each condition or
  submitter. Frequency vectors in `info` require source allele order.

### clinvar.scan_candidates

Review `candidates_by_evidence_group` for calls, quality, IDs, match
basis and review status. Check warnings, coverage and review counts in
`candidate_review_groups`.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `common_frequency_min` (number [0, 1] = 0.01); `rare_frequency_max` (number [0, 1] = 0.001); `agi_path` (path, session); `db` (path, session); `output` (path); `genome_build` (string, default GRCh38, session); `agi_id` (string, session); `cursor` (string); `evidence_groups` (array of clinvar_p_lp | clinvar_conflicting | clinvar_vus | clinvar_risk_association_protective | clinvar_drug_response | clinvar_benign); `force` (boolean, default false).

- The default includes P/LP, conflicting, VUS, risk/association/protective,
  drug response and benign groups. `summary.selected_candidate_variants`
  counts distinct alleles. One allele can appear in several groups.
- `summary.group_rows` tracks rows across groups. Each group has `selected`,
  zero-based `offset` and `emitted` counts. `how_to_select` starts that
  group at zero. Follow `continue_candidate_inventory` until `remaining`
  is zero, including when continuing a health overview.

## Interpretation Rules

- Review zygosity, inheritance, gene–disease evidence, frequency and
  source quality before interpreting pathogenic or likely pathogenic
  labels. A heterozygous finding alone cannot establish carrier status.
  Use `phenotype.plan_risk_investigation` with
  `investigation_type="carrier_review"` and check its evidence gates.
- Preserve uncertainty for VUS, conflicts and weak reviews. Common
  associations rarely determine personal risk. Drug response requires
  pharmacogenomic guideline context.
- Consult other capabilities for independent evidence before concluding.
  Keep personal inventories local. Send only selected public targets to
  Journal source-review memory.
