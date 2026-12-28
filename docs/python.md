# Analyze local VCFs in Python

Use `GenotypePanel` to read many samples in one VCF and `Callsets` to compare
records across files. Both work on data you explicitly supply, without
changing the active genome. Only open data you have permission to read.
For a registered genome, [GenomeTables](architecture-audit/README.md) reads
the approved snapshot and exports annotation matches and score evidence.

## Reuse nearby pysam reads

If you query overlapping regions of a local indexed VCF or BCF many
times, `VariantWindows` reads nearby records together. Keep your existing
pysam record logic. Its `fetch` method takes the exact contig name and
**zero-based, half-open** coordinates, as in `pysam.VariantFile.fetch`.

```python
from genomi import VariantWindows

with VariantWindows("samples.vcf.gz") as vcf:
    for start, stop in [(100, 200), (150, 205)]:
        for row in vcf.fetch("chr1", start, stop):
            print(row.pos, row.alleles, row.samples[0]["GT"])
```

You can edit the returned records without affecting a later query.
Keep their shared header unchanged. Pass a single result stream to
`Callsets.decode` or `GenotypePanel.decode` to work with observations or
arrays. Those methods use one-based inclusive positions where required.

Use a matching adjacent `.tbi` or `.csi` file. Results depend on the
supplied index and pysam's record spans. This reader makes no assembly
or callability decision. One window stays in memory until the next miss or
close. A miss normally reads whole `window_size` blocks (default 16,384
bases). In dense regions the reader can reuse a shorter interval of up to
`max_records` records (default 2,048) and adjust the next window to local
density. It keeps records at the same start together. If the requested
interval doesn't fit, it uses a direct indexed query. VCF windows containing
records whose span differs from REF length also use direct queries because
tabix and pysam may disagree on their span.

Lower the limit for wide rows. Finish iterators promptly because open
iterators can keep earlier records alive. For scattered queries or a single
scan, direct pysam access usually needs less work.

## Compare samples and alleles across VCFs

Open a panel for each file. Use one assembly. Choose samples separately
per file and verify their identities before comparing shared names.

```python
from genomi import GenotypePanel
import numpy as np

with (
    GenotypePanel("first.vcf.gz", genome_build="GRCh38") as first,
    GenotypePanel("second.vcf.gz", genome_build="GRCh38") as second,
):
    sources = {"a": first, "b": second}
    for block in GenotypePanel.align(sources, "1", shared=True):
        a, b = block["a"], block["b"]
        x = a.dosage()
        y = b.dosage()
        comparable = np.isfinite(x) & np.isfinite(y)
        comparable &= a.called_ploidy() == b.called_ploidy()
        differences = comparable & (x != y)
        print(block.shared_samples, block.pos, block.ref, block.alt)
        print(differences.sum(axis=1), comparable.sum(axis=1))
```

Each row is a literal REF and individual ALT at an exact POS, in coordinate
and allele order. ALT order may differ by file. Only A, C, G and T sequences
participate, ignoring case. Symbolic alleles and reference blocks supply no
literal ALT rows. By default both files must use the same assembly and
representation. The join does no normalization or quality filtering. There must be at
most one spelling of the requested contig per file. As with `batches`, use
one-based inclusive limits and optionally `positions`.

The default `join="inner"` keeps allele keys found in every source.
Use `join="outer"` for the union. `a.position_count` counts records starting
at the position, even those with other alleles. `a.match_count` counts records
matching the exact key. Missing and duplicate matches yield NaN, as do
unresolved genotypes. `a.dosage()` counts copies of the matched ALT in each
selected sample. `a.called_ploidy()` gives the corresponding denominators.
A zero dosage can include other ALTs.

Pass `shared=True` to `align` to select names present in all panels in the
first panel's selected order. This applies before decoding, so each batch's
GT, phase, dosage and FORMAT columns agree. An empty intersection raises
`ValueError`. Without this option each panel keeps its selected columns.
You can still pass `shared=True` to an individual dosage or FORMAT method
to project just that result. Site INFO can describe the full source cohort.

