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

Use this skill when the user asks what changed for their genome since an
earlier reading, or whether a refreshed ClinVar library changes anything for
them.

## Goal

Tell the person which ClinVar classifications of variants they carry moved
between two named ClinVar library versions, and say plainly when nothing could
be compared yet.

> **Convention:** See `skills/conventions/context-routing.md`.
> **Convention:** See `skills/conventions/evidence-quality.md`.

## Contract

- A finding snapshot holds the ClinVar classification and review status of
  every ClinVar record the approved Active Genome Index carries, with the
  ClinVar library and `library_version` (the ClinVar release date) it was read
  from. Snapshots belong to one genome, are read only through an Active Genome
  Index this session has approved, and are removed with that genome.
- The order of work is: `evidence_updates.record_finding_snapshot`, then a
  library refresh the user approves (`genomi.install` with
  `{"libraries": "clinvar-grch38"}` or `clinvar-grch37`), then
  `evidence_updates.compare_finding_snapshot`, then record again to move the
  baseline forward. Comparing never records a snapshot.
- `comparison_state` is one of:
  - `changes_found`: at least one carried record differs. `earlier_snapshot`
    and `current_reading` name both library versions.
  - `no_changes_found`: the two readings differ in library version or Active
    Genome Index revision and no carried record differs.
  - `library_unchanged_since_snapshot`: the installed library is the version
    the snapshot was read from, so nothing was compared. This is not "no
    changes"; the library has to be refreshed first. When an older snapshot
    from a different version exists, `next_actions` names it.
  - `no_earlier_snapshot`: nothing has been recorded for this genome yet.
- Change lists, each row identified by `clinvar_id`, position, alleles, `rsid`,
  `genes`, `conditions`, and the person's `genotype`:
  - `reclassified`: `clinical_significance` changed. `from` and `to` each carry
    the classification and its ClinVar `review_status`.
  - `review_status_changed`: same classification, different review status.
  - `newly_matched`: carried record present now and absent from the snapshot.
  - `no_longer_matched`: record in the snapshot and absent now.
- `change_counts` counts every change kind and `unchanged` over all carried
  records. `change_counts_by_evidence_group` counts moves between the
  `clinvar.scan_candidates` evidence groups, and
  `pathogenic_classification_change_count` counts changes that enter or leave
  pathogenic or likely pathogenic.
- Each change list holds at most `limit` rows, pathogenic, conflicting, and
  uncertain classifications first. `truncated_change_lists` names the lists
  that stopped at the limit; the counts stay complete.
- `active_genome_index_changed_since_snapshot` is true when the genome was
  parsed again after the snapshot. Changes then reflect the new parse as well
  as the library.
- A ClinVar record that ClinVar replaced with a new variation ID appears once
  under `no_longer_matched` and once under `newly_matched`.
- `tracked_sources` lists what is compared across versions (ClinVar).
  `untracked_sources` lists finding families that are not, with the reason:
  pharmacogenomic guideline results are read live without a pinned release,
  and the curated health-marker catalog carries no version. A `source` outside
  `tracked_sources` returns `out_of_scope_for_input`.
- Without the build-specific ClinVar library the tools return
  `status="requires_library_install"`; that is a setup gap, not a comparison.

## Answering

Lead with classifications that entered or left pathogenic or likely
pathogenic, then conflicting and uncertain ones, then the counts for the rest.
State both ClinVar versions. Give each reclassification as from and to with
the review status on each side; a classification backed by a single submitter
or no assertion criteria is weaker than one with multiple submitters or expert
review. A reclassification is a change in a public database label: follow it
with `variant.gather_allele_context` before saying what it means for the
person, and recommend clinical confirmation for anything that would change
care.

## Tools

### evidence_updates.record_finding_snapshot

Record the ClinVar classifications of the variants an approved Active Genome Index carries, with the ClinVar library version they were read from, as the baseline for later comparison.

**Params**: `agi_path` (path, taken from the session when omitted); `source` (string, one of clinvar, default clinvar).

**Use when**: Before the user refreshes the ClinVar library, or after reporting a comparison, so the next refresh has a baseline to compare against.

**Not for**: Reporting what changed (`evidence_updates.compare_finding_snapshot`). Listing or triaging ClinVar candidates (`clinvar.scan_candidates`).

**Example prompts**: Remember my ClinVar results so you can tell me what changes later. Save a baseline before updating ClinVar.

**Result semantics**: `snapshot_state` is `snapshot_recorded`, or `snapshot_already_recorded` when the latest snapshot was read from the same library version and Active Genome Index revision. `finding_snapshot` names the library, its version, and how many carried ClinVar records were stored.

### evidence_updates.compare_finding_snapshot

Compare the ClinVar classifications an approved Active Genome Index carries today against a recorded finding snapshot and report reclassified, newly matched, and no longer matched variants with both ClinVar library versions.

**Params**: `agi_path` (path, taken from the session when omitted); `source` (string, one of clinvar, default clinvar); `finding_snapshot_id` (string); `limit` (integer, default 25).

**Use when**: The user asks what changed for them since last time, or whether a ClinVar update reclassified any variant they carry.

**Not for**: A first read of the genome (`clinvar.scan_candidates`, `health_markers.scan_markers`). Changes in medication guidance or health-marker evidence, which are not tracked across versions.

**Example prompts**: What changed for me since last time? Did the new ClinVar release reclassify any of my variants? Is anything I carry newly pathogenic?

**Result semantics**: Read `comparison_state` first. Only `changes_found` and `no_changes_found` are comparisons between two readings; `library_unchanged_since_snapshot` and `no_earlier_snapshot` mean no comparison was possible yet.

