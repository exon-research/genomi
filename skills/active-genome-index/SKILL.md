---
name: active-genome-index
description: |
  Register, parse, and digitize private genome source files into a local Active Genome Index and
  supporting evidence stores. Use for registration or work on an approved index from VCF/gVCF, BAM/CRAM, paired FASTQ,
  genome.computer .genome/1.0 bundle, 23andMe raw genotype export, AncestryDNA raw genotype export, MyHeritage raw
  genotype export, FamilyTreeDNA Family Finder export, Living DNA autosomal export, supported source zip/tar,
  or an existing Active Genome Index. For direct local file comparisons in Python see the Genomi skill.
tools:
  - genomi.describe_context
  - active_genome_index.approve_access
  - active_genome_index.select_user
  - active_genome_index.assign_user_genome
  - genomi.parse_source
  - active_genome_index.rename_user
  - active_genome_index.set_default_user
  - active_genome_index.clear_default_user
  - active_genome_index.summarize
  - active_genome_index.classify_callset_qc
  - active_genome_index.query_records
  - active_genome_index.join_sites
  - active_genome_index.classify_genotype_support
  - active_genome_index.classify_region_callability
  - active_genome_index.clear_selection
  - active_genome_index.revoke_access
  - active_genome_index.list
  - active_genome_index.list_privacy_activity
  - active_genome_index.migrate
  - active_genome_index.archive_originals
  - active_genome_index.extract_originals
  - active_genome_index.verify_integrity
  - active_genome_index.collect_archive
  - active_genome_index.export_backup
  - active_genome_index.verify_backup
  - active_genome_index.restore_backup
  - active_genome_index.prepare_transfer
  - active_genome_index.export_transfer
  - active_genome_index.restore_transfer
  - active_genome_index.inspect_reads
  - active_genome_index.reanalyze
  - active_genome_index.move_originals
  - active_genome_index.remove
mutating: true
---

# Active Genome Index

Use this skill to import genome files and work with private sample evidence.
Consult the relevant evidence skill before interpreting health implications.

> **Convention:** See `skills/conventions/context-routing.md` and `skills/_output-rules.md`.

## Contract

- Each successful import creates or reuses one index for one sample. A user
  can own multiple indexes and select one. Nicknames identify users.
- `GENOMI_HOME` retains the index. After import, normal queries use the
  index and hide original paths. A default selection identifies a profile.
  Access requires a source supplied or an index approved in this session.

## Supported Sources

- VCF/gVCF callsets, including Nebula, Dante Labs and Sequencing.com.
  Check the available quality fields and reference blocks before claiming coverage.
- BAM and CRAM alignments need a matching local reference FASTA for calling.
- Supply both paired FASTQs as group members with a substantial small-variant
  callset or its approved base snapshot and a matching local FASTA. Check
  the retention receipt for repeat observations, ClinVar scope, genome-wide
  base counts and exceptional samples. Query counts with region callability.
  Read counts may include overlapping mates and cannot replace calls.
  Standalone FASTQ or sparse
  callsets need local alignment tools (`wgs-alignment`). Supply R1 for
  automatic R2 detection on a standalone import.
- GRCh37 consumer genotypes from 23andMe, AncestryDNA, MyHeritage,
  FamilyTreeDNA Family Finder and Living DNA. Keep the original header and
  provider filename, including the Family Finder build marker.
- genome.computer `.genome/1.0` directory or archive with manifest, schema
  and partitioned variants. Supported compressed and archived deliveries
  can be supplied directly.

## Cross-Capability Synthesis

Consult relevant complementary evidence before concluding a question is unresolved.

## Tools

### active_genome_index.approve_access

**Use when**: The user has approved, in this chat, reading a previously parsed genome. A source path supplied in this chat is already approved by `genomi.parse_source`.

**Params**: `approved_by_user` (boolean, required); `agi_id` (string, session); `source` (path, session); `user_id` (string, session); `nickname` (string, session); `reason` (string); `read_targets` (object); `confirm_public_lookups` (boolean); `public_lookup_request_sha256` (string).