Use a separate mask for each source when you need only unique positions
and biallelic records. Counts include other records at the same start even
if their alleles do not occur in the other file. Apply masks before comparing
values. Combine them across sources for a complete-case analysis.

```python
keep = (a.position_count == 1) & a.biallelic & (a.filters == "PASS")
keep &= (b.position_count == 1) & b.biallelic & (b.filters == "PASS")
for calls in (a, b):
    print(calls.fields("FT")["FT"][keep])
    depth = calls.numeric_fields("DP")["DP"]
    print(depth.values[keep], depth.lengths[keep])
```

`filters`, `fields` and `numeric_fields` use the same aligned rows as dosage.
For absent or duplicate allele matches, FILTER and text fields are `None`,
numeric lengths are zero and numeric values are NaN. A literal dot in a field
remains a dot as text or a single NaN component in numeric data. Numeric
arrays have a final component axis. Components stay in each record's source
order, including allele-indexed lists. Check the source FORMAT declaration
and match count before interpreting missing entries.

For unique matches, `a.batch` retains original genotype indices, phase,
FILTER and FORMAT fields in matched row order. It is `None` if there are
no unique matches. `a.indices` maps these rows to the shared allele axis.
`a.alt_index` gives the target ALT's one-based index in each original record.
A record can appear once per matched allele. `a.shared_columns` indexes its
shared samples. For example, given a nonempty batch, apply a record filter
to a new mask and read phase separators in shared column order.

```python
passed = np.zeros(len(block.pos), dtype=bool)
if a.batch is not None:
    passed[a.indices] = a.batch.filters == "PASS"
    phase = a.batch.phase[:, a.shared_columns]
```

The merge buffers the current position and up to `batch_size` allele rows.
Only emitted unique matches are decoded into genotype arrays. Use smaller
batches for wide cohorts.

### Join GRCh37 and GRCh38 substitutions

Pass `snv_chains` to `align` with a local directory containing
`hg19ToHg38.over.chain.gz` and `hg38ToHg19.over.chain.gz`. Supply and verify
both UCSC files yourself. The first panel sets the chromosome coordinates,
selection and allele order. The reader requires a unique mapping in both
directions on the same chromosome. It complements reverse-strand SNVs for
comparison and keeps original allele indices, phase and FORMAT values.

```python
with (
    GenotypePanel("array.vcf.gz", genome_build="GRCh37") as old,
    GenotypePanel("panel.vcf.gz", genome_build="GRCh38") as new,
):
    for block in GenotypePanel.align(
        {"old": old, "new": new}, "1", snv_chains="chains", join="left", shared=True
    ):
        m = block.liftover
        print(m.source_build, m.target_build, m.chain_sha256)
        print(block.pos, m.pos, m.strand, block["new"].match_count)
```

The default inner join keeps matches present in every source. A left join
keeps every literal A/C/G/T substitution in the first panel. A zero in
`m.pos` and empty strand flag an unaccepted mapping. At mapped positions
`position_count` includes mismatched alleles. Compare `match_count` and
check duplicate positions before using dosage. There is no REF/ALT swap,
indel conversion or inference of missing calls. Matching alleles across
files does not verify either reference against a FASTA. The two digests
identify the forward and return files used by this scan.

For repeated regions, parse both chains once and pass the snapshot to
`align` as `snv_chains=pair`. Its source build must match the first panel.
Changes on disk take effect only when you load a new pair or supply a
directory again. You can also use the snapshot for single positions.

```python
from genomi import LocalChainPair

pair = LocalChainPair("chains", "GRCh37", "GRCh38")
hit = pair.map_position("1", 120001)
if hit is not None:
    chrom, position, strand = hit
```

Both positions are one-based. A point can map to a different chromosome.
Check the returned chromosome and strand before comparing alleles. A
missing or ambiguous reciprocal mapping gives `None`.

## Keep a filtered pysam stream

