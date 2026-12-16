# Import several genome files into one Active Genome Index

See [AGI storage and recovery](agi-storage.md) for offline use, backup and disk space.

Call `genomi.parse_source` once with the approved local files for one person. The ordinary single-path form still works. An existing profile can be selected by nickname.

```json
{
  "user_nickname": "example",
  "genome_build": "GRCh38",
  "source": {
    "members": [
      {"path": "/example/run.snp-indel.genome.vcf.gz"},
      {"path": "/example/run.cnv.vcf.gz"},
      {"path": "/example/run.sv.vcf.gz"},
      {"path": "/example/run.1.fq.gz", "role": "reads_1", "pair": "lane1"},
      {"path": "/example/run.2.fq.gz", "role": "reads_2", "pair": "lane1"}
    ]
  }
}
```

If the result requests sample confirmation, ask the user whether the listed files all belong to the same sample. Only after explicit confirmation, repeat the request with `source.confirm_same_sample` set to `true`. Confirmation defaults to false. For long operations, poll `genomi.check_background_job` with the returned job ID.

## What the files contribute

| Input | Role | Evidence |
|---|---|---|
| VCF or gVCF | `small_calls` | Small variants, explicit calls and reference blocks where present. Structural records in a mixed callset are separated. |
| CNV or SV VCF | `copy_number`, `structural` | Event intervals, uncertainty and sample metrics. Include a genotype source with a matching meaningful sample identifier. |
| BAM or CRAM | `alignment` | Derived calls and per-file filtered fragment depth. Supply a matching local `reference_fasta` or install the managed reference for the assembly. CRAM requires matching M5 digests. |
| Paired FASTQ | `reads_1`, `reads_2` | Give each lane a distinct shared `pair` label. An established small-variant callset enables [targeted retention](targeted-read-review.md) and a separate streaming projection for genome-wide counts. Standalone reads and sparse callsets use local alignment. |
| Consumer array export | `array` | Assayed positions from 23andMe, AncestryDNA, MyHeritage, FamilyTreeDNA or Living DNA. |
| genome.computer directory or archive | `genome` | Calls with their recorded quality fields. |

Use the supported compressed or archived forms. Give each archive one payload or one paired FASTQ set. File content determines the format. Common FASTQ direction suffixes can supply mate order. No extra paths are added to a group by searching a directory.

Genomi validates every FASTQ pair, including read names, order, mate labels,
counts and quality strings. Supplying the same file bytes for both standalone
mates is rejected even under different filenames. A delivery containing an alignment and FASTQ
must account for the supplied reads in an alignment. Checks include read name,
mate, forward sequence, original orientation qualities and multiplicity. A
verified subset can use the supplied alignment. A previous AGI can identify
an exact match by its retained read signature even with the alignment offline.
Trimmed, renamed or requalified reads can fail this comparison.

An already represented read set adds no second depth track. Identical alignments
can share depth storage. Distinct alignments keep their own depths. Never sum
them to infer independent coverage. Depth alone cannot establish a genotype.

## How a mix-up is caught

- The group requires one build. Give an explicit assembly when it cannot be established from the inputs. Incompatible builds, conflicting sequence dictionaries, multiple samples in a VCF or alignment and conflicting known owners block publication.
- Genomi compares meaningful internal sample identifiers and checks high-quality autosomal SNP genotypes pairwise. The automatic gate needs 100 shared sites, 20 occupied megabase bins, three chromosomes and 20 matching calls each for heterozygotes and homozygotes. Disagreement above 2% of shared sites or 10% of the sum of matched heterozygotes and differences blocks import even with confirmation.
- Sparse overlap requires confirmation. Structural files often have no comparable SNPs. A shared filename or a generic sample label cannot link them to a genotype source. These checks reduce accidental mix-ups. They cannot establish personal identity or rule out mislabeled samples with no comparable genotypes.

## Read and extend the result

A successful group creates a separate selectable snapshot. The previous index
remains registered. Reordering the same group reuses the completed result.
Partial imports with `max_records` are refused.

To append a new delivery, approve and select the parent in this session, then
call `genomi.parse_source` with only the new files. Use the exact snapshot
identifier returned by Genomi. A parent must be complete and uncapped.

```json
{
  "user_nickname": "example",
  "genome_build": "GRCh38",
  "source": {
    "base_agi_snapshot_id": "<selected snapshot ID>",
    "members": [{"path": "/example/later.sv.vcf.gz"}]
  }
}
```

This works when the parent's originals and import manifest are offline. Each
new member is checked against the retained identity evidence of every old
member and the other new members. An empty individual fingerprint stays
empty. Confirmation can resolve sparse evidence, never contradictory evidence.
The approval to append and the decision to retain the new originals are
separate. A complete archive of the combined delivery requires an archived
parent and `storage_mode` set to `complete` on the new import.

Check `active_genome_index.summarize` for member counts and `identity_check`. Use `active_genome_index.classify_region_callability` for interval-specific structural observations, depth runs and supplemental calls. Check truncation before drawing conclusions. Contradictory calls and overlapping structural events limit reference claims. Normal copy-number segments do not establish SNP calls. Event counts include observations and do not measure disease burden.

## Where originals live

The host offers two choices once the index is complete. Keeping the original
locations takes no further action. The user may also select specific originals
to move into Genomi storage. Import permission and confirmation that the files
belong to one person are independent of this choice. A host can collect the
choice up front and wait for the completed snapshot before acting on it.

For a move, use `genomi.invoke` with `active_genome_index.move_originals`,
the approved active `agi_snapshot_id`, the exact `sources` paths and
`confirmed_by_user=true`. Include both mates of a FASTQ pair. Supply an
archive or an unpacked `.genome` directory as a single original. Reference
libraries, neighboring files and external index sidecars stay where they are.

Genomi checks the registered content digests and requires same-filesystem
renames with vacant destinations. On a different volume, leave the files
in place. The library lives under `$GENOMI_HOME/.originals/` with private
subdirectories per original folder. Filenames stay intact. Removing a profile
or an index preserves the originals. A move updates affected import manifests
and individual registrations so that a future rebuild follows the files.
The recovery journal contains metadata only. An interrupted batch rolls back
before the commit marker or completes the metadata changes after the marker.

## Disk usage and responsibilities

Account for originals, published indexes and peak working space separately.
A move consumes no second allocation for the original file contents.
The compact index stores extracted observations and indexed, compressed
depth runs. Retaining exact originals requires an explicit choice of
`complete`. Each successful managed publication normally leaves one
immutable database for that revision. Keeping earlier revisions takes space.
An append builds a new standalone database. It can need about as much space
as the parent plus the new evidence even when the originals stay offline.

The result reports `storage.agi_snapshot_bytes` for the revision. Regular files
also report `storage.original_file_bytes` or `storage.added_file_bytes` for
new inputs on append. See [storage accounting](agi-storage.md#disk-space)
for archive and temporary space.

Genomi owns identity checks, evidence preservation, conflict handling,
publication and interval queries. The host chooses the investigation and can
use scripts to join, compare or visualize the typed evidence.