**Result semantics**: Where the host can prompt its user, Genomi puts the approval to the person there before recording it, as it does a genome file named to `genomi.parse_source`, `assign_user_genome` or a restore: `approval_declined_by_person` and `approval_not_answered_by_person` mean it was not given, so do not call again unless the person asks. Approval lasts for this session and covers the one resolved Active Genome Index. Each approval states the session's limits afresh. When it drops a limit an earlier approval set, the result lists it in `session_limits_removed`.

When the person approves reading only for named genes or variants, pass `read_targets` with up to 10 `genes`, 100 `rsids` and 100 exact `alleles` (`chrom`, `pos`, `ref`, `alt`). `variant.resolve` with one of those `rsid` values or alleles, and `variant.find_gene_variants` with only those `genes`, read the genome. Any other operation that needs the genome returns `outside_approved_read_targets`, and one that can answer from public sources does so and reports `genome_not_read`. The limit covers every genome read in this session, whichever genome a call names, and stays through selecting, parsing, restoring or revoking a genome until the person's next approval. The genome's journal stays open and leaves earlier genome evidence links out of what it returns.

When the person wants to approve each lookup that leaves this computer, pass `confirm_public_lookups`. An operation that contacts a network source is then refused with `public_lookup_approval_required` and the exact `public_lookup` it would send: the operation, its parameters and its sources. Show that to the person. After they approve it, call this tool with `public_lookup_request_sha256` and repeat the same call. One approval sends that request once. Lookups stay held until the person's next approval says otherwise. In a chat with no genome, pass `confirm_public_lookups` alone. A read limit already set in the chat stays.

### active_genome_index.revoke_access

**Use when**: The user withdraws approval to read their genome in this chat.

**Params**: `agi_id` (string, session).


**Params**: `agi_id` (string, session).

### active_genome_index.clear_selection

**Use when**: The user wants to stop using the selected genome and continue with public evidence only.

**Params**: `forget_active_genome_indexes` (boolean, default false).


**Params**: `forget_active_genome_indexes` (boolean, default false).

### active_genome_index.query_records

**Use when**: You need the sample records behind a set of loci or intervals to apply your own research criteria.

**Params**: `regions` (array of string, required); `mask` (object); `agi_id` (string, session); `agi_path` (path, session); `genome_build` (string, default auto, session).

**Example prompts**: Which calls overlap these intervals, and what do their phase and read-depth fields show?

**Result semantics**: Pass `{"regions":["1:401","2:700-750"]}` for one single-sample VCF or gVCF. Coordinates are 1-based and inclusive. `regions` preserves input order, repeats and empty groups. Each group contains the overlapping indexed `records` in coordinate order, including filtered calls, no-calls, and reference blocks. Use `record_offset` with `agi_snapshot_id` to identify repeated observations. `sample` holds FORMAT values such as GT, PS and AD as strings. `allele_counts` follows REF then each ALT in order. A null count vector means the genotype was unresolved. Counts describe the call before quality checks.

Supply `"mask":{"bed":"confidence.bed.gz","genome_build":"GRCh38"}` to measure the union of BED intervals on that assembly. If the sample assembly was assumed, supply the confirmed sample `genome_build` separately. `mask_covered_bases` and `mask_overlap` apply separately to the requested region and to each entire record. An `indexed_reference_run` may combine adjacent reference blocks with identical quality fields. `reference_anchor_only` limits evidence to the anchor of an uncarried ALT. Coverage uses these indexed spans. Mask overlap alone cannot establish a reference genotype. Split large requests at 500 regions or 5,000 overlaps.

### active_genome_index.join_sites

**Use when**: You want a local table of sample calls beside every row of an annotation file, interval list or scoring panel.

**Params**: `sites` (string, required); `genome_build` (string, required, one of GRCh37 | GRCh38 | hg19 | hg38); `output` (string, required); `columns` (object); `mask` (object); `overlaps_only` (boolean, default false); `agi_id` (string, session); `agi_path` (path, session).

