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
