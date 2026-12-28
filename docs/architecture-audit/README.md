# What Genomi should own

Engineering decision record · 13 December 2026 · baseline `ad80204` · initial runtime `277bf64` · [approved interface changes](#approved-interface-changes) · [AGI 12 storage](measurements.md#agi-12-storage-and-reuse) · [compact reader trial](measurements.md#compact-reader-trial) · [cross-format fidelity](measurements.md#fidelity-across-supported-inputs)

**Keep a narrow, local research engine.** Give agents reliable access to approved samples, allele-aware evidence with explicit gaps, reproducible quantitative checks and changes across releases. Let the agent choose hypotheses, sources, comparisons, quality policy and conclusions. Use ordinary scientific software directly wherever those protections add little. Treat MCP as one transport. A general scientific agent already has a programming environment.

[Results and reproduction](measurements.md) · [Decisions for all capabilities](inventory.md) · [Research and competing designs](research.md) · [Operation manifest](operations.tsv) · [Library manifest](libraries.tsv) · [Replay scripts](../../scripts/audit/)

## Why change the boundary

Five ordinary product feedback images pointed to a failure of coverage and communication. People appreciated clear explanations but had to ask again to discover what the first search omitted. Common susceptibility, conflicting assertions, phase assumptions and inheritance can get lost when only one source or a short list of findings is emphasized. Those reports motivated questions about the product. They are neither verified scientific claims nor validation labels. We excluded competitive evaluation materials. All analyses here used public human data or synthetic examples in isolated local stores.

A useful review must be able to distinguish at least four independently testable statements.

1. The input supports this observation for this person on this assembly.
2. The named source has this assertion for this allele and condition in this release.
3. The analysis can or cannot use this observation under its assumptions.
4. Other evidence was outside the search, missing, filtered, truncated or contradictory.

Consider a phased public call with two alternate copies at an SNV inside a homozygous deletion. Both records exist. Counting the SNV directly in an ancestry panel gives a confident number. The new reader returns the records for inspection, withholds the dosage and supplies the covering position. That changes the evidence used downstream. Returning more description of the SNV alone would not fix it.

The existing broad review already separates curated markers and ClinVar groups. On a synthetic 151-match case, one 19,818-byte review represented pathogenic, conflicting and association evidence, retained the uncovered marker and exposed the haplotype assumption. The two separate scans used 44,529 bytes and provided more detail. Polygenic scoring remained outside the review. Missing ClinVar produced a partial review and a library request. [Behavioral tests](../../tests/test_personal_research.py) also check effect-allele direction and contradictions. Keep this as an optional bounded view. Showing an inferred diplotype alongside an unobserved site still risks overinterpretation. A copy count conditional on a haplotype assumption cannot establish phase or a measured second genotype. Prefer separate observations, hypotheses and alternatives in a future revision. No preset ordering of diseases can make the review exhaustive.

## Findings that changed the implementation

| Decision | Falsifiable evidence and scope |
|---|---|
| Enforce one complete personal callset at reader and operation boundaries | Multiple samples, sampled inputs and partial reference passes are different states. A convenient first row cannot identify a person. [Downstream matrix](../../tests/test_active_genome_index_downstream_contract.py) and [genotype cases](../../tests/test_genotype_integrity.py) exercise the supported paths. |
| Preserve the evidence at the actual base | Merging different depth or quality bands changed downstream callability. Schema 9 preserves boundaries, honors sample length, filters and minimum depth and masks overlapping evidence. [Reference regressions](../../tests/test_reference_confidence.py) cover immediate and deferred ingestion. The space cost is substantial. |
| Keep raw observations distinct from inferred dosage | [GIAB and 1000 Genomes cases](../../tests/test_public_vcf_contract.py) check multi-ALT order and dosage, mismatched reference, a deletion interior and contradictory phased calls. Withhold discordant calls, filtered records and zero-minimum-depth reference blocks. Default bcftools normalization stops on REF disagreement. |
| Bind a score to the consumed coordinates and all terms | A harmonized public example maps a term to a different base. Truncated, conflicting or mislabeled imports and caches now fail. Skipped terms remain in the denominator. [Build cases](../../tests/test_prs_score_builds.py) and [accounting](../../tests/test_prs_accounting.py) demonstrate changes in eligibility. |
| Withhold unjustified population placement | Even 23/24 observed markers can span just one of two required directions. The reference percentile disappears while the raw calculation survives. Disjoint sample identifiers also block comparative inference. [Reference tests](../../tests/test_prs_reference_distribution.py). |
| Amortize only within an approved computation | Six whole-autosome evidence calls spent most time repeatedly checking the same large artifact. Local composition shares an unchanged attestation and checks each authorization. A snapshot change, revocation or altered bytes blocks affected calls. [Integrity tests](../../tests/test_agi_revision_integrity.py). |
| Reduce cost at its source | Sparse point seeks, regional QC without a callset histogram, deferred numeric imports, background completion polling and narrower named discovery all have [measured effects](measurements.md). The follow-up below also reduces default discovery. |

## How to use the local boundary

A trusted local Python process can use the installed package in the **same approved host session**. Example for the public HG002 GRCh38 fixture after ingestion and approval, with no install or selection side effects requested by the example.

```python
from genomi.analysis import analyze

loci = [(44000047, "A", "G"), (44161039, "GTT", "GT")]
calls = [
    ("active_genome_index.classify_genotype_support",
     dict(chrom="19", pos=pos, ref=ref, alt=alt))
    for pos, ref, alt in loci
]
calls.append(("active_genome_index.classify_region_callability",
              dict(region="19:44000033-44000047")))
rows = analyze(calls)
for (name, _), row in zip(calls, rows):
    print(name, row.get("agi_snapshot_id"), row.get("support_status"),
          row.get("callability_status"), row.get("evidence_envelope"))
```

Read the full result locally before inferring anything. Keep machine observations, defaults, scope and unresolved cases with the analysis. A variant-only input cannot establish normal sequence between anchors. Avoid sending unnecessary sample details into model context.

For row-oriented analysis, use [GenomeTables](../../src/genomi/tables.py) in the same approved session.
For example, to inspect overlapping records for an in-memory list of one-based positions

```python
from genomi.tables import GenomeTables

sites = [{"chrom": "1", "pos": 120000}, {"chrom": "1", "pos": 120003}]
with GenomeTables() as genome:
    table = genome.join_sites(sites, genome_build="GRCh38")
    counts = [(row["site"], len(row["records"])) for row in table]
    scope = table.result["evidence_envelope"]
```

A TSV or sites-only VCF path also works. Each row retains its original fields.
An empty record list describes an index lookup and cannot establish a reference genotype.
`genome.query_matches(genes=[...])` returns the full filtered ClinVar selection.
`genome.check_score_overlap(pgs_id)` exposes every selected term and retains
the review criteria in `table.metadata`. Iterate inside the block. Each pass reads
fresh rows from the verified file, so changing one row cannot affect a later pass.
The overlap calculation still needs memory for the score. When connecting to an
older host that writes a compact JSON document, the client also loads the full
review on each pass.

For a synchronous adapter to an existing approved host, use `GenomeTables(call, workspace=path)`.
The callback receives an operation name and a parameter dictionary and returns the decoded
result dictionary. The workspace must be local, private and writable at the same absolute
path on both sides. The client verifies the output digest and counts, requires one registered
genome revision throughout, and removes its temporary files when the block exits. Inspect
`TableError.result` for a failed operation. An access failure is never an empty table.

[analyze](../../src/genomi/analysis.py) accepts an ordered iterable of name and parameter pairs. All names and schemas are validated before execution. Invalid requests raise `OperationError`. During execution domain errors return presented entries in place, and unexpected exceptions can interrupt later calls. Results stay in order. One invocation is synchronous and non-atomic. The current 69 evidence operations include 16 marked mutating and 24 declaring external I/O, with possible overlap. Inspect [the manifest](operations.tsv) and obtain any necessary authorization first. There is no sandbox or network consent implicit in importing Python. Administrative actions, approvals, installing resources and Lab orchestration stay outside the function. For long jobs use the resumable host interface.

The [scope](../../src/genomi/active_genome_index/read_scope.py) reuses verification only for unchanged registered artifacts within one synchronous computation. The file identity, size, mtime, ctime, digest and snapshot checks complement the existing immutable revision mechanism. Reads still pass through the reader and session gate. Multiple **registered genome** revisions cannot contribute successful reads in one batch. This guarantee excludes live sources, other local state and journal writes. It assumes honest local filesystem metadata and a trusted process. No global time-to-live approval cache. [Anonymous session tests](../../tests/test_anonymous_sessions.py) exercise process isolation and child-worker continuity. Hosts must supply distinct explicit session identities for distinct chats and avoid reusing context overrides. Multiplexing users in one process requires additional isolation. Remote Lab access remains separate.

## Target architecture and migration order

**Now, implemented.** Keep one validated dispatch path with two clients, MCP for interactive and resumable work and Python for local composition. Route registered reads through one scoped reader. Keep the source registry, consent checks and evidence contract common to both. Preserve typed errors across the boundary. No agent-written program executes on a remote Genomi server.

**Previous storage change.** AGI 10 stores long INFO fields losslessly in SQLite. On [two public inputs](measurements.md#agi-annotation-storage-on-master) registered storage fell from 7.33 to 4.43 GB on HG002 and stayed at 40 MB on HG00096. The reader retains sample-specific filtering, annotation boundaries and the actual end of merged reference runs. ClinVar applies both site and genotype filters. The immutable copy and whole-file verification still dominate small investigations.

**AGI 11.** Use [grouped intervals](../../src/genomi/active_genome_index/reader.py) for repeated local windows. The reader opens one connection for `query_regions([("19", 44000033, 44000047), ("19", 44161039, 44161040)])` and returns one group per input in order. Coordinates are one-based and inclusive. The default 200-record cap applies to each group. A full page may omit further records. Partial coverage results withhold totals because unseen variants can invalidate apparent coverage. Use this method when the analysis already depends on the approved reader. For raw extraction, an [open indexed VCF](measurements.md#native-file-lifetime-changes-the-decision) beat grouped SQL on both public files and avoided its extra setup. For already sorted disjoint blocks, Python binary search beats both the original and revised SQL plans in our synthetic test.

**AGI 12.** [Lossless annotation blocks](../../src/genomi/active_genome_index/agi_info.py) and a sparse record-kind index cut one HG002 database from 2.07 to 1.05 GB. For completed single-pass VCF imports via `genomi.parse_source`, [publication](../../src/genomi/active_genome_index/source_intake/published.py) also releases the new working database after registration. The parse output `agi_path` points to the published revision. The registry's `agi_build_path` can name a work file that no longer exists. An identical reparse can reuse the verified snapshot. The fresh registered footprint fell from 4.14 to 1.05 GB. Scattered reads with full annotations cost more CPU. The first [native prototype](measurements.md#agi-12-storage-and-reuse) needs only 158 MB for raw coordinate and identifier access on this file. The [compact reader trial](measurements.md#compact-reader-trial) fits the BGZF plus a directory of sample-specific spans and identifiers into 171 MB. It reuses the existing evidence logic for four reader methods. Keep AGI 12 in production until the alternative has independent registration, wide-query support and comparable end-to-end measurements.

**Evidence policy.** Filter failed sample calls before limiting a passing-record query. A hard dosage may still use an observed genotype without reported quality. A secondary finding needs support at the site and for the matched call. Weak, incomplete and contradictory matches appear under `unresolved_matches` and cannot contribute to the reporting rule. Reassess previous negative screens and apparent hits if the input had missing depth or genotype quality, mixed sample filters, overlapping events or conflicting records. Keep raw observations available.

**Private research.** Registered evidence reads and writes now participate in the same snapshot scope as the genome. Private variant findings inherit its assembly. Shared research queries exclude private rows and the standard shared store refuses private writes. A synthetic test reproduced a previous path that put private findings in the shared store. The change neither locates nor removes any historical records. Older clients and direct file readers can still see any such rows. Review historical files separately under explicit authorization before distributing them. Explicit standalone databases remain caller-managed. Binding the genome revision does not freeze the mutable contents of an evidence store.

**Array intake correction.** [Testing all ten input types](measurements.md#fidelity-across-supported-inputs) found no compression mismatch. It exposed an earlier parsing error. Empty final genotype fields could disappear, a partial AncestryDNA pair could become a single called allele and an unsupported three-base string could receive a dosage. New imports keep these observations as no-calls. Existing snapshots preserve their old interpretation. Run `genomi.parse_source` again on the approved original array file to refresh a prior AGI 12 import. The first reimport rebuilds older array rows and subsequent identical imports can reuse the new revision. No force flag or schema edit is needed.

**Upgrade boundary.** Review the scope of the supported update. The current updater can refresh libraries, rebuild retrieval indexes and schedule a background reparse for **every registered stale index with an available intake source**, even for a targeted library selection. A missing source is reported as skipped. The scheduling loop does not establish fresh chat approval for each source. Run an update only where that maintenance scope is authorized. After update, restart the server and host. Indexes older than AGI 12 require a reparse from the approved source. Never patch the version number in place. Verify completion including the reference pass before negative inference. If the original input is unavailable or no longer approved, leave the result blocked. Check available space first. A new build temporarily needs room for its canonical input, shards, working file and published revision. Existing snapshots remain on disk. This release has no automatic history pruning. Deferred gVCF builds, arrays, bundles, derived sequencing inputs and standalone builders still retain their work files. A forced reparse creates another revision. Reassigning a registered genome cannot change an established assembly. Reimport rejected score files with verified builds and counts and re-evaluate dependent reference panels and saved interpretations. Reopen only the desired session context. No existing user's installation, library set, index or journal was migrated for this audit.

**Next, in priority order**

1. **Make the compact reader independent.** Preserve already published reference extents when converting an approved revision. For new imports, define deterministic reference runs across worker and pass boundaries. Pin the file set, sample, build and readiness in one durable registry transaction. Test interrupted publication, restart and revocation. Compare fresh sessions and disjoint panels with an equally cached AGI 12 reader. Measure whole-genome joins, long events, arrays, deferred passes and large identifier sets before expanding coverage. Retain the structured reader for workloads that need full scans, relational joins or unsupported inputs.
2. **Separate measurement quality from model policy.** Offer explicit hard-call versus quality-qualified dosage with method-specific thresholds, declared defaults and per-term exclusions. Evaluate against PLINK and pgsc_calc with matched missingness, ploidy, score normalization and ancestry assumptions. Check independent held-out calibration by cohort. Preserve raw values if adjustment is undefined. Full-rank but unstable projections, linked markers, low positive depth, unknown phase, copy number and ambiguous cross-build mappings remain open. No general statistical or clinical validation follows from these fixtures.
3. **Make evidence dependencies queryable.** Start with indexed relational tables. Identify observations by approved snapshot, sequence digest, normalized interval and allele, sample scope and raw record pointer. Store source assertions separately by source, release digest, record, condition and review basis. Store computation edges to exact input versions, transforms, method revision, parameters, defaults and assumptions. Let the agent link hypotheses, contrary evidence and conclusions. Keep protected edges in the same authorization scope. An rsID alone cannot be a join key.
4. **Make follow-up proportional to change.** Persist a release-specific reverse index of affected identities. On a new library, genome or phenotype, compute inserted, changed and removed keys and invalidate descendants. Recompute only authorized stale nodes, keep previous outputs addressable and explain the dependency path. Retain a full rebuild for changed normalization or incomplete manifests. Compare the delta result with a full recomputation including deletions, aliases, conflicting releases and retractions. Require equality and measure the change fraction where the full rebuild wins. Current ClinVar comparison is a useful correctness oracle and still scans broadly.
5. **Shrink the distribution and interface.** Move Lab and cloud dependencies into explicitly installed extras, collapse trivial verbs and generate schema, help and Python bindings from one contract. Require reproducible minimal installation, operation parity for retained tools, and paired same-agent outcome tests on unseen public investigations before changing defaults. Preserve migration through `genomi update` with no legacy dispatch branches. Treat separate graph infrastructure, a new column store for one person and a new agent planner as unproven costs.

## Approved interface changes

Owner approval covered discovery and evidence presentation. The [design principles](../../AGENTS.md) specify progressive disclosure and lossless compact representation. Those interface changes preserve the reader boundary, central library manager, source-specific priors and session approval. The later AGI 11 evidence and AGI 12 storage changes are described above.

* **Catalog search.** Use `genomi.list_resources` with `{"tools":{"match":"min_depth region"}}` for a literal search across names, titles, capabilities, descriptions, parameter names, input choices and declared sources. Exact output identifiers are searchable too. Narrow a broad match list or request the definition by exact name. The search never selects a tool for execution.
* **Discovery.** `tools/list` returns the default tools and a capability index. Use `genomi.list_resources` with `{"tools":{}}` when the host shows only the default schemas. The `capability` and `namespace` selectors list the available values. For example, `{"tools":{"capability":"ancestry"}}` returns the definitions and guidance for that category. Discovery grants no access to genome data.
* **Evidence.** Full presentation remains the default. Hosts may pass `{"tool":"clinvar.scan_candidates","params":{},"view":"compact"}` to `genomi.invoke` in an approved session. A completed background job can encode repeated objects using one ordered column list and a value array for each row. No scientific record is dropped to get the reduction. Different key sets stay in object form, preserving missing versus null. The envelope, defaults, conflicting groups and limitations stay available. Use the returned `check` when a job is pending. For full replay use `full_trace.operation` with `full_trace.params`. Read `operation_result`. Replay uses the original job, the normal context checks and a digest of the full presented result. It cannot reconstruct an expired job. Python, inline execution and results without a size benefit keep full presentation.

See the [follow-up measurements](measurements.md#approved-interface-follow-up) for the savings, replay cost and limits.

## Independent challenge

Three reviewers worked in separate Git worktrees and examined functionality beyond the patches. The [follow-up](measurements.md#sample-filtering-and-catalog-search) includes independent checks of annotations, schema migration, sample filters, lifted alleles and discovery. Counts overlap and should not be added to the full suite.

| Review | Challenge and resolution |
|---|---|
| Genome architecture and performance | The reviewer tested immediate and deferred ingestion, confidence, filters and overlap. The broad run passed 253 tests and 1,120 subtests. A follow-up passed 78 and 23. We accepted larger heterogeneous reference storage after showing that coarse merging changes which bases pass a threshold. We rejected a general speed claim after timing tabix. |
| Scientific validity and provenance | The reviewer checked 142 tests and 35 subtests on the integrated candidate and separately ran 89 score tests and 30 ancestry and public VCF tests after follow-ups. The review changed score denominators, build checks, rank handling and the attribution of covering records. A second probe led to the zero-depth exclusion. A general policy for weak hard calls remains open. |
| Host interface, privacy and maintenance | The reviewer tested discovery, job behavior, session boundaries and the cost of general wrappers. The integrated check covered 180 tests and 329 subtests, with all catalog definitions checked. The review prompted session isolation and a cross-snapshot rejection test. A [same-agent trial](measurements.md#same-agent-comparison) found little advantage on simple work. Keep one shared contract and avoid porting more trivial computations. |

The integrated branch also ran the complete suite after all runtime changes. The independent checks were scoped and took place at intermediate revisions. There was no blinded scientific adjudication.

**Stopping rule.** The demonstrated advantages are narrower than the product ambition. The evidence justifies the integrity checks, scoped composition and a small set of reusable joins. It does not justify a universal research interface, immediate wholesale storage replacement, or an agent-independent scientific ranking. The remaining questions require representative repeated use, independent cohorts and outcome studies. Adding workflows around the current examples would not resolve them.
