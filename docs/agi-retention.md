# Reading the AGI retention receipt

A completed, uncapped import reports what the current snapshot can answer with
the original drive disconnected. Open `preservation` in `genomi.parse_source`
or `active_genome_index.summarize`. If a reference pass is still pending,
wait for its final receipt. The summary uses the approved snapshot and works
even when the original paths have changed.

## Interpreting phased records

When comparing calls for the same sample at a locus, check the original
genotype and phase fields together. A fully phased genotype with a numeric
`PS` uses the order of copies within that set. A `PSL` names each linked
copy separately, so the same copy can move between positions. See the
[VCF 4.5 specification](https://samtools.github.io/hts-specs/VCFv4.5.pdf).
A disagreement about a shared copy can leave genotype support unresolved
even when the total allele counts agree.

Genomi uses the implicit set for fully phased calls without either field.
Missing phase values, including omitted trailing values, do not establish
a link. The comparison does not infer phase, interpret derivative chromosome
order from `PSO` or connect named copies across chromosomes.

## Check each input

`input_scope` identifies each member by number and format. A paired FASTQ
delivery is one read source keyed by the first mate. The member number also
selects evidence for `active_genome_index.inspect_reads`.

| Input | What the receipt tells you |
| --- | --- |
| Consumer arrays | Only assayed sites can be represented. Unassayed sites remain unknown. |
| VCF, gVCF and genome bundles | Check `retained_evidence` for actual call records, reference blocks and no-calls. A missing variant alone cannot establish a reference genotype. |
| Dedicated CNV and SV members in grouped imports | The scope distinguishes copy number from structural events. Review their intervals separately from small variants. |
| BAM and CRAM | Check measured fragment depth and the genome track separately. A CRAM archive can require its matching reference to decode. |
| Paired FASTQ | Check the genome track, retained example state, target count and CFTR repeat state independently. A panel can retain counts after the example budget fills. |

Read the per-member details in `retained_evidence` at import or in
`combined_evidence` on a summary. Check rejected targets, covered positions,
omissions and quality limits. A genome track can have gaps. An observed
repeat or read count alone does not establish a genotype.

`offline_operations` describes capabilities within this retained scope.
An operation can still require local reference data, public evidence
libraries, approval, or an additional input for an append. A known
`not_supplied` gap cannot be repaired by archiving the same delivery.
A compact snapshot lists work that `requires_external_originals`.
With complete storage, `requires_archive` identifies work that depends on
the preserved originals. Reanalysis of read data can also require a matching
reference. BAM and CRAM files can only recover the reads and qualities that
were actually retained by the upstream producer.

## Verify before retiring a local copy

1. Run `active_genome_index.verify_integrity` on the intended snapshot.
   Check `integrity`, and for complete storage check that `original_bytes`
   is verified. An import receipt or summary alone cannot attest to a
   separate backup. The checks describe only the current operation.
2. Review `backup.export_scope`. An analysis-only backup contains retained
   evidence. A complete backup also carries the original archive. Keep
   an independently recoverable copy of anything needed beyond this scope.
3. After confirming the destination, use `active_genome_index.export_backup`.
   Keep the returned SHA-256 digest separately. Run
   `active_genome_index.verify_backup` against the backup and that digest.
   Check the origin snapshot identifier and `includes_archive`. A backup
   can have its own new snapshot identifier.
4. Test the intended offline queries. A successful verification proves
   integrity within the recorded scope. It cannot prove future analytical
   sufficiency or continued availability of an external download.

Genomi leaves originals in place unless the user separately requests a
supported move. Treat both the AGI and portable backups as private data.
See [AGI storage and recovery](agi-storage.md) for the storage modes.