For Python in an approved session, use `from genomi.tables import GenomeTables` and
`with GenomeTables() as genome:`. Iterate `genome.join_sites(sites, genome_build=...)`
inside the block. `sites` can be a path or an iterable of dictionaries. The returned
table keeps the operation response in `.result`.

**Example prompts**: Which rows in my panel have usable observations? Which records overlap a different allele at the same position?

**Result semantics**: Supply a new output path for sensitive JSON Lines. For a sites-only VCF use
`{"sites":"annotations.vcf.gz","genome_build":"GRCh38","overlaps_only":true,"output":"hits.jsonl"}`.
For a tab-separated file map coordinate columns, for example
`{"sites":"weights.tsv","columns":{"chrom":"hm_chr","pos":"hm_pos"},"genome_build":"GRCh38","output":"rows.jsonl"}`.
Keep effect alleles in the original columns. Only map `ref` and `alt` for genomic REF and ALT.
Set `mask` as for `query_records` to measure whole-span coverage.

Each line has `site_number` (1-based data row), `site` (original fields as strings)
and `records` as in `query_records`. Check `joined_sites_export` for row count and SHA-256.
A TSV site covers its position through `end`, otherwise its REF span or a single base.
Blank, dot or NA coordinates are unplaced. With `overlaps_only`, check counts for omitted sites.
A site can overlap up to 5,000 records. Sites can repeat.

For literal A/C/G/T alleles, `allele_links` pairs 1-based site and sample ALT indexes.
`basis` distinguishes exact matches from shared suffix then prefix removal with
a retained anchor. There is no reference-based realignment. Inspect `copies` (null for
unresolved GT), phase, filters and other calls before interpreting a link.
An empty record group does not establish a reference call.

### active_genome_index.classify_genotype_support

**Use when**: Check genotype support for one exact allele or several alleles in the same genome.

