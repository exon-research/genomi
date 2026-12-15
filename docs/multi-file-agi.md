# Import several genome files into one Active Genome Index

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
| Paired FASTQ | `reads_1`, `reads_2` | Give each lane a distinct shared `pair` label. The pair is aligned locally when there is no alignment file. |
| Consumer array export | `array` | Assayed positions from 23andMe, AncestryDNA, MyHeritage, FamilyTreeDNA or Living DNA. |
| genome.computer directory or archive | `genome` | Calls with their recorded quality fields. |

Use the supported compressed or archived forms. Give each archive one payload or one paired FASTQ set. File content determines the format. Common FASTQ direction suffixes can supply mate order. No extra paths are added to a group by searching a directory.

When BAM or CRAM is supplied alongside FASTQ, the reads must be represented in an alignment. Genomi validates mate names, counts and quality lengths and compares up to the first 512 pairs by name and forward sequence. Independent, trimmed or renamed reads can fail this check. Matching reads contribute no second depth track. Alignment depth alone cannot establish a reference genotype.

## How a mix-up is caught

- The group requires one build. Give an explicit assembly when it cannot be established from the inputs. Incompatible builds, conflicting sequence dictionaries, multiple samples in a VCF or alignment and conflicting known owners block publication.
- Genomi compares meaningful internal sample identifiers and checks high-quality autosomal SNP genotypes pairwise. The automatic gate needs 100 shared sites, 20 occupied megabase bins, three chromosomes and 20 matching calls each for heterozygotes and homozygotes. Disagreement above 2% of shared sites or 10% of the sum of matched heterozygotes and differences blocks import even with confirmation.
- Sparse overlap requires confirmation. Structural files often have no comparable SNPs. A shared filename or a generic sample label cannot link them to a genotype source. These checks reduce accidental mix-ups. They cannot establish personal identity or rule out mislabeled samples with no comparable genotypes.

## Read and extend the result

A successful group creates a separate, selectable snapshot. The previous index remains registered. Reordering the same group reuses the completed result. To add a file, supply the full updated group in the current approved session. Partial imports with `max_records` are refused.

Check `active_genome_index.summarize` for member counts and `identity_check`. Use `active_genome_index.classify_region_callability` for interval-specific structural observations, depth runs and supplemental calls. Check truncation before drawing conclusions. Contradictory calls and overlapping structural events limit reference claims. Normal copy-number segments do not establish SNP calls. Event counts include observations and do not measure disease burden.
