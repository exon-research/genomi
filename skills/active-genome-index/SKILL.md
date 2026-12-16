---
name: active-genome-index
description: |
  Register, parse, and digitize private genome source files into a local Active Genome Index and
  supporting evidence stores. Use when the session explicitly supplies a VCF/gVCF, BAM/CRAM, paired FASTQ,
  genome.computer .genome/1.0 bundle, 23andMe raw genotype export, AncestryDNA raw genotype export, MyHeritage raw
  genotype export, FamilyTreeDNA Family Finder export, Living DNA autosomal export, supported source zip/tar,
  or known Active Genome Index.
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
  - active_genome_index.classify_genotype_support
  - active_genome_index.classify_region_callability
  - active_genome_index.clear_selection
  - active_genome_index.revoke_access
  - active_genome_index.list
  - active_genome_index.migrate
  - active_genome_index.archive_originals
  - active_genome_index.extract_originals
  - active_genome_index.verify_integrity
  - active_genome_index.collect_archive
  - active_genome_index.export_backup
  - active_genome_index.verify_backup
  - active_genome_index.restore_backup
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

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### active_genome_index.approve_access

Record explicit user approval to read one resolved Active Genome Index for this session.

**Params**: `approved_by_user` (boolean, required); `agi_id` (string, session); `source` (path, session); `user_id` (string, session); `nickname` (string, session); `reason` (string).

**Use when**: The user has approved, in this chat, reading a previously parsed genome. A source path supplied in this chat is already approved by `genomi.parse_source`.

**Result semantics**: Approval lasts for this session and covers the one resolved Active Genome Index.

### active_genome_index.revoke_access

Revoke scoped Active Genome Index read approval for this session.

**Params**: `agi_id` (string, session).

**Use when**: The user withdraws approval to read their genome in this chat.

### active_genome_index.clear_selection

Clear active user and Active Genome Index selection for this session. Shared public evidence remains usable.

**Params**: `forget_active_genome_indexes` (boolean, default false).

**Use when**: The user wants to stop using the selected genome and continue with public evidence only.

### active_genome_index.classify_genotype_support

Classify whether one exact allele has enough sample support to be used in a personal interpretation.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `reference_fasta` (path, session); `min_depth` (integer, default 10); `min_gq` (integer, default 20).

**Use when**: A user-specific interpretation depends on whether one exact allele is actually supported by Active Genome Index genotype/QC evidence.

**Why necessary**: A reported variant match still needs depth, genotype quality, and allele support before user-specific wording is justified.

**Example prompts**: Does this exact allele have enough support in my Active Genome Index?

**Result semantics**: Returns support_status and evidence_class; the host agent decides whether weak or missing support is a gap.

### active_genome_index.classify_region_callability

Classify whether a region can support reference or absence claims.