**Params**: `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `min_read_depth` (integer [1, 255] = 10); `min_reference_pairs` (integer [1, 128] = 5); `min_reads_per_direction` (integer [1, 255] = 2); `db` (path, session); `agi_id` (string, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `reference_fasta` (path, session); `min_depth` (integer [1, 1000000] = 10); `min_gq` (integer [1, 999] = 20); `alleles` (array of object). Supply exactly one group (chrom, pos, ref, alt or alleles).

**Example prompts**: Which of these alleles have enough genotype support in my genome?

**Result semantics**: Supply one locus or up to 100 loci with literal DNA bases in `alleles`. A panel returns `results` in input order, including repeats. Each row carries its own `support_status`, `evidence_class` and observation. Quality thresholds and the genome snapshot apply to every row.

### active_genome_index.classify_region_callability

**Use when**: A negative, reference, absent-marker, or no-variant claim depends on whether the region was callable.

**Params**: `region` (string, required); `db` (path, session); `agi_id` (string, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `min_depth` (integer, default 10); `min_genotype_quality` (integer, default 20, at least 0); `min_covered_fraction` (number, default 0.95); `limit` (integer, default 5000).

**Example prompts**: Can this region support saying a variant was absent?

**Result semantics**: Returns callability_status and support for negative/reference wording; the host agent writes the claim.

### active_genome_index.classify_callset_qc

**Use when**: Use before broad Active Genome Index claims when the agent needs callset shape, QC fields, and absence-claim boundaries.

**Params**: `min_depth` (integer [1, 1000000] = 10); `min_genotype_quality` (integer [1, 999] = 20); `db` (path, session); `agi_id` (string, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `scan_records` (integer, default 1000).

### active_genome_index.summarize

**Use when**: The agent needs a compact status check for an Active Genome Index before deciding whether parsing, library-scoped evidence materialization, or evidence refresh is needed.

**Params**: `agi_path` (path, session); `db` (path, session).

**Example prompts**: What Active Genome Index context is active?

**Result semantics**: Summarizes local Active Genome Index and evidence artifact state; it does not parse new input or perform interpretation.

### active_genome_index.assign_user_genome

**Use when**: A genome source or existing genomi agi should belong to a named user/profile.

**Params**: `user_id` (string); `nickname` (string); `agi_id` (string, session); `source` (path); `set_active` (boolean, default true); `set_default_user` (boolean, default false); `db` (path); `shared_db` (path); `agi_path` (path, session); `matches` (path); `reference_fasta` (path); `genotype_reference_fasta` (path); `genome_build` (string).

**Not for**: Parsing a source into a complete Active Genome Index; use genomi.parse_source when digitization is needed.

**Example prompts**: Assign this VCF to Alice.

**Result semantics**: Links user metadata to genomi agi metadata. Supplying a source path grants scoped session access to that source's resolved Active Genome Index.

### active_genome_index.clear_default_user

**Use when**: The user no longer wants any user/profile auto-selected by default.

**Params**: none.

**Example prompts**: Stop auto-selecting the default user.

**Result semantics**: Clears default=true from all known users; session selections and artifacts remain.

### active_genome_index.list

List users and Active Genome Index records.

**Params**: none.

**Use when**: The user asks what AGIs or users exist, or gives a vague AGI lifecycle request that needs disambiguation before selecting exact records.

**Result semantics**: Returns structured `users` and `active_genome_indexes`; AGI records include IDs, hashes, names, typed source references, source metadata, linked users, readiness, and artifact availability. It does not approve private reads.

### active_genome_index.list_privacy_activity

**Use when**: The person asks what they approved, what left this computer, or what Genomi looked up for them.

**Params**: `limit` (integer [1, 500] = 50).

**Result semantics**: `privacy_activity` lists events newest first. `genome_access_approved` names the index and its `basis` (`approval_given`, `genome_source_supplied`, `backup_restored` or `reanalysis_confirmed`), with `read_target_counts` and `public_lookups` when the approval was limited. `genome_access_revoked` names the index and its `basis` (`approval_withdrawn`, `selection_cleared`, `genome_removed` or `index_replaced`). `public_lookups_held_for_approval` marks a chat with no genome that holds each lookup. `public_lookup_approved` and `public_lookup_run` name the operation and the `sources` it may reach; a run is listed before it is sent and says whether `approval` was for `this_request` or `not_required`. `public_lookup_failed` follows a run whose call ended in an error, with the error code as `outcome`. `approval_confirmed_by_person` follows an approval the person accepted in the host's own prompt, with `asked` as `genome_access`, `genome_file`, `public_lookup` or `public_lookups_held`; an approval without it rests on the agent's statement. `in_this_chat` marks this chat's events. No request, result or digest of one is kept. `events_kept` counts the events on this computer.

### active_genome_index.migrate

Upgrade an approved immutable snapshot from its stored evidence without reopening genome sources.

**Params**: `agi_snapshot_id` (string, required).

Use the selected snapshot ID when Genomi reports a supported upgrade. An unsupported or incomplete snapshot may require a new source import. No original paths are needed for a supported upgrade.

### active_genome_index.archive_originals

Preserve all explicitly selected originals of an approved compact snapshot for byte-exact recovery.

**Params**: `agi_snapshot_id` (string, required); `sources` (registered_originals or array of string, required); `confirmed_by_user` (boolean, required).

Confirm complete storage and the exact inputs. Supply all paths including both mates, or use `registered_originals` only after approval for the entire registered set including moved files. Already compressed inputs can need roughly their current size again.

### active_genome_index.extract_originals

Restore the approved archived originals into a new private directory and verify their content.

**Params**: `agi_snapshot_id` (string, required); `destination` (path, required); `confirmed_by_user` (boolean, required).

Confirm the destination and that the user wants plaintext originals. Use a new directory. Compare the verified count with the archived input count.

### active_genome_index.verify_integrity

Verify stored evidence counts, integrity and original-byte recovery for the approved active snapshot.

**Params**: `agi_snapshot_id` (string, required).

Use before relying on a local archive or planning to move data to a new machine. Distinguish a verified analytical snapshot from verified original bytes. File presence alone is insufficient. This check makes no clinical inference.

### active_genome_index.collect_archive

Preview or permanently remove unreferenced archive objects across this Genomi home with explicit consent.

**Params**: `confirmed_by_user` (boolean, required); `dry_run` (boolean, default true).

Obtain permission for a home-wide inventory. Start with the default preview. Only run with dry_run=false after the user approves permanent removal of the unreferenced objects. The preview can include the only remaining archive of a removed AGI. All remaining archived AGIs require current-session approval.

### active_genome_index.export_backup

Export an approved AGI and its retained originals, when archived, to a new private local backup.

**Params**: `agi_snapshot_id` (string, required); `destination` (path, required); `confirmed_by_user` (boolean, required); `include_personal_evidence` (boolean, default false).

Confirm a new local path ending in .agi. A backup contains sensitive personal data without encryption. Keep the returned SHA-256 separately. Allow temporary disk space for the snapshot.

### active_genome_index.verify_backup

Verify the supplied local AGI backup and compute its SHA-256 digest without selecting it.

**Params**: `backup` (path, required); `sha256` (string).

Supply the saved SHA-256 to check the intended backup. Computing a fresh digest alone cannot establish origin. Verification uses private temporary storage.

When verification returns `upgraded_from_schema_version`, it checked the
original package and rebuilt its index in temporary storage. The package
`sha256` still identifies the original file. `backup_agi_snapshot_id` and
`backup_agi_artifact_sha256` describe the enclosed index. `agi_snapshot_id`
and `agi_artifact_sha256` identify the current revision that restoration
will register. The same upgrade applies when receiving an encrypted transfer.
A positive `revised_measurements` means that one or more retained calls had a
depth or quality correction. Recheck dependent observations before reuse.
Keep the original backup even if a conversion fails.

### active_genome_index.restore_backup

Restore a verified local AGI backup into the confirmed profile without importing session grants.

**Params**: `backup` (path, required); `sha256` (string, required); `user_nickname` (string, required); `confirmed_by_user` (boolean, required); `evidence_bundle` (path); `evidence_bundle_sha256` (string).

Supply the expected digest, the confirmed profile nickname and a backup explicitly selected for this session. Restoration selects a new local snapshot and grants access in this session only.

### active_genome_index.prepare_transfer

On the receiving computer, return the public age recipient for this Genomi home.

**Params**: none.

### active_genome_index.export_transfer

On the sending computer, confirm the selected snapshot, local .agi.age path and exact public recipient from the receiver. Use a new file by default. Set `overwrite_file_confirmed_by_user` only after separate confirmation to replace the existing file at that path permanently. A copy contains sensitive indexed observations, including retained read evidence, without archived originals.

**Params**: `agi_snapshot_id` (string, required); `destination` (path, required); `confirmed_by_user` (boolean, required); `recipient` (string, required); `overwrite_file_confirmed_by_user` (boolean, default false); `include_personal_evidence` (boolean, default false).

When the genome's journal has entries, the result reports `journal_entry_count`, `journal_file_name` and `journal_sha256` for a second encrypted file written beside the index. Tell the user it holds their reported facts and investigation notes, and that it is optional to send.

Check that the export completed and reports a digest for each file you send. A failed second write triggers an attempt to roll back the first. After interruption, keep the last verified pair and export to a new path if either digest differs.

Give the user each ciphertext SHA-256 separately. Only transfer the encrypted files through a user-approved channel. For Muse, explain that restoring places the decrypted index on the user's cloud VM.

### active_genome_index.restore_transfer

Confirm the encrypted file, the sender's SHA-256 obtained independently of the file and the destination profile. Use the same profile on return. Restoration selects the copy for this session. Verify it with `active_genome_index.summarize`. To copy back, reverse the roles and prepare the receiving computer's own recipient.

**Params**: `backup` (path, required); `sha256` (string, required); `user_nickname` (string, required); `confirmed_by_user` (boolean, required); `replace_agi_snapshot_id` (string); `overwrite_index_confirmed_by_user` (boolean, default false); `journal` (path); `journal_sha256` (string); `evidence` (path); `evidence_sha256` (string).

To continue the sender's investigations, pass the journal file sealed with this index as `journal` with its `journal_sha256`. The result reports `journal_entry_count` and `journal_entries_added`. When the restore replaces an index, the replaced index's journal entries are kept and counted in `journal_entries_kept_from_replaced_index`.

Journal entries follow the restored index even if the session selects another profile during import. Check the returned `agi_id` and `agi_snapshot_id` before continuing. A journal warning means the index was restored but some entries may still be on the sender or in the earlier index. Confirm approval and follow the recovery instruction in the warning.

By default the previous index stays alongside the copy. To replace it, get approval for the receiving profile's selected index in this session. Separately confirm replacement of that profile's exact `active_agi_snapshot_id` from `genomi.describe_context`. Pass it as `replace_agi_snapshot_id` with `overwrite_index_confirmed_by_user=true`. Report `previous_agi_id` for recovery. To reselect it, use `active_genome_index.assign_user_genome` with that ID and the same nickname. Access requires session approval.

### active_genome_index.inspect_reads

Inspect retained target reads, exceptional read starts or archived alignments over up to 1,000 bases. Use region `unmapped` for unplaced examples.

**Params**: `agi_snapshot_id` (string, required); `member` (integer, required, at least 0); `region` (string, required); `min_pairs_per_tract` (integer [1, 128] = 3); `min_fraction_per_tract` (number [0, 0.5] = 0.25); `min_combined_fraction` (number [0, 1] = 0.75); `compare_thresholds` (boolean, default true); `limit` (integer [1, 500] = 50); `reference_fasta` (path).

Use 1-based inclusive coordinates and the approved member (0 for single inputs). FASTQ mates vote once. CFTR `repeat_review` checks all retained spanning pairs across quality windows regardless of example limit. Inspect `repeat_review.sensitivity` for threshold-dependent candidates. Supply local FASTA for archived CRAM. Primary alignment counts include duplicates and failed QC. Confirm genotypes clinically.

### active_genome_index.reanalyze

Recompute a new AGI from the approved complete archive using local temporary files, preserving the previous snapshot. Supply a matching local FASTA for read inputs.

**Params**: `agi_snapshot_id` (string, required); `confirmed_by_user` (boolean, required); `reference_fasta` (path).

Request only when the user wants a fresh interpretation of the archived input files by the current parsers or callers. The operation requires temporary space for the files and processing. For a new question about already indexed calls, use the evidence tools directly.

### active_genome_index.move_originals

Move explicitly selected originals to Genomi storage after a complete import.

**Params**: `agi_snapshot_id` (string, required); `sources` (array of string, required); `confirmed_by_user` (boolean, required).

**Use when** the user has confirmed the specific originals to move and the
current session has access to that snapshot. Offer keeping the files in place
or moving them. Keeping them in place requires no call. Include both paths for
paired reads. Import consent and same-sample confirmation do not authorize a move.

**Result semantics** report the number moved. Moves require the same filesystem
and a vacant destination. Index removal preserves the originals.

### active_genome_index.remove

Remove confirmed Active Genome Index records, user/profile records, and
Genomi-owned AGI artifacts.

**Params**: `confirmed_by_user` (boolean, required); `agi_id` (string); `agi_ids` (array of string); `user_id` (string); `user_ids` (array of string); `nickname` (string); `nicknames` (array of string); `source` (path); `sources` (array of string); `remove_artifacts` (boolean, default true). Input constraint: provide at least one of these requirement groups: agi_id; agi_ids; user_id; user_ids; nickname; nicknames; source; sources.

**Use when**: The user has confirmed the exact AGI and/or user/profile record(s)
to remove.

**Result semantics**: AGI targets remove the targeted AGI registry/session
record, session access grant, user/profile AGI links, and Genomi-owned run
artifacts. User targets remove user/profile metadata and default/session user
selection; linked AGIs remain unless the same confirmed call also targets those
AGIs. The original intake source and shared evidence database are not deleted.

### genomi.parse_source

Import a local path or combine files from the same individual into one Active Genome Index. Supply only the paths approved for this session. Use the known profile nickname when importing into an existing profile.

**Params**: `source` (string or object, required); `db` (path); `shared_db` (path); `limit_workspace_to_input` (boolean, default false); `storage_mode` (string, one of compact | complete, default compact); `source_evidence_db` (path); `reference_fasta` (path); `auto_reference_fasta` (boolean, default true); `genome_build` (string, default auto); `max_records` (integer); `parallel_workers` (integer); `force` (boolean, default false); `user_nickname` (string, session); `set_default_user` (boolean, default false).

For a single file, pass `{"source":"/data/calls.vcf.gz"}`. For several files, pass a group such as

```json
{
  "source": {
    "members": [
      {"path": "/data/calls.vcf.gz", "role": "small_calls"},
      {"path": "/data/reads.cram", "role": "alignment"}
    ]
  },
  "genome_build": "GRCh38",
  "reference_fasta": "/data/reference.fa"
}
```

Each member needs a `path`. Optional `role` values are `small_calls`, `copy_number`, `structural`, `alignment`, `reads_1`, `reads_2`, `array` and `genome`. Use the same `pair` label for paired FASTQ mates. Set `source.confirm_same_sample` to `true` only when the user has explicitly confirmed the files belong to the same sample. It defaults to `false`. Check `identity_check`, the member summaries and readiness before interpreting results.

For incremental import add `source.base_agi_snapshot_id` to the group and submit only new files in `members`. The base must be the approved complete selection. The new revision preserves earlier evidence. Select the original profile if ownership is unclear.

`storage_mode` defaults to `compact`. Use `complete` only if the user explicitly requests a recoverable archive and understands the extra space. A complete extension needs a complete parent. An existing compact snapshot can be archived with its exact originals. Check `preservation`, `intake_source.availability` and the readiness of the selected snapshot separately. Storage mode never authorizes moving or deleting files.

### active_genome_index.rename_user

**Use when**: The user wants to rename a person/profile.

**Params**: `new_nickname` (string, required); `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Example prompts**: Rename this user to Alice.