Use `GenotypePanel.decode` to analyze records you already selected or changed.
For example, this caller masks low-depth diploid calls before calculating dosage.
The threshold is illustrative. Choose filtering rules for your data.
Check the actual filter keys. In pysam, a membership test for `PASS`
can also match an unassessed site (`.`).

```python
import pysam
from genomi import GenotypePanel

def keep(records):
    for record in records:
        if tuple(record.filter) != ("PASS",):
            continue
        for sample in record.samples.values():
            depth = sample.get("DP")
            if len(sample.get("GT") or ()) == 2 and (depth is None or depth < 20):
                sample["GT"] = (None, None)
        yield record

with pysam.VariantFile("cohort.bcf") as source:
    for batch in GenotypePanel.decode(keep(source), genome_build="GRCh38"):
        print(batch.samples, batch.pos, batch.dosage(1))
```

Only records yielded by the caller enter the matrix. This preserves site
filters, masked genotypes, repeats and input order even at a shared position.
Each batch covers one contig. Pass `samples=` with ordered names to reorder
or subset the columns. A header sample view or a string array also works in
the indexed reader. Site INFO remains the caller's responsibility after edits.

Use records from one unchanged pysam header and keep the source open.
This reads from the current iterator position and can read one row ahead at
a contig change. There is no index lookup or temporary export. Values follow
pysam's VCF serialization, including float rounding and missing fields. For
original VCF text use the indexed reader below. Empty streams produce no
batches, so there is no record header to check.

## Inspect one sample from supplied records

`Callsets.decode` returns one sample group, ready for inspection or
`project_haplotypes`. Pass a filtered pysam VCF or BCF stream, or raw
tab-delimited VCF lines with their header. No index or export is needed.

```python
import pysam
from genomi import Callsets, project_haplotypes

with pysam.VariantFile("cohort.bcf") as source:
    kept = (r for r in source if tuple(r.filter) == ("PASS",))
    group = Callsets.decode(
        kept, "1", 101, 103, genome_build="GRCh38",
        sample="A", header=source.header,
    )
for record in group["records"]:
    print(record["sample"], record["filter"], record["allele_counts"])

# The supplied reference for this synthetic interval is ACG.
header = "#CHROM\tPOS\tID\tREF\tALT\tQUAL\tFILTER\tINFO\tFORMAT\tA"
rows = ["chr1\t102\t.\tC\tT\t.\tPASS\t.\tGT:DP\t0|1:31"]
group = Callsets.decode(rows, "1", 101, 103, genome_build="GRCh38", header=header)
print(project_haplotypes(group, "ACG").pairs)  # (('ACG', 'ATG'),)
```

Use one unchanged pysam header. Live records supply it automatically.
Pass `header=source.header` when filtering could leave an empty iterator.
Values reflect pysam's VCF serialization at each yield, including edits,
masked genotypes, rounding and missing values. Site INFO can still
describe the original cohort.
For original field text, supply raw rows with the full VCF header as text
or lines including `#CHROM`. The header can also start the stream. Raw rows
must follow that sample order. The header alone identifies their columns.
Select `sample=` by name for multi-sample input.

The call consumes the stream once and retains overlaps in input order,
including duplicates and failed filters. Use the one-based inclusive
coordinates and optional `ref` and `alt` of `query`. Include upstream records
that may span the interval. An empty group means no overlap among the
supplied rows. It provides no evidence about omitted records or callability.

To reuse one sample selection across windows, validate the header once
with `Callsets.decoder`. Pass just the data rows for each window.
The decoder retains a copy of text headers. If you pass a live pysam
header, it also checks for changes on each call. Each group stands alone.

```python
decode = Callsets.decoder(header, genome_build="GRCh38", sample="A")
for left, right, records in [(101, 103, rows), (150, 160, [])]:
    group = decode(records, "1", left, right)
    print(group["coverage_state"], len(group["records"]))
```

## Read a multi-sample VCF into NumPy

