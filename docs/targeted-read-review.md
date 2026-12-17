# Targeted FASTQ review

## What stays in a compact AGI

Import both mates as members of the [same sample](multi-file-agi.md).
With a sufficiently informative VCF or gVCF, Genomi checks sample identity
and captures the evidence below in a targeted pass. Import also streams
a [genome-wide observation track](agi-storage.md#genome-wide-observations)
when the local projection tools are available. Without a suitable callset,
standalone reads need local alignment and variant calling. Supplying a pair
to a screen alone is read-only and skips genome-wide alignment.

- The installed, matching ClinVar release supplies the ACMG panel at intake.
  Genomi records eligible allele counts and the reasons for rejected targets.
  Later screens automatically reuse exact chromosome, position, REF and ALT
  matches within the same assembly, independently for each read pair file set.
  New targets outside that release have no retained count. A missing library
  is reported separately and leaves this portion of the panel unavailable.
- CFTR TG/poly-T observations are independent of ClinVar. Each observation
  requires one read spanning the whole tract and both flanks. The upstream
  21-base seed must be unique on the supplied reference. Both the entire
  28-base left and 21-base right flanks must match, and the spanning sequence
  must pass Phred 30. The two lengths are counted together, once per pair.
  Disagreements, low quality and other sequence patterns are reported separately.
  A tract histogram does not establish a clinical diplotype. See the
  [ACMG CFTR technical standard](https://www.nature.com/articles/s41436-020-0822-5).
- Matching sequence and quality examples are compressed without read names.
  Each input pair of files has a 256 MiB compressed example budget and
  a maximum of 128 examples per anchor. Counts continue after these caps.
  The budget excludes SQLite overhead and the rest of the AGI. Protect
  examples as private genetic data.

Before taking the originals offline, check `preservation.retained_evidence.read_panels`
and verify the snapshot with `active_genome_index.verify_integrity`. Check the
reference, library state, rejected targets, repeat observations and omitted
examples. Use `active_genome_index.inspect_reads` for an approved member and
target interval. A portable compact backup includes this evidence.
Recovery of the original files, alignment with a different genome build and
discovery elsewhere in the genome require the original reads or a complete
archive. Genomi does not automatically remove the original files.

## CFTR retained-pair review

When inspecting the CFTR tract on a FASTQ panel, `repeat_review` replays
the full retained anchor against the matching AGI reference blocks, even
when the requested example limit is smaller. The exact flanks remain
28 and 21 bases throughout. The three windows apply Phred 30 to the whole
match, then the tract plus five bases on each side, then the tract plus
one base on each side. The same fragments contribute to all three windows.

The two most frequent tracts are research candidates only when the same
two lead in every window. Each must have at least three pairs, at least a
quarter of the usable votes and separate forward-only and reverse-only
pairs. Together they must account for at least three quarters of the usable
votes. Ties for the second slot, conflicting or interrupted tracts,
duplicate pair sequences, ambiguous placement, missing reference or an
incomplete replay leave the result unresolved. The intake counts remain
available in `panel.repeat`. These exploratory thresholds have no calibrated
genotyping error model and cannot establish a clinical diplotype.

## Full-span short repeat evidence

Each FASTQ panel stores CFTR observations under `repeat` and seven additional
tracts under `short_repeats`, independent of ClinVar. Genomi checks the motif
against the local assembly and requires both adjacent 21-base flanks to be
unique across both reference strands for these seven tracts. One read must
span both exact flanks and the complete tract at Phred 30 or better.
Mates sharing a tract vote once. Conflicting mates, weak reads and other
spanning sequences, including interruptions, have separate counts.

| Locus and coordinate source | GRCh37 first base | GRCh38 first base | Forward motif | Reference units |
|---|---:|---:|---|---:|
| [UGT1A1](https://ncbi.nlm.nih.gov/clinvar/RCV005240418.2/?cmd=HTOn) | 2:234668881 | 2:233760235 | TA | 6 |
| [ATXN7](https://stripy.org/database/ATXN7) | 3:63898362 | 3:63912686 | CAG | 10 |
| [HTT](https://stripy.org/database/HTT) | 4:3076604 | 4:3074877 | CAG | 19 |
| [C9ORF72](https://stripy.org/database/C9ORF72) | 9:27573527 | 9:27573529 | GGCCCC | 3 |
| [PABPN1](https://stripy.org/database/PABPN1) | 14:23790682 | 14:23321473 | GCG | 6 |
| [CACNA1A](https://stripy.org/database/CACNA1A) | 19:13318673 | 19:13207859 | CTG | 13 |
| [DMPK](https://stripy.org/database/DMPK) | 19:46273463 | 19:45770205 | CAG | 20 |

These are one-based, forward-genome positions. A transcribed motif can have
a different orientation. UGT1A1 counts follow the
[A(TA)nTAA promoter convention](https://pmc.ncbi.nlm.nih.gov/articles/PMC13519796/).
The trailing TAA belongs to the right flank, so six units here correspond
to seven TA units in genomic HGVS notation.

Only uninterrupted observed tracts up to 128 bases can contribute to these
histograms. With 150-base reads and two 21-base anchors the practical limit
is 108 bases. The method favors short tracts and can miss an entire longer
allele, even with many observations of a shorter one. These counts cannot
exclude expansions, establish a clinical genotype or determine drug response.

## One-time review

Supply the local paths explicitly in this session for a new read-only review
without making a new snapshot.

```json
{
  "tool": "rare_variants.screen_secondary_findings",
  "params": {"fastq_pair": ["/local/sample.1.fq.gz", "/local/sample.2.fq.gz"]}
}
```

## Scope and cost

- The two inputs must be synchronized four-line FASTQ files, plain or
  gzip-compressed, with Phred+33 qualities. Keep both files unchanged until
  the job completes. The session must have access to a complete single-sample
  AGI with enough high-quality autosomal SNPs for identity checks.
- ClinVar and the AGI must use the same assembly. Genomi checks uniqueness
  on both strands of the matching installed FASTA, including its extra
  contigs. This check depends on the local reference used.
- Each requested review streams both files once. It checks both mates even
  when neither has a target. Input size drives runtime. Working memory depends
  on the panel and a bounded read buffer. No whole-genome alignment, index of
  reads, or second copy of the FASTQs is created. The optional native scanner
  speeds up large files. The Python implementation uses the same rules.
- Poll an existing background job for its result. Job inputs include local
  filenames. Treat the job record and all results as private genetic data.
  Keep paths and individual results on the user's machine.

## Technical assessment from a retained panel

The secondary findings screen publishes two denominators. The original
callset assessment uses calls and reference blocks. The technical assessment
also counts concordant single-base calls and strictly anchored short indels with local reference support. Both
count gene–allele rows, so one coordinate can contribute multiple rows.
The latter is a research measurement, without a clinical negative inference.
Each row keeps its original reason and the new decision and measurements.
The same reader serves single-allele support and lookup. A fresh ad hoc FASTQ
scan has no matching stored projection and contributes counts only.

Only a depth-limited block (minimum 8 or 9) is eligible. The entire reference
span and 21 flanking bases on each side must have contiguous PASS reference
blocks of consistent ploidy without overlapping calls, no-calls or event
masks. Autosomes require diploid reference calls. X accepts one or two
copies and Y accepts one outside the
[pseudoautosomal regions](https://useast.ensembl.org/info/genome/genebuild/human_PARS.html).
Mitochondrial observations report an allele fraction without a diploid call.

The same read library must supply both the exact target panel and a
genome-wide track. An alignment with verified identical reads may own the
track. Distinct libraries are never pooled. Require at least five reference
pairs, no alternate, other or ambiguous pairs and at least ten Q20 reads
per position, including two reference observations in each direction.
Any other base, insertion, deletion, saturation, low or unknown mapping
quality at the target prevents reference support. Quality and mapping
thresholds are independent of the source's genotype quality.

Short non-SNVs require additional replay of spanning mates against the two
anchored haplotypes, including a check for other lengths. Five distinct
reference pair sequences and complete capture are required. A simple insertion or deletion needs unique placement, no shift ambiguity,
distinct fragments with room for both alleles and support from each direction.
Only `indel_reference_supported` contributes a local reference genotype
(`0` or `0/0`). Other concordant tracts remain `local_sequence_supported`.
A mismatch, alternate sequence or missing pair prevents promotion.
Long reference spans through 100,000 bases report coverage including missing
positions, structural observations and reported copy counts where available.
Neither breakpoint resolution nor a copy-number genotype follows from depth.

VCFs, arrays, alignment files and archives retain their native scope.
Without both tracks, ordinary callset assessment continues. No original
files are reopened for retained review. See the
[public validation cases, exclusions and limitations](../evals/retained_truth/README.md).

## Reading the evidence

Each row identifies the listed allele, original blocking reason, and review
state. Multiple alleles may share an anchor coordinate. Do not sum their
counts to estimate site depth. The main screen, including its findings,
unassessed totals and clinical interpretation limits, stays unchanged.

For an eligible allele both 21-base flanks must match exactly and each must
occur only once in the local reference across both strands. The reference
bases must agree with that assembly. Each allele sequence can span 1–30
bases. Symbolic alleles, incomplete or ambiguous windows, repeated flanks
and reference mismatches remain unresolved. A single read must span the
entire window. Genomi requires Phred 30 or higher across the allele and
one base on each side. The two mates get one vote per candidate. Conflicting
observations within a pair are counted separately. Other matching-length
sequences have their own count.

Genomi checks observed control bases against an independent panel of
dispersed, previously called autosomal variants before returning evidence.
Weak, inconsistent or mixed controls block the result. Passing this check
cannot exclude all contamination or prove a person's identity.

These are counts of read pairs matching selected sequences. They are
neither duplicate-corrected molecule counts nor alignment depth. Nearby
variants, short reads, sequencing errors, repeated sequences and differences
from the local reference can cause missed or misleading matches. A reference
match does not rule out another allele. An alternate match is a lead for
review, even if multiple pairs agree. Use appropriate validated testing for
clinical decisions.

The method draws on unique sequence matching described in
[FastGT](https://pmc.ncbi.nlm.nih.gov/articles/PMC5451431/) and
[KAGE](https://doi.org/10.1186/s13059-022-02771-2). Their published
genotyping performance does not transfer to this evidence counter.

## Depth and structural evidence

`site_depths` measures each depth-limited reference anchor once. A single
projected track gives Q20 depth, with separate states for saturation and
mapping ambiguity. If only alignment depth runs exist, the result names
fragment depth explicitly. Absent runs are missing. Counts from distinct
tracks never pool. For multiple-base targets the entire span must pass.
Only the callset, panel and measured evidence together permit promotion.

`structural_review` evaluates unresolved, anchored long deletions with
31–100,000 reference bases. Check the interval after the retained anchor,
copy count, breakpoints, masks, event filters and coverage together. A
deletion signal, conflicting observations, masking, depth alone and
insufficient evidence are distinct outcomes. None supplies a clinical
genotype. Sparse callsets and arrays retain their original gaps.

## Comparing research cutoffs

By default `compare_thresholds` reuses one snapshot and one set of
observations. `sensitivity.profiles` reports the three settings below and
`sensitivity.changes` identifies changed states. For screening, each row
identifies the gene and exact allele. For CFTR, each change names the
profile that differs from the default repeat decision. Inspect the primary
result separately for any explicit overrides. Set `compare_thresholds` to
false to skip these paired comparisons.

| Profile | Minimum read depth / reference pairs / per direction | CFTR pairs per tract / minimum fraction / combined |
| --- | --- | --- |
| default | 10 / 5 / 2 | 3 / 25% / 75% |
| relaxed | 8 / 3 / 1 | 2 / 20% / 70% |
| strict | 15 / 8 / 3 | 6 / 35% / 80% |

The callset stays fixed in the three profiles. Without a matching retained
panel and track, `no_comparable_read_evidence` leaves the callset counts
unchanged. A fresh targeted FASTQ scan returns observations only.


Hold the approved snapshot and ClinVar release constant. Change one
parameter per call to measure its effect. For example, use
`genomi.invoke` with the following input and compare with empty `params`.

```json
{"tool":"rare_variants.screen_secondary_findings","params":{"min_read_depth":8}}
```

| Parameter | Default | Applies to |
| --- | ---: | --- |
| `min_block_depth` | 10 | Screening only. A different floor on recorded gVCF MIN_DP yields separate `block_depth_sensitivity` counts across the same alleles. |
| `min_read_depth` | 10 | Minimum retained Q20 depth over the reference span. |
| `min_reference_pairs` | 5 | Matching pairs, also required as distinct spanning sequences for short events. |
| `min_reads_per_direction` | 2 | Reference observations required on each strand at each base. |
| `min_pairs_per_tract` | 3 | CFTR candidate support in each window of `active_genome_index.inspect_reads`. |

The three retained read settings apply to screening from the index,
`active_genome_index.classify_genotype_support` and `variant.resolve`.
The original genotype thresholds stay separate. [GVCF MIN_DP](https://gatk.broadinstitute.org/hc/en-us/articles/360035531812-GVCF-Genomic-Variant-Call-Format)
records the lowest depth in the block. It cannot identify the depth of a
particular base. The two sensitivity counts may overlap and must never be
added. Only a retained assessment with the requisite observations can
change technical coverage. A relaxed floor cannot restore omitted reads
or bypass conflicts, ambiguous mapping, masks or missing data.

The schema declares each operation's ranges and defaults. Omitted inputs
appear in `defaults_applied`. Check effective `criteria` in the result.
Overrides expire after the call. Reuse the same parameters for comparisons.
Sensitivity runs use the same evidence and provide no independent confirmation.
