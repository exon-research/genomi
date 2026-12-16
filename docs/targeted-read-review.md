# Targeted FASTQ review

The secondary-findings screen can check the original sequencing evidence for
listed alleles that the approved AGI could not assess. Supply both local
paths explicitly in the current session. No separate import, whole-genome
alignment or new AGI is needed. Without the pair, the screen uses the AGI
alone. A full FASTQ import remains a separate operation.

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