```python
from genomi import GenotypePanel

with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
    print(panel.header_build, panel.contigs, panel.samples)
    for batch in panel.batches("1", 100, 5000):
        print(batch.chrom, batch.pos, batch.ref, batch.alt)
        print(batch.gt.shape, batch.ploidy, batch.phased)
        print(batch.alleles(), batch.dosage(1), batch.filters, batch.field("FT"))
        qc = batch.fields("DP", "AD", "GQ")
        print(qc["DP"], qc["AD"], qc["GQ"])
```

`batch.alleles()` maps each GT index to its original REF or ALT text.
The object array has the same axes as `batch.gt` (record, sample, copy).
For `0|.` it retains the reference and returns `None` for the missing slot.
Padding and gVCF placeholders also give `None`. Other symbols such as
`*` or `<DEL>` remain text. Check phase and block membership before linking
alleles on different rows.

By default each batch contains up to 512 records from one contig, with every
sample in header order. Pass `samples=["b", "a"]` to the constructor to select
and order columns. Use `panel.batches(batch_size=128)` to read the entire
index in smaller batches. A region selects one-based inclusive POS, including
aliases such as `chr1`. Duplicates remain separate. An empty result does not
establish a genotype.

Pass `packed=True` to `batches` or `decode` to keep calls in memory for
repeat queries. Use `batch.pack()` on an existing batch. The site columns
and sample order stay available without decoding genotypes. Packing and
unpacking copy the site columns, so edits to an expanded batch do not
change the saved evidence.

```python
with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
    for block in panel.batches("1", packed=True):
        print(block.calls.shape, block.calls.nbytes)
        gt, phase = block.calls.unpack([0])  # first record, all samples
        print(block.pos[0], gt[0], phase[0])
```

Use `block.calls.unpack(rows)` with zero-based row indices, or omit `rows`
for all records. For complete diploid GTs with indices 0 or 1 and a single
separator style, `block.calls.bits` holds two bits per sample, in copy order,
most significant first with zero padding at each row end. Read
`block.calls.uniform_phased` for the separator of that view. Other layouts
return `None` for `bits` and retain all copies and phase codes. Use
`block.unpack()` to restore the full batch, including FORMAT text. The
byte count above covers the stored genotype and phase payload only.

For a sparse list, pass one-based integer positions on the file's assembly.
A single chromosome accepts an iterable, including a NumPy column. Use a
mapping to select several chromosomes. The panel checks POS before decoding
sample fields.

```python
from tempfile import TemporaryDirectory

with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
    for batch in panel.batches("1", positions=[100, 5000]):
        print(batch.pos, batch.ids, batch.ref, batch.alt)
    sites = {"1": [100, 5000], "2": [900]}
    with TemporaryDirectory() as work:
        with panel.arrays(workspace=work, positions=sites) as folder:
            print((folder / "records.tsv").read_text())
```