**Result semantics**: Updates one user nickname. Active Genome Index artifact IDs are unchanged.

### active_genome_index.select_user

**Use when**: The user names a person/profile and the agent needs to make that user's selected Active Genome Index the session metadata context.

**Params**: `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Why necessary**: Selecting another user should be metadata-only until active_genome_index.approve_access grants access to that user's selected Active Genome Index.

**Example prompts**: Use Alice's genome context.

**Result semantics**: Sets the selected user and selected Active Genome Index metadata; private reads still require scoped current-session approval, including for the default user.

### active_genome_index.set_default_user

**Use when**: The user wants one profile's selected Active Genome Index selected as metadata by default in every session.

**Params**: `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Why necessary**: Default selection identifies one profile without selecting every genome or user; it does not grant private read access.

**Example prompts**: Make Alice the default user.

**Result semantics**: Sets exactly one default user for metadata selection. The selected Active Genome Index requires explicit approval in every session before private reads.

## Selection Notes

- Inspect session metadata with `genomi.describe_context`. For a nickname,
  call `active_genome_index.select_user`. Get session approval before reading
  an imported index, then call `active_genome_index.approve_access`.
- Reuse the complete matching index. Call `genomi.parse_source` for new
  sources or incomplete indexes. Reserve `max_records` for explicit sampling.
