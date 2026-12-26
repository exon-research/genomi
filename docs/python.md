# Compare local callsets in Python

Use `Callsets` for files you explicitly supply in this process. For a registered
genome, [GenomeTables](architecture-audit/README.md) reads the approved snapshot
and exports annotation matches and score evidence. Opening `Callsets` leaves the
registry and active genome alone.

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
  A BED is optional for each label. It describes exactly the intervals supplied.
- All coordinates must use the same assembly. Check `panel.inputs` for the selected
  samples and `header_build`. A missing value means the header gave no recognized
  assembly. Genomi rejects conflicting recognized declarations. It does no liftover.
  Older indexes require rebuilding or independent verification before allowing
  `allow_older_index=True`. Timestamps cannot establish index correctness.
- Use one-based inclusive query coordinates. BED is zero-based, half-open.
  `join_sites` accepts Python mappings, a TSV or an eight-column sites-only VCF.
  Map other headers with `columns={"chrom": "chr", "pos": "position"}`. Include
  `ref` and `alt` together for allele links. Omit `end` for spans inferred from REF.
  A missing mapped endpoint yields `missing_coordinates`.
- Groups preserve filtered, repeated and disagreeing records. Check each record's
  `filter`, `sample`, `record_kind` and `span_basis` where present. An allele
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