Use unpadded decimal POS in the source VCF. Tabix may index a padded POS
at another coordinate. Both `GenotypePanel` and `Callsets`
reject padded positions they encounter, but an index can miss them entirely.
They check observed record starts against declared contig lengths and known
assembly bounds. This does not check the reference sequence or structural
variant endpoints. The two supported sequence dictionaries use a 16,569-base
mitochondrial reference. An explicit 16,571-base mitochondrial length on
GRCh37 uses the declared bound for [legacy UCSC hg19](https://www.genome.ucsc.edu/FAQ/FAQgenes.html).
Check sequence identity before comparing these records across files.
Mitochondrial length alone cannot identify the nuclear assembly.

Positions must lie within any explicit start and end. Repeating a request
selects that position once. A shared iterator in a mapping supplies the
same positions to each of its chromosomes.
All records starting there are retained in scan order, including different
alleles and failed filters. An upstream record spanning a site does not
select it. Check REF, ALT, and the sample call before comparing dosages.

The array manifest adds `selection.positions` with the number of distinct
requested coordinates, including misses, and their SHA-256. To reproduce
the digest, merge chromosome aliases (drop a single `chr` prefix unless repeated,
use `MT` for `M`), sort by chromosome text then integer position, and hash UTF-8
lines of `chrom<TAB>pos<LF>`.

- `gt[record, sample, copy]` contains VCF allele indices. Zero denotes REF.
  Positive indices refer to that record's ALT list in order. A dot is −1.
  Absent slots are −2. Ploidy counts the encoded slots, including dots.
  With no GT in FORMAT all slots are absent and ploidy is zero.
- `dosage(i)` counts copies for a specific index, including symbolic entries.
  A missing or incomplete GT, a called placeholder such as `<NON_REF>`,
  or an index absent from the row yields NaN. `called` requires a resolved
  genotype. Check site filters and sample FT separately.
- `phase` has the same shape as `gt`. It stores 1 for a pipe, 0 for a slash,
  −1 for an omitted first indicator and −2 for padding. `phased` marks
  multi-copy calls with only phased separators. Check `called` and phase sets
  such as `field("PS")` before comparing order across sites.
- `field(name)` returns FORMAT strings or `None` for an omitted field.
  Use `fields("DP", "AD", "GQ")` to extract several arrays in one pass. Each
  array follows the record and sample order of `gt`. Literal dots stay visible
  and comma-separated values stay together. Site fields `ids`, `qual`,
  `filters` and `info` preserve the VCF text. INFO may summarize the original
  cohort even after sample selection.

For VCF paths, `GenotypePanel` and `Callsets` require one adjacent tabix
or CSI index and a declared genome build. See the index checks below.

## Analyze numeric sample fields

Use `batch.numeric_fields("DP", "AD")` to request numeric FORMAT values in
one pass. For instance, compare depth with the sum of a sample's reported
allele depths. Check the source header for the field definitions and units.

```python
import numpy as np

fields = batch.numeric_fields("DP", "AD")
depth = fields["DP"].values[:, :, 0]
counts = fields["AD"]
complete = (counts.lengths > 0) & (
    np.isfinite(counts.values).sum(axis=2) == counts.lengths
)
total = np.where(complete, np.nansum(counts.values, axis=2), np.nan)
difference = depth - total
```

Values are float64 with axes for record, selected sample and list component,
even for scalar fields. Each key uses its widest list in the batch, with at
least one slot. Lengths count components in the source. For example,
`4,.,7` has length three, a dot has length one and an omitted value has
length zero. Both explicit dots and unused slots contain NaN. These lengths
do not certify that the caller supplied every expected entry.

The reader preserves component order and applies no quality filters. Choose
numeric fields explicitly. It does not infer the meaning, type or expected
length from a key. Use `batch.gt` for GT. Invalid numbers, nonfinite values,
nonzero values rounded to zero and integer tokens that lose precision raise
`ValueError`. Decimal and exponent notation use float64 rounding. Use
`batch.fields("DP", "AD")` to keep the original text. The
`max_bytes` parameter limits the combined size of the returned numeric arrays
(default 1 GiB). Use smaller batches for long lists.

## Reuse a panel in local programs

A script, notebook or subprocess can read the same temporary NumPy files.
Provide an existing private directory for the session. The example computes
copy totals for each alternate allele in record order.

```python
from pathlib import Path
import numpy as np
from genomi import GenotypePanel

private_dir = Path("analysis")
private_dir.mkdir(mode=0o700, exist_ok=True)
with GenotypePanel("cohort.vcf.gz", genome_build="GRCh38") as panel:
    with panel.arrays(
        "1", 100, 5000, workspace=private_dir, matrices=["dosage"]
    ) as folder:
        data = np.load(folder / "dosage.npy", mmap_mode="r", allow_pickle=False)
        called_samples = np.isfinite(data).sum(axis=1)
        copies = np.nansum(data, axis=1)
        del data
```

`copies` counts observed copies. Check `called_samples` before interpreting
a zero. A sample can have more or fewer than two copies. Check ploidy and
filter status before computing a frequency.

| File | Meaning |
| --- | --- |
| `samples.tsv` | Sample names in array column order |
| `records.tsv` | Record number and original site columns, with one-based POS |
| `gt.npy`, `phase.npy` | Record by sample by copy, with the same codes as a batch and padding across all selected records |
| `called.npy` | Complete resolved genotypes by record and sample |
| `alleles.tsv` | One row per original alternate allele, with record number and the VCF allele index |
| `dosage.npy` | Copies of each allele row by sample, with NaN for incomplete or unresolved calls |
| `format.tsv` | Full sample text keyed by record and column number for records with extra FORMAT fields such as FT or PS |
| `manifest.json` | Selection, dimensions, interpretation and SHA-256 checksums |

TSV rows and sample columns are numbered from zero. Read the tab-separated
fields literally, without quoting or automatic missing-value conversion.
An ALT of `.` contributes a record and no dosage row. Symbolic and spanning
deletion alleles keep their own indexes. Duplicates stay separate. The
selection preserves filters and INFO, including original cohort statistics.
Check sample filters and phase sets before using calls across records.

By default, `arrays()` writes all four matrices. Pass a nonempty list of
distinct names from `gt`, `phase`, `called` and `dosage` to limit which
NumPy files are created. The example writes just `dosage.npy`. Every
selection keeps the TSV tables, including any additional sample fields,
and a manifest listing the files present. Selecting fewer matrices saves
space. It does not redact sample information.

To share numeric sample fields across programs, pass
`numeric_fields=["DP", "AD"]` to `panel.arrays()`. To skip the four standard
matrices, also pass `matrices=[]`. Each requested key adds two files. For AD,
`format.AD.npy` holds values and `length.AD.npy` holds lengths. Look up the
filenames and padding width in the manifest's `numeric_fields` entry.
Each field is padded across the entire selection. Both files count against
the output limit. The original sample text remains in `format.tsv`.

The panel is scanned twice to establish the dimensions and then write arrays
in batches. For a single pass use `batches()`. Array creation limits the total
output to 1 GiB by default. Set `max_bytes` explicitly to change the limit.
Finish all reads and close memory maps inside the context. On exit, including
after an exception, Genomi removes the temporary subdirectory. Do not reuse
the data outside the authorized session.

## Make a table of observed bases

`Callsets.base_calls` returns ordinary dictionaries. Supply one-based point
coordinates and optional genomic REF and ALT bases. The site inputs and
column mappings are the same as for `join_sites` below.

```python
import pandas as pd
import pysam
from genomi import Callsets

sites = [{"chrom": "1", "pos": 125, "ref": "A", "alt": "C"}]
with pysam.FastaFile("reference.fa") as fasta, Callsets(
    {"first": "first.vcf.gz", "second": "second.vcf.gz"},
    beds={"first": "first.bed"},
    genome_build="GRCh38",
) as panel:
    rows = panel.base_calls(sites, reference=fasta.fetch, fields=["DP", "FT"])
    frame = pd.DataFrame.from_records(rows)
    print(frame[["site_number", "label", "status", "record_count",
                 "bases", "alt_copies", "filter", "format_DP", "format_FT"]])
```

Each site and source appears even when the VCF has no record. `site_number`
starts at one and follows input order. `mask_overlap` describes the target,
`record_mask_overlap` the record span. A mask alone supplies no bases.

- `literal` means the called alleles map base for base to the requested
  position. `reference_block` means a complete reference GT covers it.
  `bases` preserves the original `gt` separator and copy order.
- An optional `reference(chrom, start, stop)` must return sequence text from
  the same assembly, using zero-based half-open coordinates and the target
  chromosome spelling. The callback checks the record anchor and target.
  Beyond the recorded REF, a block needs this reference to resolve the base.
  Genomi cannot establish the assembly or index integrity of a callback.
  `block_extent` distinguishes sample-specific `FORMAT/LEN`, the legacy
  `INFO/END` fallback for reference blocks, and the encoded REF span.
- `ref_copies`, `alt_copies` and `other_copies` require a single resolved
  record and both requested alleles. Two overlapping records yield two rows
  and no aggregate counts, even if their observations agree. Inspect `status`,
  `coverage_state`, `record_pos`, `record_end`, `record_ref` and `record_alt`.
  Missing calls, missing reference, conflicting bases and unresolved changes
  in sequence length remain uncounted. Use `join_sites` for indel targets.
- No FILTER, depth, genotype quality or sample FT thresholds are applied.
  `format_` columns keep the selected FORMAT strings. A field absent from
  FORMAT is `None`. Explicit dots and omitted trailing values remain `"."` and
  `""` respectively. Apply a quality policy before interpreting the counts.

## Compare records across files

```python
from genomi import Callsets

with Callsets(
    {"first": "first.vcf.gz", "second": "second.vcf.gz"},
    genome_build="GRCh38",
    beds={"first": "first.bed", "second": "second.bed.gz"},
) as panel:
    print(panel.inputs)
    for name, group in panel.query("chr1", 125, ref="A", alt="C").items():
        print(name, group["coverage_state"], group["mask_overlap"])
        for record in group["records"]:
            print(record["filter"], record["sample"], record["allele_links"])

    # Scan the union of observed ALTs without creating a target list.
    for allele in panel.iter_alleles("1", 100, 5000):
        for name, group in allele["samples"].items():
            copies = [record["copies"] for record in group["records"]]
            print(allele["pos"], allele["ref"], allele["alt"], name, copies)

    sites = [{"chrom": 1, "pos": 125}, {"chrom": 2, "pos": 315}]
    for row in panel.join_sites(sites):
        print(row["site"], {k: len(v["records"]) for k, v in row["samples"].items()})
```

- Use one local BGZF VCF and one adjacent `.tbi` or `.csi` per label. To compare
  columns in one VCF, reuse its path and pass `samples={"first": "A", "second": "B"}`.
  Genomi opens that path once and reads each requested region once per contig.
  Each label keeps its own sample and optional BED intervals.
- All coordinates must use the same assembly. Check `panel.inputs` for the selected
  samples and `header_build`. A missing value means the header gave no recognized
  assembly. Genomi rejects conflicting recognized declarations. It does no liftover.
  Older indexes require rebuilding or independent verification before allowing
  `allow_older_index=True`. Timestamps cannot establish index correctness.
- Use one-based inclusive query coordinates. BED is zero-based, half-open.
  `join_sites` accepts Python mappings, a pandas DataFrame, a TSV or an
  eight-column sites-only VCF.
  Map other headers with `columns={"chrom": "chr", "pos": "position"}`. Include
  `ref` and `alt` together for allele links. Omit `end` for spans inferred from REF.
  A missing mapped endpoint yields `missing_coordinates`.
- Groups preserve filtered, repeated and disagreeing records. Check each record's
  `filter`, `sample`, `record_kind` and `span_basis` where present. An indexed
  VCF record with a POS beyond known contig limits raises `ValueError`.
  A record starting inside the contig and extending past its end retains
  the raw genotype and a `reason` with `allele_counts=None`. Check the
  requested span and each row. A target beyond the contig limit has no
  copy count even after allele trimming. An allele
  link compares exact or minimally trimmed literal alleles. It carries the number
  of copies, including zero, or `None` when unresolved. It does no repeat
  realignment or haplotype reconstruction. A padded REF match is local to that
  allele. It cannot establish a callable reference run.
- `iter_alleles()` visits all literal A/C/G/T alternate alleles by chromosome
  and coordinate in one pass. A supplied interval selects anchors. Each group
  preserves the ALT index, original genotype, duplicate observations and filter
  status. Empty records mean no matching ALT. A zero dosage requires an explicit
  call. A `None` dosage indicates an unresolved genotype. Other ALTs such as `*`
  retain their slots in the source record and create no literal comparison key.
  `trim=True` matches minimal representations and checks overlapping REF bases.
  Group masks describe the emitted key and record masks describe original spans.
- Point queries and scans depend on the index, which
  can miss events with implicit spans. An empty lookup and a BED interval alone
  cannot establish a genotype. For a full scan of a large annotation table against
  one registered sample use `GenomeTables.join_sites`.


## Join a pandas table without exporting a TSV

Pass a DataFrame to either `Callsets.join_sites` or `GenomeTables.join_sites`.
The reader streams the rows in order. Repeated rows keep separate one-based
site numbers. Put any required identifiers in columns. The DataFrame index
is ignored.

```python
import pandas as pd
from genomi import Callsets

sites = pd.DataFrame({
    "chrom": ["1", "1", "2"],
    "pos": pd.array([100, None, 300], dtype="Int64"),
})
with Callsets({"sample": "sample.vcf.gz"}, genome_build="GRCh38") as panel:
    for row in panel.join_sites(sites):
        group = row["samples"]["sample"]
        print(row["site_number"], group.get("reason", group["coverage_state"]))
```

Use distinct string column names. Read coordinates as text or nullable
integers to avoid rounding. A whole float64 coordinate is accepted. Lower
precision floating columns, including categorical and sparse coordinates,
can lose position information and are rejected. If coordinate precision was
lost before creating the frame, reload the original source.
Missing cells become empty fields. Row 2 above yields `missing_coordinates`.
A missing REF in a mapped allele pair produces an empty list of links.
Remaining cells follow the same plain text rules as
mapping inputs. Other input formats work without pandas installed.

## Compare the sequences implied by a group of calls

Different VCF rows can describe the same edits. For example, a two-base
substitution can also be recorded as two adjacent substitutions. If both
are heterozygous, their relative phase can change the answer.

```python
import pysam
from genomi import Callsets, project_haplotypes

# Use the exact reference for this assembly and inclusive interval.
start, end = 101, 120
with pysam.FastaFile("GRCh38.fa") as fasta:
    reference = fasta.fetch("chr1", start - 1, end)
with Callsets({"a": "a.vcf.gz", "b": "b.vcf.gz"}, genome_build="GRCh38") as calls:
    groups = calls.query("1", start, end)

for name, group in groups.items():
    result = project_haplotypes(group, reference)
    for i in result.unverified_filters:
        print(name, group["records"][i])
    if result.reason:
        print(name, result.reason, result.record_index)
        continue
    print(name, len(result.pairs))
```

Pass one sample group from `Callsets.decode`, `query` or `join_sites`, or
one region from `active_genome_index.query_records`. This calculation reads no files.
The reference must contain only A/C/G/T. Check its provenance and the build.
Every REF must match the supplied bases. Each entry in `pairs` contains the
two resulting sequences in lexical order. The order has no parental meaning.
A pair shared by two results establishes compatibility under the supplied
edits. Other possible pairs may disagree.

The function applies every observed call, including filtered calls.
`unverified_filters` lists zero-based input rows with a non-PASS or
unassessed site FILTER or declared sample FT. Apply your own quality policy
and check coverage separately. All bases outside recorded edits come from
the supplied reference. They carry no evidence of a reference call. An empty
group produces no pairs. A padded reference call retained at just its anchor
must still match the complete supplied REF. Its padding does not extend
the observed coverage. The observation readers mark any window extending
past the end of a known nuclear chromosome or a VCF contig with a declared
length. Projection stops at that mark even when the window includes records.
A retained index uses its stored header. Aliases such as MT and chrM must
agree on length. Check contigs without known lengths against the matching
reference dictionary.

The window must contain complete, nonoverlapping, literal diploid calls.
Separate unphased genotypes and distinct phase sets can flip independently.
Fully phased calls without phase fields share implicit order on a contig.
A missing value in a declared PS field gives no connection. Named PSL copies
can link different records. Rearrangement ordering with PSO is unsupported.
Overlaps, missing alleles, unsupported calls or inconsistent phase block
the whole projection. `record_index` identifies the blocking row where possible.

The default limits are 256 configurations before removing duplicate pairs
and 16,777,216 output bases summed across both copies and all configurations.
Use `max_configurations` and `max_bases` to change them. Exceeding a limit
returns a reason and no pairs.