- Poll `in_progress` jobs by ID with `genomi.check_background_job`.
  For `requires_library_install`, explain the missing scope and ask first.
- Load the relevant skill and use `genomi.invoke` for interpretation.

## Boundaries

- Raw genome source files stay local.
- Durable Active Genome Index records in `GENOMI_HOME` become readable only when the session
  explicitly approves the resolved `agi_id` or supplies its source path. Default
  user selection is metadata-only.
- VCF/gVCF parsing does not import public sources or build whole-callset static
  artifacts. Use focused tools such as `clinvar.match_variants`,
  `active_genome_index.classify_genotype_support`, or
  `region.retrieve_features` when that evidence is needed. BAM
  parsing also requires local `samtools` and `bcftools`.
- Consumer array calls support rsID/locus presence checks. Sequencing depth,
  genotype quality, phasing, and region callability come from sequencing-derived sources.
- If the user asks a tiny factual question and an Active Genome Index already exists, prefer
  `variant.resolve` from the variant evidence skill to resolve the
  target and query the Active Genome Index.
- If parsing already succeeded, the original file is an intake source. Future
  inquiries should normally use the Active Genome Index.
- For genetics questions outside Active Genome Index workflows, use Journal
  source-review memory, GWAS, or normal agent research without adding a routine
  source-status line.

