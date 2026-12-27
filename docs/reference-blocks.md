# Check score terms inside gVCF reference blocks

A gVCF reference block records a genotype over an interval. The REF string
at its start does not identify the next base. Supplying the sample assembly's
FASTA lets the reader check that later base. A FASTA alone cannot supply a
sample genotype.

Use `reference_fasta` with `prs.check_score_overlap` or `prs.calculate_score`.
Pass the same local file when continuing the review or calculating a score.
The operations read plain, gzip and BGZF FASTA with complete primary
chromosomes. A file may contain a subset. Missing chromosomes stay unresolved
where sequence is needed. A wrong sequence or duplicate alias for a requested
chromosome invalidates the operation, as does a file with no requested
primary contig. Alternate loci and decoys
cannot establish the sequence at a primary coordinate.

In Python, work within an approved session with an imported score.

```python
from genomi.tables import GenomeTables

with GenomeTables() as genome:
    table = genome.check_score_overlap(
        score_id, reference_fasta=fasta_path, term_status="matched"
    )
    for term in table:
        evidence = term["sample_record"]
        if evidence.get("reference_base_source") == "verified_fasta":
            print(term["source_row_number"], term["pos"], evidence["reference_base"])
```

For a supplied chromosome, the reader also checks point-record REF against
the assembly. Conflicting genotype calls cannot establish a shared dosage,
even if their counts for the effect allele agree.

The row preserves the observed block's position, end and REF. Its
`reference_base` belongs to the term's position. The sample QC includes the
verified contig fingerprints and the number of matched terms using that
sequence. Count repeated score terms separately. A measured zero contributes
to coverage. An unresolved genotype has no known contribution.

## Scope

Interior inference applies only to two distinct single-base alleles and an
all-reference haploid or diploid block spanning the term, including END.
The anchor must match, the term base must be a declared allele, and
the observation must have positive depth and genotype quality or recognized
provider evidence. Filters, conflicts, no-calls and event masks still apply.
No reference sequence can turn a missing variant-only record into evidence
of a reference genotype. Overlap alone cannot establish predictive accuracy.

## Why a rank may be unavailable

Removing reference genotypes can change the distribution of the comparison
panel even when all removed terms contributed zero to the person's sum.
When an unresolved term has a reference block, a calculation that otherwise
meets the overlap threshold returns its raw subtotal and withholds the
percentile and z-score. The comparison gives the status
`not_comparable_unresolved_reference_blocks` and the number of unresolved
terms. The `check_with_reference_fasta` action requests sequence for eligible
chromosomes still absent. Sequencing evidence and quality requirements
continue to apply.

A second check compares the sample's unresolved terms with the actual
panel. When it holds a nonzero-weight term with missing or conflicting
sample evidence, the comparison returns
`not_comparable_incomplete_sample_genotypes` and the number of such terms.
This conservative rule keeps the tool from ranking a subset that may have
been selected by the sample's own genotype. It does not classify the cause
of missingness. Terms absent from the panel, dropped during coordinate
transfer or excluded by allele policy cannot trigger this second check.

## Sequence identity

The reader checks chromosome length and the SAM M5 checksum of uppercase
bases in file order before using those same bases. It ignores FASTA indexes
for this check. The dictionary values are from the Broad
[GRCh37 assembly19](https://storage.googleapis.com/gcp-public-data--broad-references/hg19/v0/Homo_sapiens_assembly19.dict)
and [GRCh38 assembly38](https://storage.googleapis.com/gcp-public-data--broad-references/hg38/v0/Homo_sapiens_assembly38.dict)
dictionaries. The 25 GRCh38 primary records agree with the
[1000 Genomes full analysis set](https://1000genomes.s3.amazonaws.com/technical/reference/GRCh38_reference_genome/GRCh38_full_analysis_set_plus_decoy_hla.dict).
A reference with hard masking or a different mitochondrial sequence can have
the same coordinate system and a different sequence checksum. Only matching
sequences qualify.
