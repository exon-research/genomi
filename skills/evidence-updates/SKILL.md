---
name: evidence-updates
description: |
  Record what a personal genome's ClinVar classifications read today and report
  what changed after the ClinVar library is refreshed: reclassified variants,
  newly matched variants, and variants no longer matched. Use for "what changed
  for me since last time?" and "did the ClinVar update affect my results?".
tools:
  - genomi.check_libraries
  - genomi.install
  - evidence_updates.record_finding_snapshot
  - evidence_updates.compare_finding_snapshot
mutating: true
---

# Evidence Updates

Compare ClinVar variation-level records carried by one approved genome
across two dated releases. A record aggregates assertions about a variant.
Its condition list does not establish a separate classification for each
condition.

> **Convention:** See `skills/conventions/context-routing.md`.
> **Convention:** See `skills/conventions/evidence-quality.md`.

## Comparing releases

1. Use `evidence_updates.record_finding_snapshot` before a refresh. Each
   baseline belongs to the approved genome and is removed with it.
2. With user approval, refresh the build-specific library through
   `genomi.install` using `clinvar-grch38` or `clinvar-grch37`.
3. The comparison action on a recorded baseline names its genome and
   `finding_snapshot_id`. A fresh `evidence_updates.compare_finding_snapshot`
   request without a baseline ID selects the latest reading for that genome.
   Comparing leaves it intact. Record again only when ready to move the
   baseline forward.

A comparison needs one sample and a complete parse. An untracked source,
missing library, unavailable release date or inconsistent record identity
leaves the comparison unassessed. Use the envelope for the specific gap.
A changed sample revision can also affect matches.

## Reading the evidence

- `no_earlier_snapshot` means a baseline is needed. For
  `library_unchanged_since_snapshot`, an older baseline may be available in
  `next_actions`. Only `no_changes_found` reports a completed comparison
  with no observed changes.
- For `changes_found`, state both releases. Report the old and new
  classification and review status of each `reclassified` record.
  `pathogenic_classification_change_count` counts paired classifications
  crossing into or out of pathogenic or likely pathogenic. Review-only,
  context-only, newly matched and lost records have separate counts.
- For a current match, `support_status` describes the sample call. Read
  depth, genotype quality and filter alongside `current_call_thresholds`.
  A public reclassification can coexist with weak or unknown sample support.
- A reclassification can also carry `review_status_also_changed`. Count the
  variation once. For an exact call, `alt_allele_count` gives the target
  dosage. When available, `allele_depths` gives target reads and the sum
  across all alleles for each depth field. The signed fraction difference
  compares AD with ADALL within this call. It measures sensitivity to the
  read set and does not establish pathogenicity.
- A condition name or database identifier can change without a change in
  classification. A missing identifier field in an older baseline is counted
  as untracked in `condition_identifier_coverage`. Restrict conclusions to
  the reported `compared_fields`.
- A condition, gene or genotype change appears on the affected sides of a
  row. `context_changed` holds these changes when classification and review
  status stayed the same. A replacement variation ID produces a lost match
  and a new match. Neither establishes a change in the person's DNA.
- `genotype_coverage` counts each paired record once. `compared` means the
  alleles were resolved. A missing ALT list may still leave ploidy, phase,
  reference copies and repeated alleles measurable (`copy_pattern_only`).
  `partial_with_target_dosage` also compares the target allele count.
  `untracked` means neither call pattern nor dosage could be compared.
  A partial or untracked comparison cannot establish genotype stability.
- Counts cover the whole comparison. Follow the returned `next_actions`
  parameters for another page when `truncated_change_lists` is present.
  The cursor is bound to that baseline, sample, evidence, page size and
  current call thresholds. Start a new comparison to change those thresholds.
  Overlapping or conflicting calls can leave support unknown even when the
  public record is an exact match.
- Use the row's alleles and build with `variant.gather_allele_context` for a
  personal follow-up. Distinguish the sample match from ClinVar's aggregate
  label and recommend clinical confirmation for decisions about care.

## Tools

### evidence_updates.record_finding_snapshot

**Use when**: Before the user refreshes the ClinVar library, or after reporting a comparison, so the next refresh has a baseline to compare against.

**Params**: `agi_id` (string, session); `agi_path` (path, session); `source` (string, default clinvar).

**Not for**: Reporting what changed (`evidence_updates.compare_finding_snapshot`). Listing or triaging ClinVar candidates (`clinvar.scan_candidates`).

**Example prompts**: Remember my ClinVar results so you can tell me what changes later. Save a baseline before updating ClinVar.

**Result semantics**: `snapshot_state` is `snapshot_recorded`, or `snapshot_already_recorded` when the latest snapshot was read from the same library version and Active Genome Index revision. `finding_snapshot` names the library, its version, and how many carried ClinVar records were stored.

### evidence_updates.compare_finding_snapshot

**Use when**: The user asks what changed for them since last time, or whether a ClinVar update reclassified any variant they carry.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `agi_id` (string, session); `agi_path` (path, session); `source` (string, default clinvar); `finding_snapshot_id` (string); `limit` (integer [1, 100] = 25); `cursor` (string).

**Not for**: A first read of the genome (`clinvar.scan_candidates`, `health_markers.scan_markers`). Changes in medication guidance or health-marker evidence, which are not tracked across versions.

**Example prompts**: What changed for me since last time? Did the new ClinVar release reclassify any of my variants? Is anything I carry newly pathogenic?

**Result semantics**: Read `comparison_state` first. Only `changes_found` and `no_changes_found` are comparisons between two readings; `library_unchanged_since_snapshot` and `no_earlier_snapshot` mean no comparison was possible yet.