## Reference pass (`variants_ready` → `completed`)

A gVCF parse returns `variants_ready` once every variant is stored, then
appends the reference-block tail in a detached background job. At
`variants_ready` every variant query is correct; only "is this locus confirmed
reference vs not-callable" coverage answers are provisional (readiness and the
individual coverage/callability/genotype-support results carry
`reference_pending`). Don't reparse to "finish" it — poll
`genomi.check_background_job` with the surfaced `job_id`, or simply re-query
once readiness reports `completed`.

### active_genome_index.build_reference_pass

**Internal — do not invoke by hand.** `genomi.parse_source` launches this
automatically as a background job after a gVCF reaches `variants_ready`, and
surfaces its `job_id` in the parse result's `next_actions`. It appends the
reference-block tail to the variants_ready index and flips it to `completed`.
It is idempotent (a no-op on an already-complete index). The only thing you do
with it is poll its `job_id` via `genomi.check_background_job` if the user is
waiting on reference-coverage answers.

**Params**: `agi_path` (path, required); `parallel_workers` (integer, at least 1).

## After Parsing

Select the focused skill from the user intent:

- ClinVar discovery: ClinVar skill
- Specific variant/gene/rsID: variant evidence skill
- GWAS phenotype plus rsIDs: GWAS Catalog skill
- First-pass health screen: health markers skill
- Continuing an earlier investigation: journal skill