**Params**: `region` (string, required); `db` (path, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `min_depth` (integer, default 10); `min_genotype_quality` (integer, default 20, at least 0); `min_covered_fraction` (number, default 0.95); `limit` (integer, default 5000).

**Use when**: A negative, reference, absent-marker, or no-variant claim depends on whether the region was callable.

**Why necessary**: Absence claims require callability; a missing variant in a poorly covered region is not evidence of absence.

**Example prompts**: Can this region support saying a variant was absent?

**Result semantics**: Returns callability_status and support for negative/reference wording; the host agent writes the claim.

### active_genome_index.classify_callset_qc

Classify genome callset shape, depth/quality field availability, and absence-claim boundaries using an Active Genome Index.

**Params**: `db` (path, session); `agi_path` (path, session); `output` (path); `genome_build` (string, default auto, session); `scan_records` (integer, default 1000).

**Use when**: Use before broad Active Genome Index claims when the agent needs callset shape, QC fields, and absence-claim boundaries.

**Why necessary**: Broad Active Genome Index claims depend on whether the artifact actually contains the fields and coverage needed to support them.

### active_genome_index.summarize

Summarize local parse/readiness/evidence state for an Active Genome Index.

**Params**: `agi_path` (path, session); `db` (path, session).

**Use when**: The agent needs a compact status check for an Active Genome Index before deciding whether parsing, library-scoped evidence materialization, or evidence refresh is needed.

**Why necessary**: Agents need Active Genome Index readiness and artifact status before deciding whether to reuse, resume, materialize, or answer.

**Example prompts**: What Active Genome Index context is active?

**Result semantics**: Summarizes local Active Genome Index and evidence artifact state; it does not parse new input or perform interpretation.

### active_genome_index.assign_user_genome

Assign an existing or supplied genome source to a user/profile and optionally make it that user's selected Active Genome Index.

**Params**: `user_id` (string); `nickname` (string); `agi_id` (string, session); `source` (path); `set_active` (boolean, default true); `set_default_user` (boolean, default false); `db` (path); `shared_db` (path); `agi_path` (path, session); `matches` (path); `reference_fasta` (path); `genotype_reference_fasta` (path); `genome_build` (string).

**Use when**: A genome source or existing genomi agi should belong to a named user/profile.

**Why necessary**: One user can own multiple genome artifacts while selecting exactly one Active Genome Index as active for that profile.

**Not for**: Parsing a source into a complete Active Genome Index; use genomi.parse_source when digitization is needed.

**Example prompts**: Assign this VCF to Alice.

**Result semantics**: Links user metadata to genomi agi metadata. Supplying a source path grants scoped session access to that source's resolved Active Genome Index.

### active_genome_index.clear_default_user

Clear persistent default user/profile selection for this GENOMI_HOME.

**Params**: none.

**Use when**: The user no longer wants any user/profile auto-selected by default.

**Why necessary**: Users need an explicit way to remove persistent default Active Genome Index context without deleting users or Active Genome Index artifacts.

**Example prompts**: Stop auto-selecting the default user.

**Result semantics**: Clears default=true from all known users; session selections and artifacts remain.

### active_genome_index.list

List users and Active Genome Index records.

**Params**: none.

**Use when**: The user asks what AGIs or users exist, or gives a vague AGI lifecycle request that needs disambiguation before selecting exact records.

**Result semantics**: Returns structured `users` and `active_genome_indexes`; AGI records include IDs, hashes, names, typed source references, source metadata, linked users, readiness, and artifact availability. It does not approve private reads.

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

**Params**: `agi_snapshot_id` (string, required); `destination` (path, required); `confirmed_by_user` (boolean, required).

Confirm a new local path ending in .agi. A backup contains sensitive personal data without encryption. Keep the returned SHA-256 separately. Allow temporary disk space for the snapshot.

### active_genome_index.verify_backup

Verify the supplied local AGI backup and compute its SHA-256 digest without selecting it.

**Params**: `backup` (path, required); `sha256` (string).

Supply the saved SHA-256 to check the intended backup. Computing a fresh digest alone cannot establish origin. Verification uses private temporary storage.

### active_genome_index.restore_backup

Restore a verified local AGI backup into the confirmed profile without importing session grants.

**Params**: `backup` (path, required); `sha256` (string, required); `user_nickname` (string, required); `confirmed_by_user` (boolean, required).

Supply the expected digest, the confirmed profile nickname and a backup explicitly selected for this session. Restoration selects a new local snapshot and grants access in this session only.

### active_genome_index.inspect_reads

Inspect retained target reads, exceptional read starts or archived alignments over up to 1,000 bases. Use region `unmapped` for unplaced examples.

**Params**: `agi_snapshot_id` (string, required); `member` (integer, required, at least 0); `region` (string, required); `limit` (integer, default 50, at least 1, at most 500); `reference_fasta` (path).

Use a 1-based inclusive region and the member in the approved snapshot summary (0 for a single input). FASTQ returns counts and bounded examples at retained target anchors. The two mates share one vote. Examine the CFTR TG and poly-T lengths together on each spanning read. For archived alignments, supply the local FASTA for CRAM. Primary alignment counts include duplicates and failed QC. Neither measure establishes a clinical genotype.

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

Rename a user/profile nickname.

**Params**: `new_nickname` (string, required); `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Use when**: The user wants to rename a person/profile.

**Why necessary**: Human-friendly names belong to users, while Active Genome Index IDs remain stable hash-based artifact identifiers.

**Example prompts**: Rename this user to Alice.

**Result semantics**: Updates one user nickname. Active Genome Index artifact IDs are unchanged.

### active_genome_index.select_user

Select a user/profile for this session without granting private artifact access.

**Params**: `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Use when**: The user names a person/profile and the agent needs to make that user's selected Active Genome Index the session metadata context.

**Why necessary**: Selecting another user should be metadata-only until active_genome_index.approve_access grants access to that user's selected Active Genome Index.

**Example prompts**: Use Alice's genome context.

**Result semantics**: Sets the selected user and selected Active Genome Index metadata; private reads still require scoped current-session approval, including for the default user.

### active_genome_index.set_default_user

Set the default user/profile for this GENOMI_HOME.

**Params**: `user_id` (string); `nickname` (string). Input constraint: provide at least one of these requirement groups: user_id; nickname.

**Use when**: The user wants one profile's selected Active Genome Index selected as metadata by default in every session.

**Why necessary**: Default selection identifies one profile without selecting every genome or user; it does not grant private read access.

**Example prompts**: Make Alice the default user.

**Result semantics**: Sets exactly one default user for metadata selection. The selected Active Genome Index requires explicit approval in every session before private reads.

## Selection Notes

- Use `genomi.describe_context` to inspect selected session context.
- If the user supplied a source file and the answer needs sample evidence, first
  inspect whether the same source or a known complete Active Genome Index is
  already selected. Use the existing complete Active Genome Index when available; call
  `genomi.parse_source --params '{"source":"<path>"}'` only when no complete
  matching Active Genome Index exists or Genomi reports the Active Genome Index is incomplete.
- If `genomi.parse_source` returns `status="in_progress"` with a
  `job_id`, keep polling `genomi.check_background_job` for that job. Do not
  switch to a capped parse or raw text scan as a substitute for the full active
  Active Genome Index unless the user explicitly asks for a temporary fallback.
- Do not add `max_records` for user-facing inspection when a complete Active Genome Index may
  already exist. A capped parse is only an explicit sampling/debug choice, not
  the normal path for "anything notable?".
- If a focused evidence tool returns
  `status="requires_library_install"`, explain what the named library enables
  for the user's intent and ask whether they want it installed. Do not treat
  missing library data as negative evidence.
- If the user supplied a known `agi_id`, call
  `active_genome_index.approve_access --params '{"approved_by_user":true,"agi_id":"..."}'`
  only after explicit approval for this session.
- If the user supplied a user nickname, call `active_genome_index.select_user` for metadata
  selection, then call `active_genome_index.approve_access` if sample evidence is needed
  for that user's selected Active Genome Index.
- For interpretation work, load the matching focused capability skill and call its capability tools through `genomi.invoke`.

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
- All-at-once dashboard / one-shot rundown: decode skill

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
   request (decode, variant lookup, PharmCAT, whatever the user asked for).

**`status: schema_too_new`** (`reason: active_genome_index_schema_too_new`)

The Active Genome Index was built by a newer Genomi than the current process. Do not
reparse — that would downgrade the Active Genome Index. Tell the user the runtime is out
of date and they need to upgrade Genomi.

**Incomplete (missing objects)**

Continue with what's available; surface honest "Not gathered" notes in any
downstream artifacts. Do not silently substitute mock or placeholder data.

## Context Checks

- Select the Active Genome Index from the session's source path, approved `agi_id`, or default-user metadata; approve any previously imported Active Genome Index before reading it.
- Use an existing Active Genome Index when it answers the question.
- Use `variant.resolve` for rsID, allele, locus, or region checks after parsing.
- Treat broad candidate inventories as triage inputs.
- Keep raw genome source content and broad match files local.
