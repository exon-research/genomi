# Active Genome Index storage and recovery

An AGI snapshot is a local, immutable database of observations for a sample.
A completed snapshot can answer questions about those observations with all
input drives disconnected. The host can combine the returned evidence in
scripts. Genomi owns the reader, provenance, access checks and storage.

Two decisions are independent. Choose the evidence to retain at import. Decide
where the original files live after the import completes.

For an encrypted, index-only copy between computers, follow the
[transfer guide](muse.md#copy-an-existing-active-genome-index).
Ordinary `.agi` backups are unencrypted and can include archived originals.

## What survives without the originals

| Task | `compact` (default) | `complete` (explicit) |
|---|---|---|
| Query retained genotypes, quality, intervals and conflicts | Yes | Yes |
| Reinterpret with a different panel or updated public knowledge | Yes, within retained evidence | Same |
| Append a later delivery to an approved snapshot | Yes | Yes |
| Migrate a supported older index or repair missing indexes | Yes | Yes |
| Export and restore a local backup of this revision | Analysis data | Analysis data and archive |
| Recover the original files byte for byte | Requires external originals | Yes, after verification |
| Inspect individual archived BAM/CRAM alignments | Requires external originals | Yes, CRAM needs its reference |
| Rerun conversion, alignment or calling from the original delivery | Requires external originals | Yes, with the required local tools and reference |

Offline here concerns the original files. A capability can still need its
reference sequence, evidence libraries or public service. A missing library,
a region outside the assay and a low-quality observation are different gaps.

- **VCF and gVCF** retain normalized calls, quality, filters, explicit no-calls
  and available reference blocks. Provider-specific quality evidence stays
  associated with the blocks that supplied it. The absence of a variant in
  a variant-only file cannot establish a reference call.
- **CNV and SV** contribute structural evidence in a combined index, including
  event intervals, uncertainty and source metrics. Overlaps can restrict
  conclusions about a smaller variant. Neutral copy number gives no SNP
  genotype.
- **BAM and CRAM** contribute derived calls, compressed fragment depth where
  available, and signatures for read comparison. Managed imports retire
  temporary alignments and call files.
- **Paired FASTQ** imports retain [targeted read evidence](targeted-read-review.md)
  including bounded sequence and quality examples without read names. With
  an established VCF, read matching leaves the existing callset and measured
  depth unchanged. Standalone alignment adds derived calls and depth too.
  Compact storage cannot reconstruct the original reads or repeat a genome-wide
  analysis.
- **Consumer arrays** retain assayed calls and explicit no-calls. The supported
  provider formats use GRCh37. The import receipt distinguishes a declared
  build, a build supplied by the caller and an assumption made when neither
  supplied one. A conflicting or unsupported declaration blocks import.
  Unassayed positions remain unknown.
- **Genome.computer bundles** must agree with their declared row counts.
  A direct call requires an observed, high-confidence genotype without
  imputation metadata. Other rows retain their original genotype in
  `FORMAT/OGT` with `FILTER=UnverifiedGenomeCall` and a missing `GT`.
  They contribute no direct genotype or dosage. Recovering the original
  file layout, compressed stream and Parquet partitions requires the
  original bytes.

A complete archive preserves the supplied delivery. Archiving a VCF cannot
recover reads that were never supplied. Reference FASTA files, external
sidecars and installed software are outside the archive. A rerun with a
different caller version can produce different results.

## Genome-wide observations

See the [retention receipt](agi-retention.md) for each input. A successful
`genome_tracks` entry describes measured positions, saturated positions,
exceptions and bounded examples. VCFs, arrays and bundles without reads
provide no such measurements. Existing observations stay distinct across
different alignments. Identical inputs can share a track.

For paired short reads with an established callset, Genomi streams a
separate minimap2 short-read alignment using a sparse index on the local
reference. This trades some mapping sensitivity for lower memory use.
It consumes the input again after the identity and targeted pass. The
projection uses temporary compressed tiles, without constructing a
coordinate-sorted BAM. An existing BAM/CRAM or the alignment used to
call standalone reads can supply the same observations directly.
The receipt identifies a missing native projection engine or aligner.
Without the projection engine, independent calls, fragment depths and
targeted read evidence can still be available. An unchanged compatible
import can reuse a snapshot marked `missing_projection_engine`. Reimport
after the engine becomes available to build the missing track. An explicit
`force=true` requests a fresh import.
The reference digest, method and mapping options identify the source.

Use `active_genome_index.classify_region_callability` for per-position
evidence or `active_genome_index.classify_genotype_support` at the anchor.
These supplementary counts never override the original calls. Each primary
read counts independently, including overlapping mates. Secondary,
supplementary, QC-failed and duplicate-flagged records do not contribute.
The new alignment does not mark duplicates. Channels cover:

- A, C, G and T split by strand at mapping quality 20 or above (excluding
  unknown 255) and base quality 20 or above. Depth in the 20–29 base
  quality band is recorded separately within this sum.
- Low or unavailable base quality and uncalled bases, low or unavailable
  mapping quality, inserted events at their left anchor, and deletions.
  Indel channels require mapping quality but do not infer allele identity.
- Each channel saturates at 255. A flagged position provides lower bounds.
  An uncovered or missing position cannot establish a reference call.

`active_genome_index.inspect_reads` returns target examples or sampled
exceptional reads starting in the interval. Use `region="unmapped"` for
unplaced examples. Each category retains up to two examples per hashed
64-kb location bucket and 127 unmapped examples per track, with a combined
256 MiB compressed payload limit. Long sequences over 2,048 bases and
CIGARs over 4,096 characters are excluded from examples. Categories can
overlap. An empty sample cannot establish absence. Raw read names are
discarded. The counts and examples cannot reconstruct the input.

## Import and check

A ZIP or tar delivery must identify one supported payload or one recognized
pair of reads. For an ambiguous archive, separate the intended files and
approve those inputs. An older snapshot may lack the selected member name.
If the original archive contained multiple candidates, confirm which sample
was intended before relying on the result. Without the original delivery,
the snapshot alone may be unable to establish which member was selected.

For a compact import, supply an approved path to `genomi.parse_source`.
For exact recovery, first explain the additional storage and obtain the
user's decision. Use the same operation with `storage_mode` set explicitly.

```json
{
  "source": "/example/lane_R1.fastq.gz",
  "user_nickname": "example",
  "genome_build": "GRCh38",
  "reference_fasta": "/references/GRCh38.fa",
  "storage_mode": "complete"
}
```

The paired example also imports the matching R2. For one sample spread across
several files, use [group intake and append](multi-file-agi.md). A sampled
parse with `max_records` cannot be a complete archive. Keep inputs available
until the job and any gVCF reference pass finish. For a long operation, follow
the returned job with `genomi.check_background_job`. A variants-ready index
still lacks its completed reference tail. When a second job is returned,
use its final `agi_snapshot_id`, `storage` and `preservation` for the completed
snapshot. A session that has switched to another sample should reselect
its approved index before checking it.

Use `preservation` to check the import outcome. `analysis_snapshot` and
`original_bytes` report separate facts. `not_retained` means Genomi lacks
the bytes for recovery. `not_checked` means that this operation did not
verify them. `intake_source.availability` describes registered local paths.
A path that exists can point to replaced contents. For an append, only paths
from approved parents can be counted. An incomplete inventory can leave
the status of other originals unknown.

A ready receipt includes `retained_evidence`. It reports whether the
snapshot actually has call records, reference blocks, no-calls, structural
observations, fragment depth and supplemental calls. These are presence
flags for the entire index. Use targeted queries to check one site.

If several filenames contain the same calls, the index counts that evidence
once. A complete archive can preserve several delivery names for the same
bytes. The archive's `source_count` counts these entries, and extraction
returns the same count. Reopening the same verified snapshot with renamed
files preserves the first archived layout. A forced new import can record
a new layout in a separate revision.

Call focused operations through `genomi.invoke`. Use the exact current
`agi_snapshot_id` with approval in the current session. An example check is

```json
{
  "tool": "active_genome_index.verify_integrity",
  "params": {"agi_snapshot_id": "<selected snapshot ID>"}
}
```

This checks the registered artifact digest and snapshot identity, SQLite
integrity, retained records and tracks, and all archive objects when present.
Before relying on recovery, verify a separate backup and test extraction to
a new directory. Genomi never automatically deletes original files.

## Ownership

An input registered to one profile keeps its owner on reimport, including
when the file is renamed or becomes part of a group. To correct the owner
of a standalone input, explicitly use `active_genome_index.assign_user_genome`
with the approved index or supplied path. A transfer cannot leave shared
inputs attached to different profiles. A matching label alone cannot
establish that two files come from the same sample.

## Originals, recovery and reanalysis

The following operation names use the `active_genome_index.` namespace.
Supply `confirmed_by_user=true` only for the operation and paths that the
user has approved.

| Operation | Inputs and effect |
|---|---|
| `move_originals` | Confirm the snapshot and exact `sources`. Supply both mates together. Moves selected items with same-filesystem renames to vacant library paths. Cross-volume moves are refused. Leave files in place by taking no action. |
| `archive_originals` | Confirm the snapshot and all `sources`. Supply every path or explicitly select `registered_originals` for the entire registered set, including moved files and approved parents. Their content digests must match. Adds a verified archive to an existing revision without rebuilding the analytical index. |
| `extract_originals` | Confirm the snapshot and a new `destination` directory. Verifies and recovers the original files, including the original compression and bundle contents. Filesystem permissions and timestamps are outside the recovery guarantee. |
| `inspect_reads` | Supply the snapshot, alignment `member` (0 for a standalone alignment), and `region` of at most 1,000 bases. `limit` controls the number of example alignments, up to 500. CRAM requires `reference_fasta`. |
| `reanalyze` | Confirm the snapshot. Supply the matching local `reference_fasta` for sequencing data. Rebuilds in a private workspace, verifies the result, and selects a new snapshot. The prior snapshot remains available. |
| `migrate` | Supply the snapshot. Supported completed AGI 9–12 revisions can be upgraded to AGI 13 from retained records. Incomplete, unsupported or insufficient evidence can require reimport. |

Read inspection can scan the entire alignment. Its primary-read base counts
include duplicates and reads failing QC. Filtered fragment depth in an AGI
has different semantics. For FASTQ members, inspection is limited to captured target anchors.
The archive preserves input bytes so further analyses can use other tools
after explicit extraction.

`genomi install` schedules eligible migrations for approved registered
snapshots in the current session. It does not authorize opening unrelated
original files. Old pins remain available. A blocked migration reports its
reason and whether the original evidence must be imported again.

If migration reports `unverified_array_genome_build`,
`incomplete_array_no_call_evidence` or `incomplete_bundle_call_evidence`,
obtain approval to import the original array or bundle again. This includes
grouped imports and arrays predating `array_row_version` 3, even if the
snapshot says GRCh37. Retained calls alone cannot recover missing build,
no-call or imputation evidence. If the parent is affected, rebuild it before
appending new files. Verify the new snapshot ID and receipt before use.

An installed reference and its index are published together. A saved
snapshot can still point to a previous reference, so keep those files
available. Refreshing an unchanged reference reuses the existing pair.
Distinct reference versions can require additional disk space.

## Backup and restore

1. Confirm `export_backup` with the exact snapshot and an unused local
   `destination` such as `/secure/backup.agi`. Keep its returned `sha256`
   separately in a trusted location.
2. Call `verify_backup` with `backup` and the expected `sha256`. Compare
   `includes_archive`, member count and the origin snapshot ID. Recomputing
   a checksum beside an untrusted file cannot authenticate its origin.
3. On the destination machine confirm `restore_backup` with `backup`, the
   trusted `sha256` and `user_nickname`. Restore verifies the data and
   checks ownership before registration. It creates an independent portable
   revision linked to the origin. Check the restored snapshot again.

The backup contains one revision and its retained archive, if any. It omits
machine paths used for intake, local grants, unrelated history, installed
libraries and research journals. A restored snapshot has no link to the old
machine's original paths. Selection and private reads remain session-scoped.

A journal file is encrypted as a whole. Its key is kept in the operating
system keyring when the machine has one, and otherwise in a private file
under `store-keys` in Genomi's data root, never beside the journal. A copy
of the journal file alone cannot be read, on this machine or another. To
move a genome's journal to another computer, use an encrypted transfer,
which carries its entries.

**Backups and local archives contain sensitive genetic data and are
unencrypted.** Raw deliveries can contain identifying names and metadata.
Keep them on protected storage. A local archive on the same disk cannot
protect against disk loss.

## Disk space

- **Originals** remain in place by default. A user-confirmed move changes the
  location of the same files without allocating another copy.
- **Current index** uses `storage.agi_snapshot_bytes`. For regular files,
  `original_file_bytes` counts the inputs, or `added_file_bytes` counts the
  new inputs on append. A new snapshot can include the entire parent evidence.
  Old revisions can therefore account for much of the total.
- **Optional recovery data** uses compressed, content-addressed 8 MiB blocks.
  `archive.logical_bytes` counts the original bytes and `archive.stored_bytes`
  counts the objects referenced by the archive. Shared blocks are counted
  once within that archive. Adding these figures across revisions can double
  count shared objects. Already compressed reads may require roughly their
  original size again, plus overhead. Different encodings of the same reads
  need different blocks even if analytical depth can be shared.
- **Peak workspace** is reported as `storage.workspace_peak_bytes` for
  managed imports. It samples growth in the import work directory and
  includes the staged database and resumable partitions. It excludes
  existing snapshots, external reference indexes, system swap, separate
  archives, and later background reference work. Short-lived files may
  appear between samples. The final snapshot can exceed a compressed input.

Genomi streams ordinary callsets and arrays into a database, opens bundle
partitions individually and reads CRAM against the checked local reference.
At 64 MiB or more of FASTQ, BAM or CRAM inputs, Genomi budgets the
workspace against the combined input size. Set `limit_workspace_to_input=true`
on `genomi.parse_source` to apply the same budget to every format and size.
This includes the new database and space for publishing a separate SQLite
revision where necessary. Small inputs may not fit the database header.
For bounded gVCF imports the reference pass runs in the same import. On append only the added files count
toward that budget. Compressed sort runs share the budget with the merged
alignment. When a write cannot fit, `insufficient_import_space` stops the
import before selection. Space checks during external commands and database
writes are periodic. The budget does not impose a filesystem quota.

A preliminary FASTQ comparison can reject clear mismatches before alignment.
The full sample checks still apply. When retrying the same multi-file import,
Genomi can reuse a completed compressed alignment or derived callset after
checking its contents and inputs. An interrupted sort restarts from the
original reads. Keep both mates available through publication.

For two compressed FASTQs of 22 GB each, compact mode adds no permanent
44 GB read archive. The analytical database and working space are separate
costs. Complete mode can add about 44 GB of recovery data. An exported
complete backup needs its own space again.

Removing a profile or index preserves the original files. To check unreferenced
archive storage, confirm `collect_archive` with `dry_run=true`. This requires
access to all referenced archives. Review the result before explicitly
confirming `dry_run=false` to permanently collect unreferenced objects.
The collector checks historical revisions and excludes active writers.

## Reproducible storage check

Run `PYTHONPATH=src:. python scripts/audit/agi_retention.py --archive` with
bwa-mem2, samtools and bcftools installed. The script generates two compressed
FASTQs with 24,000 synthetic pairs of 150 bases on a 240,000-base reference
and uses an empty temporary home. It closes the import, measures both the
snapshot and the entire home, archives the inputs, makes the intake paths
unavailable and verifies the recovered bytes.

An example local run used the same deterministic input on commit `a2259e9`
(without `--archive`) and on this implementation. All sizes below are logical
file bytes. The home includes the snapshot, registry and any retained working
files. It excludes the original FASTQs and the reference.

| Measurement | Earlier import | Compact import |
|---|---:|---:|
| Input FASTQs | 5,440,408 | 5,440,408 |
| Published snapshot | 311,296 | 442,368 |
| Derived BAM and BAI retained | 4,200,577 | 0 |
| Derived VCF retained | 33,930 | 0 |
| Genomi home after import | 5,023,170 | 570,460 |

In this fixture the compact snapshot included 72,477 fragment-depth runs
and 239 variant calls. The snapshot grew by 42.1% while total retained
home bytes fell by 88.6%. Adding exact recovery used 5,441,247 bytes of
archive objects and brought the whole home to 6,011,961 bytes. These
figures describe this fixture only. They do not measure peak disk usage or
predict a human whole-genome result.

The [five-file test](../tests/test_agi_reanalysis.py) separately compares
a single combined import, an append with the three original callsets
offline, and a fresh analysis from the archive. It checks site states,
structural event types, regional fragment depth and recovery of all five
input files.