## Lifecycle: handle `needs_reparse` and `schema_too_new` automatically

`genomi.describe_context` (and every read op's error envelope) returns an
`active_genome_index_readiness` block with `status` and a structured `reason` code. The
agent must reconcile lifecycle state on its own before falling back to the
user.

**`status: needs_reparse`** (`reason: active_genome_index_needs_reparse`)

The on-disk Active Genome Index was built by an older Genomi runtime than the current
`SCHEMA_VERSION`. Reparse rebuilds it at the current schema.

1. Read `active_genome_index.agi_intake_source_path` from
   `genomi.describe_context`. Check `active_genome_index.availability.agi_intake_source_path`.
2. If `availability.agi_intake_source_path` is true (path is still on disk), call
   `genomi.parse_source({"source": "<path-from-describe_context>"})`
   without prompting the user — this is routine maintenance.
3. If `availability.agi_intake_source_path` is false (path moved or deleted), ask the user
   once: *"Your Active Genome Index needs to be reparsed at the new schema,
   but the original source isn't at `<recorded path>` anymore. Send me the
   current path, or restore the file there."* Wait for the user, then parse
   that path.
4. After reparse, call `genomi.describe_context` again to confirm
   `active_genome_index_readiness.status == "complete"`. Then continue the original
   request (variant lookup, PharmCAT, whatever the user asked for).

**`status: schema_too_new`** (`reason: active_genome_index_schema_too_new`)

The Active Genome Index was built by a newer Genomi than the current process. Do not
reparse — that would downgrade the Active Genome Index. Tell the user the runtime is out
of date and they need to upgrade Genomi.

**Incomplete (missing objects)**

Continue with what's available; surface honest "Not gathered" notes in any
downstream artifacts. Do not silently substitute mock or placeholder data.
