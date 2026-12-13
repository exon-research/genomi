# Measurement record and replay

[Decision](README.md) · [Scripts](../../scripts/audit/) · [Run outputs](results/) · [Inventory](inventory.md)

Runtime `277bf64` against `ad80204` where paired. Linux x86-64, Python 3.13.5, pysam 0.24.0, bcftools and htslib 1.21, NumPy 2.4.5, Biopython 1.87, DuckDB 1.5.3, jsonschema 4.26.0. One shared host, overlapping work including tests, sequential methods and no OS cache eviction. “First” is a cold invocation at the named boundary. Input hash verification and a sequential target selection pass warm the filesystem. These timings are descriptive. They do not establish portable speed ratios or statistical significance. Memory uses Linux process high-water RSS in KiB, cumulative within a run, with child indexer separate. No user data or model billing records.

## Two independent public callsets

* [NIST GIAB HG002 v4.2.1 GRCh38 autosomes](https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/giab/release/AshkenazimTrio/HG002_NA24385_son/NISTv4.2.1/GRCh38/HG002_GRCh38_1_22_v4.2.1_benchmark.vcf.gz), 4,048,342 records. SHA-256 `adb4d4a50048aa13353a06b84fcfcbca09a5d17525efaa4cea44f8822e81175c`.
* [1000 Genomes Phase 3 v5a GRCh37 chromosome 22](https://1000genomes.s3.amazonaws.com/release/20130502/ALL.chr22.phase3_shapeit2_mvncall_integrated_v5a.20130502.genotypes.vcf.gz), source SHA-256 `5d52145d6e3be132dc19ff525af2ae2e792511e60c49c148cb8eee669f114c2c`. HG00096 only, 54,175 non-reference records after selection. Reduced SHA-256 `5625b1c6beab22c0ba800e35dd72d2470bb75dbf4f07581f98ec10b73e174d34`. Compression versions matter for this hash.

The first callset is public reference material for evaluating genome calls. Neither input supplies research questions, answers, trajectories or scoring criteria. No private genome, competitive evaluation or external agent run supplied validation labels.

[genome.py](../../scripts/audit/genome.py) checks input hashes and assembly, builds a fresh tabix index for timing, then uses the prepared identical input and existing tabix index for reads. It takes the first 256 records at stride floor(N/256), queries their **positions**, retains all records starting at each site and checks POS, REF, ordered ALTs and ordered genotype indices. Comparison includes parsing bcftools output and reopening the compressed input each iteration. It excludes writing the native target list. Genomi reader times use a ready authorized reader. The cost to create it appears separately.

| First / median subsequent, ms | [HG002](results/repgiab.txt) | [HG00096](results/repkg.txt) |
|---|---:|---:|
| bcftools index, one build | 4,532.5 | 32.3 |
| Genomi parse and register, one build | 68,399.6 | 1,882.9 |
| Authorize and verify, including artifact digest | 2,830.2 / 2,829.7 | 23.1 / 22.4 |
| pysam fetch, 256 positions | 94.4 / 76.9 | 57.7 / 52.3 |
| bcftools query -R, 256 positions | 78.9 / 80.6 | 28.5 / 30.5 |
| Reader, 256 positions | 33.1 / 32.6 | 43.2 / 35.4 |
| pysam additive panel | 75.5 / 72.7 | 40.0 / 42.0 |
| Reader additive panel | 80.2 / 85.5 | 15.1 / 10.7 |
| First schema setup, one invocation | 1,077.4 | 1,579.1 |
| Six independent validated QC operations | 17,525.0 / 16,975.0 | 254.7 / 241.6 |
| One local batch of those six operations | 2,915.7 / 2,916.5 | 149.1 / 138.3 |

Each query cohort used one first run plus four repeats, except for verification and the two six-call paths which used two repeats after the first. Medians of two are especially noisy. The six calls use the first eligible sequence ALT at each of six sampled loci. The scalar comparison uses current validated dispatch and presentation, with no MCP round trips. The program checks equality of support state, envelope, sample observation, applied defaults and snapshot. All six HG002 states were supported. All six HG00096 states were unknown with genotype-only evidence. Missing confidence remained visible. One batch was 5.82× faster on HG002 and 1.75× on HG00096. A previous HG002 pass before the final depth exclusion measured 17.52 s versus 3.11 s. The new API saves repeated verification within a computation. It still executes six scientific operations and retains the full outputs locally.

**Correctness.** Both ordinary methods and the reader agreed at 512/512 sampled positions. These are positive, regularly spaced records. This checks representation fidelity. Phase-set equivalence and sensitivity at unsampled or absent sites remain untested. Only autosomes were tested at scale. The artificial additive panel takes singleton biallelic SNVs and alternates weights ±0.125. It tests arithmetic, with no trait interpretation. All 213/213 HG002 contributions and 213/214 HG00096 contributions matched the independent allele-count calculation among accepted terms. Matched sums were 0 and −0.5 respectively. Per-term assertions matter because sums can cancel.

One withheld term materially changes the second calculation. The direct point calculation yields two C copies at rs11912354. A separate overlap query finds both esv3647283 (22, positions 19947294–19947361) and the SNV at 19947347, each phased `1|1`. The revised panel returns `overlapping_variant` and the covering anchor. The separate multiallelic rs60160543 `2|2` gives dosage 2 for C. [The regression](../../tests/test_public_vcf_contract.py) checks both the PRS primitive and ancestry. An experienced analyst can recover the same warning with bcftools and an explicit overlap policy. There is no claim that Genomi resolved the underlying haplotype.

| Footprint in bytes unless stated | HG002 | HG00096 |
|---|---:|---:|
| Compressed VCF | 156,252,944 | 1,702,534 |
| Tabix index | 1,649,423 | 19,501 |
| Entire Genomi data root after parse, including retained artifacts | 7,329,084,366 | 40,170,450 |
| bcftools indexer peak KiB | 31,372 | 31,096 |
| Python peak through pysam reads, KiB | 48,072 | 32,832 |
| Python peak after Genomi parse, KiB | 572,680 | 104,592 |

Size is the sum of logical file lengths. Original input is external to the Genomi root. Temporary build space, public download, sample extraction, reference library setup and external processes beyond the reported indexer are excluded. Do not budget only the final size.

**Historical break-even.** These figures apply to the original runner. See [the later persistent-handle comparison](#native-file-lifetime-changes-the-decision) before choosing an engine. Let B be Genomi build time less tabix build time, V one verification, P the faster comparable ordinary query and R the ready reader. For a single scoped computation the optimistic crossover is ceil((B + V)/(P − R)). When verification recurs every request, use ceil(B/(P − R − V)). A nonpositive denominator means no crossover under those assumptions.

* HG002 point reads need about **1,507 batches of 256** with a single verification, or about 386,000 lookups. Fresh verification each time loses indefinitely. HG00096 has no crossover against the native target list. The HG002 sparse panel loses even warm.
* For the smaller HG00096 panel against the measured pysam loop the optimistic threshold is **60 panels**, or **208** paying verification each time. These are timing projections with a deliberate semantic difference on one unresolved term. A native vectorized implementation, caching application results or keeping a pysam handle open could remove the crossover.
* Neither calculation includes per-operation schema or presentation costs. A host with a tabix file and a single lookup should use it. Genomi's strongest case is avoiding repeated semantic errors across analyses.

## Failure cases and recovery

| Experiment | Consequential outcome |
|---|---|
| [gVCF confidence](../../tests/test_reference_confidence.py) | Two adjacent blocks derived from GATK's NA12878 example have minima 34 and 37. At depth 35 only the latter qualifies. Two following blocks lack evidence. On 65 bases, the qualifying interval is 10001617–10001627. A spanning zero minimum no longer supplies panel dosage. A no-call, failed sample filter, alternate call or weak point can mask a base even inside a reference block. |
| [Normalization](../../tests/test_external_layers_wrappers.py) | A synthetic mismatched REF could be exchanged with ALT by bcftools under `s`, changing `0/1` to `1/0`. The wrapper now defaults to `e`. Verify assembly and reference before retrying. Normalization cannot repair an unknown strand by itself. |
| [Score build](../../tests/test_prs_score_builds.py) | A PGS000116 example term has original rs1921 position 949608 and harmonized position 1014228. Synthetic calls differ at those bases. The GRCh38 term uses dosage 1 and contribution −0.003965. Conflicting build headers, a one-row file declaring 50 and invalid cached metadata block use or require reimport. Headerless custom files still rely on the declared build. |
| [Incomplete score](../../tests/test_prs_accounting.py) | One usable row plus three skipped rows is 25% coverage. At 50% minimum it fails. Under permissive test thresholds the raw partial value 0.2 survives, with incomplete accounting, no percentile and no inferred bound for unreadable weights. |
| [Population reference](../../tests/test_prs_reference_distribution.py) | The controlled 23/24-marker projection lost a component. The earlier comparison could yield a percentile near 25.21. Now the result reports rank 1, withholds comparative placement and preserves the raw score 2.45. Disjoint sample identifiers likewise cannot produce an adjusted distribution. |
| [Approval, mutation and retry](../../tests/test_agi_revision_integrity.py) | A bad schema stops the entire batch before dispatch. Revocation, artifact changes and switching to another approved person after item one produce a typed failure on item two. Earlier successful calls remain. Start a new approved computation for a different snapshot. |
| [Longitudinal comparison](results/releases.json) | Synthetic releases gave 2 reclassifications, 1 new, 1 lost, 1 review change, 2 unchanged in both implementations. Python parse / record / first comparison / median ten repeats took 0.102 / 0.094 / 0.097 / 0.059 ms, Genomi 99.8 / 28.0 / 28.7 / 14.0 ms. Count-only output 118 bytes versus 5,551 with trace. Genomi rejected a changed release bearing the same date. The simple count diff lacked that check. Require a verified replacement source. [Further cases](../../tests/test_longitudinal_research.py) exercise rollback, lost records, stale pages and approval withdrawal. |

These cases test particular mechanisms. They supply no population risk calibration, diagnostic performance, cohort selection guarantee, whole-genome recall estimate or validation for every source format.

## Execution and context

[Baseline](results/base-summary.txt) and [candidate](results/core-summary.txt) reruns on synthetic inputs used the same scripts. No absolute latency is a CI pass condition.

* For 100,000 SNVs and one reference block, the nine-base regional QC result stayed identical. First / warm median of eight fell from 112.6 / 119.8 to 9.86 / 5.02 ms. CPU median fell from 119.75 to 4.99 ms. Both indexes were 20,037,632 bytes. The regional path stopped computing a whole-callset histogram.
* With 20,000 contiguous ten-base reference blocks, uniform depth occupied 262,144 bytes in both versions. Cycling 30–34 changed 262,144 to 4,767,744 bytes and median tail reads from 2.72 to 5.64 ms. One missing depth per 50 changed 262,144 to 425,984 bytes. Collapsing those bands destroys evidence needed for later threshold changes.
* [Sparse panel test](../../tests/test_prs_dosage.py) counts SQLite virtual machine work on 100 targets in 100,000 point records. An exploratory run fell from roughly 608,000 to 9,300 instructions after changing join order. CI asserts the 100 contributions and a broad ceiling of 100,000. Work is approximately O(T log N + hits) for indexed point probes plus temporary indexing and sorting. The separate span path still visits spans, probing targets and returning overlaps. Before the point fix the HG002 warm panel took 1,134 ms in an earlier run. The final run took 85.5 ms. Different host loads limit attribution.
* Publishing a 40 ms job took a median 252.0 → 51.9 ms (five runs). A small listing through a worker took 509.4 → 333.0 ms (six). Searching 2,000 terminal files of about 23 KB took 354.3 → 7.87 ms median, but first search went 315.1 → 349.6 ms. Worker calls with that history took 877.0 → 330.7 ms median. Terminal identities save parsing on repeat. Filesystem metadata cost remains O(history). The job results and session checks remain in the normal path.
* Six alternating fresh Python imports per checkout show registry median 390.4 → 251.4 ms, median peak 52,340 → 39,720 KiB and 631 → 547 loaded modules. Deferred NumPy cost returns on numerical work. Imports exclude interpreter startup. [Baseline](results/base-ctx.txt) and [candidate](results/core-ctx.txt) include one full measurement each.

| Compact JSON, o200k_base tokens | Baseline | Candidate |
|---|---:|---:|
| Default directory, 38 tools | 15,421 | 15,421 |
| Lab subset, 19 definitions | 8,565 | 8,565 |
| Median individual named discovery | 3,790 | 2,277 |
| variant.resolve | 4,070 | 2,308 |
| prs.calculate_score | 4,534 | 2,939 |
| Genotype support | 5,808 | 3,391 |
| Sum of 125 independent exact requests' responses | 448,060 | 286,818 |

Named discovery removes sibling verb sections and preserves shared guidance. Median bytes 16,955 → 9,752. All 125 requested definitions match their catalog forms. Category expansion still carries full guidance. The sum is a stress measure. No ordinary session needs every named request. The default 69,173 bytes and 15,421 tokens remain large. These are serialized payload proxies, excluding host injection, prompt caching, model reasoning, tools hidden by hosts and generation costs.

## Approved interface follow-up

[Run outputs](results/views.txt) and [reproduction script](../../scripts/audit/views.py) at the follow-up use the same o200k_base method. Startup dropped from 38 tools (69,173 bytes, 15,421 tokens) to 19 (31,868 bytes, 6,989 tokens), a **54.7% token reduction**. With Lab enabled at startup, 38 definitions and the directory cost 15,523 tokens. A separate filtered Lab request, including the full focused skill, cost 13,126 tokens. Hosts using Lab constantly can avoid redundant discovery by enabling those contracts at startup.

| Synthetic MCP call | Full bytes / tokens | Compact bytes / tokens including handle | Full replay response tokens |
|---|---:|---:|---:|
| ClinVar candidate scan | 34,338 / 9,306 | 18,050 / 5,540 | 9,532 |
| Broad marker and ClinVar review | 19,818 / 5,391 | 16,177 / 4,572 | 5,568 |

The fixture has 151 matches including 51 conflicts. All presented records reconstructed exactly in both cases. The scan emitted 24 records from each of three groups. The 72 displayed records include 24 of the 51 conflicts. Full replay restores these 72 displayed records. Inspect the selection and page through the underlying groups to review the rest. Every emitted column value was paired with its key and compared with the full result from **the same job**. This preserves existing review bounds and pagination. The comparison makes no assertion about other records outside the original presentation. A dense table may be harder for a model to read. Keep full presentation if the host cannot process the table reliably. Replaying every compact output costs more than requesting full results initially. Counts can vary slightly with job identifiers and timestamps. No model accuracy increase was measured.

[Regression tests](../../tests/test_compact_evidence.py) check revocation, cross-session replay, changed content, delayed completion, irregular fields and unchanged envelope policy. A separate reviewer exercised stdio in core and Lab modes, including an isolated synthetic key provider for local workspace creation and inspection, reinitialization and rejection of all 19 indirect dispatch attempts. The reviewer ran 123 scoped tests and 392 subtests. A second reviewer ran 28 tests and independently verified changed-genome refusal, two pending responses followed by successful completion, full replay, and lossless reconstruction of a 100-row case containing nulls, false flags, empty strings, lists and warnings. No real patient data or external provider was used.

## Where ordinary code wins

[Local alternatives](results/alternatives.txt), first / median of 20 repeats in ms, include validated Genomi calls after schema setup. The comparison checks shared answers, then measures each native output. For one listing, the same 143-byte MCP request returned identical results inline and with detached execution. The worker median uses five repeats.

| Work | Ordinary or inline | Genomi or worker | Compact output bytes |
|---|---:|---:|---:|
| Translate 12 bases, Biopython | 0.118 / 0.010 | 0.695 / 0.124 | 6 / 848 |
| Point overlap in 10,000 one-base BED intervals | 2.81 / 2.85 | 14.30 / 13.00 | 1 / 2,108 |
| XML title with markup and directed retraction link | 0.224 / 0.039 | 1.734 / 0.348 | 38 / 1,110 |
| In-process MCP handler versus worker | 69.05 / 1.30 | 306.35 / 307.64 | 13,979 / 13,979 |

The small Python tasks target the given inputs. Full library behavior covers more cases. Extra fields have no assigned value without a demonstrated decision change.

### Same-agent comparison

A separate reviewer at `4ef7684` predeclared two tasks, used ordinary Python first on each, then Genomi in Python. One shell invocation per task and method, all first executions correct. The reviewer had read the contracts and selected the fixtures. This was unblinded and the second method benefited from prior work. Two shared inspection commands and a fixture preparation command were excluded. A later projection pass took one extra invocation per Genomi task.

* Three synthetic PubMed records included ErratumIn, RetractionIn and no listed link. Both paths preserved record order, citation IDs, relation direction and the export SHA-256. No listed link means only that the supplied record listed none.
* Three contiguous GRCh38 PASS reference blocks at 101–104, 105–106 and 107–110 used depths 18, 4 and 21 and GQ 50. At DP ≥10, GQ ≥20 and minimum fraction 0.95, both paths found 8/10 qualifying positions and withheld regional absence.

| Executable Python only | Ordinary lines / bytes | Genomi full lines / bytes | Genomi matched output lines / bytes |
|---|---:|---:|---:|
| Publication | 7 / 451 | 4 / 178 | 7 / 408 |
| Regional QC including parse | 10 / 643 | 6 / 408 | 7 / 600 |

Full stdout was 235 versus 5,332 bytes combined. Projected output was byte-identical at 235 bytes. Matched code was only 7.9% smaller (1,094 versus 1,008 UTF-8 bytes). The simple inputs demonstrate no accuracy win. The larger scientific failure cases above are deterministic implementation comparisons. They cannot measure how often a frontier agent would make mistakes under blinding. No inference to overall agent performance is warranted.

## Reproduction

Use a clean checkout with project dependencies, pytest, bcftools, tabix and the normal CI tools. Optional token counts used tiktoken 0.14.0 and its public o200k_base vocabulary. Use an empty temporary home and a filesystem with space for the genome artifacts. Save the linked public files as `hg002.vcf.gz` and `kg.vcf.gz` under the public fixture directory. Do not pass other genomes to the harness.

```bash
set -eu
export PYTHONPATH="$PWD/src:$PWD"
export TMPDIR=/path/to/disk-backed-scratch
export SQLITE_TMPDIR="$TMPDIR"
export HOME="$(mktemp -d)"
export GENOMI_HOME="$HOME/data"
unset GENOMI_CONTEXT GENOMI_SESSION_ID
public=/path/to/public-fixtures
bcftools view --no-version -s HG00096 -c 1:nref -Oz -o "$public/hg00096.vcf.gz" "$public/kg.vcf.gz"
bcftools index -t "$public/hg00096.vcf.gz"
bcftools index -t "$public/hg002.vcf.gz"
bcftools query -r 22:19947347-19947347 -f '%POS\t%ID\t%END[\t%GT]\n' "$public/hg00096.vcf.gz"
python scripts/audit/genome.py "$public/hg00096.vcf.gz" GRCh37
python scripts/audit/genome.py "$public/hg002.vcf.gz" GRCh38
python scripts/audit/span_scaling.py
python -m scripts.audit.compare_releases
python scripts/audit/alternatives.py
python scripts/audit/inventory.py
python scripts/audit/views.py
before="$(mktemp -d)"
git archive ad80204 src skills SKILL.md pyproject.toml | tar -x -C "$before"
for tree in "$before" "$PWD"; do
  export PYTHONPATH="$tree/src:$PWD"
  python scripts/audit/jobs.py
  python scripts/audit/region.py
  python scripts/audit/blocks.py
  python scripts/audit/context.py
done
export PYTHONPATH="$PWD/src:$PWD"
ruff check src tests scripts/audit
python scripts/build_skill_params.py --check
python -m pytest -q -W error
```

For fresh imports alternate `context.py --startup` five times per tree before the full invocation. Optional integration tests need local loopback, both public liftover chains, Java and the managed PharmCAT jar. The initial clean runtime candidate at `277bf64` passed **1,736 tests and 3,812 subtests** with warnings as errors, no skips, plus the locked dependency and Ruff checks. A restricted run lacked sockets and assets. The complete rerun used an isolated home with the requisite public assets and local sockets. These checks validate implementation behavior only.

## AGI annotation storage on master

The storage trial compares `b768f1b` with the schema 10 annotation codec in `1992376`. Both use a fresh home, the same approved public files above and the same disk-backed filesystem for the home and SQLite scratch. The codec ran before the final schema guards and later filter, block and catalog changes. These are full input builds. The new runner also checks raw INFO at the sampled anchors against unparsed tabix lines after the timed reads.

| Measurement | [HG002 before](results/annotations-pregiab.txt) | [HG002 packed](results/annotations-postgiab.txt) | [HG00096 before](results/annotations-prekg.txt) | [HG00096 packed](results/annotations-postkg.txt) |
|---|---:|---:|---:|---:|
| Registered home, bytes | 7,329,084,890 | 4,429,903,325 | 40,170,974 | 40,170,977 |
| Parse and register, seconds | 91.71 | 81.86 | 1.73 | 2.92 |
| Parent peak KiB at registration | 572,916 | 572,796 | 106,640 | 105,064 |
| Authorized open, repeat median ms | 4,296 | 1,967 | 20.8 | 26.6 |
| 256 anchors with open reader, repeat median ms | 75.0 | 82.3 | 35.4 | 39.0 |
| Six calls in a batch, repeat median ms | 3,751 | 1,974 | 142 | 167 |

**Result.** HG002 saved 2.90 GB (39.6%). The shorter chromosome 22 annotations yielded no meaningful storage change. All 512 sampled anchor groups matched POS, REF, ordered ALT, genotype indices and raw annotation text. All 213 matched contributions on each file agreed with the independent calculation. HG00096 retained one additional unresolved overlap. The six separate calls and batch agreed within each run, including the six unknown results on HG00096. An independent prefix check also compared all INFO fields on the first 32,000 records of each input. We did not compare every whole-genome field.

**Tradeoffs.** Both indexes retain a writable build and a physically independent approved revision. The immutable artifact still gets a full SHA-256 verification. Sharing the same inode would let a build-path edit change approved bytes. Repeated verification costs less work when the artifact shrinks. The packed HG002 home still takes about 28 times the bytes of the input plus tabix, which together occupy 157,902,367 bytes. The approved reader supplies additional genotype, interval and provenance semantics. For a standalone public position lookup tabix remains the cheaper choice.

The first 70,000 HG002 INFO values averaged 625 bytes. A trial of ISA-L zlib levels 0 and 1 yielded about 403 and 277 bytes respectively. Schema 10 uses level 1 when a field of at least 256 characters fits the 1 MiB input bound and shrinks. A bounded batch-local cache reuses identical encodings. No source or dictionary is needed to recover the text. The [reader and export tests](../../tests/test_agi_info.py) cover corruption, Unicode, maximum size, phased multiallelic samples, annotation boundaries and schema refusal. On synthetic adjacent blocks both immediate and deferred reads preserved separate notes, LEN and minimum depth, with matching exported ends. Correctly retaining these boundaries can increase row count.

**Timing limits.** The shared host varied substantially. The baseline six-call tail overlapped candidate preparation. The independent 32,000-record trials showed more serial build CPU time on both inputs. Even on HG002 the warm anchor read was slower in this pair. Use the byte count to justify the change. Treat elapsed times as observations with no general speed guarantee.

**Replay.** Use the public input preparation and [runner](../../scripts/audit/genome.py) above. Set TMPDIR and SQLITE_TMPDIR to the same private directory on a disk with room for both full databases, canonical input, shard files and index creation. The runner creates and removes isolated homes. The previous measurements in this document remain historical results for their named commits.

## Sample filtering and catalog search

A PASS site can contain a failed genotype. [Matching tests](../../tests/test_clinvar_observed_alleles.py) keep FILTER and FORMAT/FT separate. In an independent direct and lifted fixture, each assembly produced five unfiltered matches and three passing matches. PASS/LowQual and FAIL/PASS were both excluded. Raw VCF and AGI agreed, all 16 AGI matches preserved INFO, and all four cache readbacks agreed.

Literal discovery on `fe1b40b` uses all query terms and returns every match in name order. UTF-8 compact JSON for the disclosure object measured 229 bytes for `min_depth region` (one match), 593 for `overlap` (three), and 8,617 for `.` (all 125). More than 12 matches omit descriptions. Each definition is still available by exact name. These counts exclude the host wrapper. [Tests](../../tests/test_discovery_recovery.py) check keyword and parameter matches, empty results, invalid requests, broad result size and direct-only dispatch markers.

## AGI 11 intervals and evidence

**Comparison.** Rerun [genome.py](../../scripts/audit/genome.py) on the two hash-checked inputs above. The baseline is `124a8e5` with the same window loops except for the new grouped method and held-open pysam control. The first candidate included indexed windows and grouped reads before final refinements to panel planning and quality checks. The second uses `f335c9e`. The paired run adds a persistent native handle and counts by assessment state to the runner. A further panel comparison below uses the same runtime and extends the native control. The host was shared with integration tests. Tables show individual builds and medians of four warm repeats, except for two verification repeats. Use the raw files for first-call times.

| Input | AGI 10 | First AGI 11 | Final runtime | Persistent native control |
|---|---|---|---|---|
| HG002, 4,048,342 records | [baseline](results/binpre-giab.txt) | [candidate](results/binpost-giab.txt) | [repeat](results/verifiedbin-giab.txt) | [paired](results/heldbin-giab.txt) |
| HG00096 chr22, 54,175 records | [baseline](results/binpre-kg.txt) | [candidate](results/binpost-kg.txt) | [repeat](results/verifiedbin-kg.txt) | [paired](results/heldbin-kg.txt) |

| Work | HG002 baseline | First | Final | HG00096 baseline | First | Final |
|---|---:|---:|---:|---:|---:|---:|
| Registered home, decimal MB | 4,429.90 | 4,142.69 | 4,142.69 | 40.17 | 36.80 | 36.80 |
| Parse and register, s | 70.19 | 134.79 | 72.47 | 4.08 | 2.08 | 2.05 |
| Peak parent RSS at registration, KiB | 572,744 | 391,568 | 391,316 | 106,908 | 104,720 | 104,512 |
| Approval and digest, ms | 1,860.55 | 1,717.18 | 1,950.64 | 22.36 | 21.41 | 20.76 |
| 16 separate 101-base windows, ms | 232.76 | 30.09 | 34.10 | 132.10 | 34.81 | 25.91 |
| Same windows grouped, ms | unavailable | 5.78 | 6.01 | unavailable | 5.20 | 4.17 |
| 256 site assessments, ms | 88.17 | 14.92 | 16.88 | 7.22 | 8.53 | 9.21 |
| Additive panel, ms | 82.47 | 18.76 | 15.44 | 14.57 | 16.79 | 12.72 |

The HG002 home fell 6.48% and still occupies 26.24 times the 157,902,367 bytes of BGZF plus tabix. No general build or approval speedup follows. Even on an open reader the separate anchor lookup went from 37.93 to 47.59 ms on the last repeat in the table. On the smaller input the site and panel timings do not consistently favor the new reader. The index removes a duplicated spans table and redundant indexes, while keeping an independently verifiable copy.

**Scientific comparison.** Each file agreed at all 256 sampled anchors including ordered genotype indices and raw INFO. For each file compare 16 one-base queries and 16 windows of 101 bases against pysam by position, REF and ordered ALTs including multiplicity. HG002 returned 16 and 21 events, HG00096 returned 16 and 27. No mismatches for separate or grouped reads. Both revisions retained all 213 HG002 panel terms and 213 of 214 HG00096 terms. The excluded term overlapped another variant. These are sampled checks, with no claim about every genotype or disease association.

HG002 retained the same assessment digest. On HG00096 the [baseline replay](results/schema10-replay.txt) directly confirmed 256 calls marked `called` and reproduced the original digest. AGI 11 marked 255 as `low_quality_call` because the GT-only input lacked the required quality evidence and one as `conflicting_calls`. The former label includes missing measurements. It does not prove that those genotypes were wrong. A genotype-only calculation can use the hard calls under its declared assumptions. Explicit zero depth prevents a variant dosage. A secondary screen can no longer treat those same sites as confidently assessed.

**Replaying the older reader.** From the clean checkout and environment above, run the new harness against the archived runtime. Skip only the check for the unavailable grouped method. Later controls add work to the process, so timings will vary.

```bash
old="$(mktemp -d)"
git archive 124a8e5 src skills SKILL.md pyproject.toml | tar -x -C "$old"
sed '/^        grouped = measure(/,/^        ] == wanted$/d' scripts/audit/genome.py > "$old/probe.py"
PYTHONPATH="$old/src:$PWD" python "$old/probe.py" "$public/hg00096.vcf.gz" GRCh37
PYTHONPATH="$old/src:$PWD" python "$old/probe.py" "$public/hg002.vcf.gz" GRCh38
PYTHONPATH="$old/src:$PWD" python scripts/audit/span_scaling.py
```

### When simple search wins

[span_scaling.py](../../scripts/audit/span_scaling.py) generates sorted, disjoint nine-base blocks at ten-base intervals with known GQ and variable depth. CPU ms per panel after one warm-up, median of four. Input generation and build are separate in the logs. Python already holds the starts and depths. That favorable baseline implements the exact classification rule for this input and omits parsing, authorization, overlapping events and durable lookup. Every state agreed.

| Blocks | Sites | [AGI 10](results/binscale10.txt) | [Always seek](results/binscale11.txt) | [Adaptive](results/binscale-adaptive.txt) | Python bisect in adaptive run |
|---:|---:|---:|---:|---:|---:|
| 10,000 | 16 | 4.47 | 3.51 | 3.46 | 0.006 |
| 10,000 | 256 | 9.38 | 12.19 | 9.94 | 0.102 |
| 10,000 | 8,192 | 118.41 | 267.86 | 112.69 | 4.094 |
| 100,000 | 16 | 28.63 | 2.57 | 2.48 | 0.007 |
| 100,000 | 256 | 47.49 | 12.44 | 11.41 | 0.120 |
| 100,000 | 8,192 | 183.65 | 260.27 | 174.69 | 7.968 |

Always seeking lost on dense panels. The [planner](../../src/genomi/active_genome_index/intervals.py) normally makes six bin probes per chromosome alias, followed by exact overlap checks. For panels of at least 1,024 sites it probes up to 16 times panel size plus one span. If the index fits that bound it scans spans against an indexed temporary panel instead. The dosage planner counts expanded alias keys. These are empirical crossover heuristics. Highly clustered or very long intervals can still produce many candidate rows. The 100,000-block SQLite file fell from 23,166,976 to 20,267,008 bytes. Use direct search for small, disjoint arrays already held by the analysis. Use the reader for mixed evidence with approval and provenance requirements.

### Independent challenges and recovery

* **Scientific support.** Reviewers tested intervals against direct overlap and bcftools queries, including endpoints and aliases. The [durable oracle](../../tests/test_interval_access.py) compares both immediate and deferred builds across level boundaries, a 600 Mb event, gaps, truncation and duplicate targets. A truncated query that saw only the 90-base reference block would miss a deletion and overstate coverage. Returning unknown until a larger read gives 79 covered bases prevents that error. [Passing queries](../../tests/test_passing_call_queries.py) apply sample filters before pagination. A reviewer reran 12 synthetic screens on `f335c9e`. A different allele with good quality could previously rescue a match with missing GQ. Reversing agreeing duplicate rows also changed the result. [Both cases](../../tests/test_rare_variants.py) now check the matched call as well as site support before counting findings. Contradictions remain inspectable.
* **Storage.** A separate reviewer alternated old and new registration order for 32 pairs on the same 13,369,344-byte synthetic artifact and checked unchanged snapshot identity. Median repeat registration fell from 42.13 to 25.14 ms. Matching metadata now requires one digest at registration instead of two. An independent open still verifies bytes. Removing the mutable working copy defeated same-source reuse and created another revision. AGI 11 therefore retained this file. [AGI 12](#agi-12-storage-and-reuse) replaces it for completed managed VCFs. [Snapshot tests](../../tests/test_agi_revision_storage.py) cover committed WAL content and sidecar-free publication.
* **Scope and provenance.** An independent review used separate synthetic sessions, selection changes and revocation. A private row could land in shared storage. [Boundary tests](../../tests/test_agi_revision_integrity.py) cover routing, private GRCh37 variant write and retrieval, conflicting destinations and shared-store reads of historical data. Explicit standalone storage retains its own assembly behavior. A batch pins the registered genome, while evidence rows can still change. Existing private rows in a shared file remain on disk. No live journal was inspected or repaired.

### Native file lifetime changes the decision

Keeping a pysam handle alive changes the conclusion about repeated extraction. Each warm median below covers **16 windows together**. Each strategy was checked against the same record identities. Grouped Genomi timings include the connection and full record decoding. The pysam loop extracts only the fields needed for the comparison. Both start from already authorized or locally available files.

| Input and width | Reopen pysam per group, ms | Keep pysam open, ms | AGI 11 grouped, ms |
|---|---:|---:|---:|
| HG002, one base | 77.23 | 2.80 | 7.46 |
| HG002, 101 bases | 84.10 | 2.56 | 5.03 |
| HG00096, one base | 5.81 | 3.55 | 3.58 |
| HG00096, 101 bases | 4.41 | 2.95 | 3.84 |

Against reopening HG002 for every group the apparent crossover is about 956 groups of 16 windows. Divide the extra setup of 79.48 s to parse and register plus 1.98 s to open and verify, less 5.92 s for tabix, by 79.08 ms saved per group. Reusing pysam erases the saving. **No finite break-even for raw extraction** under the open-handle measurements here. A session requiring fresh approval each time is even less favorable. These timings argue for keeping grouped queries as a facility for analyses that already require Genomi. They also strengthen the case for testing a native indexed source behind the approved reader before expanding the SQL schema again.

### Can a short script recover the same exclusions?

Yes, on these two additive panels. For the known single-sample biallelic SNVs in [the runner](../../scripts/audit/genome.py), fetch all overlapping records per target on one open handle. Withhold a term unless exactly one record starts there and no other record overlaps it. Otherwise count copies of ALT 1 and multiply by the coefficient. The runner asserts equality term by term, including missing positions. This control assumes the target and alleles came directly from this file. It cannot handle arbitrary imported panels, reference blocks, alternative representations or conflicting duplicates with the generality of the reader.

| Input | Pysam, simple open count | Pysam, open with overlap check | AGI 11 ready | Agreed terms including gaps |
|---|---:|---:|---:|---:|
| [HG002](results/openpanel-giab.txt) | 25.27 ms | 27.46 ms | 14.11 ms | 213 of 213 |
| [HG00096 chr22](results/openpanel-kg.txt) | 49.31 ms | 47.87 ms | 17.35 ms | 214 of 214 |

For HG002 the open-handle comparison saves 13.35 ms per panel with matching exclusions. The build in this run took 147.59 s against 8.19 s for tabix, plus 1.75 s for verification. At those costs it takes **10,574 panels** to recover the difference. For HG00096, 3.28 s against 0.059 s plus 0.032 s for verification gives **107 panels**. Fresh verification per panel erases both savings in this run. These projections assume different queries of similar cost, one scoped computation and no reuse of final answers. An agent repeating an identical calculation could simply cache it. The results support reuse of a reader that is already needed for other reasons. They provide little reason to build a full index solely for an isolated panel. Neither comparison tests a cohort engine or estimates scientific performance on unseen work.

### Integrated checks

The final application and tests at `f335c9e` passed **1,762 tests and 3,819 subtests** in a clean detached checkout on Python 3.13.5. Warnings were errors, with no skips. The run used an isolated home, disk-backed SQLite and temporary directories, public liftover resources, PharmCAT and loopback access. The locked dependency check, Ruff 0.16.2 and generated skill parameters passed. Regenerating the contract manifests and LLM documentation produced no changes. The subsequent `9958b3d` change touched only the development harness. Both public inputs passed its full replay including the open native panel comparison. The previous reader was also replayed with that harness on HG00096, omitting only the new grouped method. No user installation or private genome was exercised.

## AGI 12 storage and reuse

**Decision.** Keep the structured reader for approved evidence work. Compress INFO in bounded blocks and use the verified published revision as the repeat-import cache for a completed managed VCF. For raw extraction from a prepared VCF the smaller native option below remains compelling.

### Where the bytes went

Logical bytes after registration in a fresh Genomi home, excluding the supplied source, its index and transient build space. The final column compares whole homes. Each AGI 11 home retained both a working database and its immutable revision. The two AGI 12 homes below each retained one revision. Small metadata lengths can vary by path.

| Public input | AGI 11 database | AGI 12 database | AGI 11 home | AGI 12 home after repeat | Saved |
|---|---:|---:|---:|---:|---:|
| [HG002](results/openpanel-giab.txt) GRCh38 | 2,071,265,280 | 1,047,166,976 | 4,142,691,805 | [1,047,295,987](results/storage-checked-giab.txt) | 74.72% |
| [HG00096](results/openpanel-kg.txt) chr22 GRCh37 | 18,317,312 | 12,156,928 | 36,795,873 | [12,285,943](results/storage-checked-kg.txt) | 66.61% |

[Page accounting](results/storage-layout.json) explains the **49.44% reduction per HG002 database**. Records occupied 1,733,836,800 bytes before and 605,585,408 bytes plus 189,317,120 in annotation blocks after. Restricting the record-kind index to non-variant rows cut it from 85,164,032 to 16,384 bytes. The new layout with two copies still occupied 2,094,495,269 bytes in the home. Releasing the completed working copy yielded the remaining savings.

An early 32 KiB design allowed 1,024 fields per block and kept the full kind index and both copies. It used [2,212,722,429 bytes](results/storage-first-giab.txt) and [26,801,921 bytes](results/storage-first-kg.txt). Scattered reads could inflate a large block for one field. We chose [16 KiB and 32 fields](research.md#compressing-annotations-while-retaining-evidence), with exceptions for individual long fields. Several things changed together, so the difference between those trials does not isolate block size.

These figures describe new imports. Historical revisions remain intact. A forced rebuild can increase disk use. Temporary space is still needed for canonicalization, worker shards, publication and verification. See the [upgrade boundary](README.md) before reparsing. Interrupted builds, busy files and deferred reference passes can retain a working copy. The cache policy only releases the matching new build after durable registration. Standalone and derived-source workflows keep their work files.

**Import space.** A separate HG002 trial sampled the isolated home and temporary directory together with GNU `du -sb` at roughly 100 ms intervals. The largest observed tree fell from [4,142,692,573 bytes](results/storage-peak-agi11.txt) to [2,094,486,528 bytes](results/storage-peak-agi12.txt), about twice the new retained footprint. These are lower bounds on the peak of visible logical file lengths. Sampling can miss brief allocations or open files already unlinked. Input files and pre-existing revisions were outside the sampled directory. Budget extra space for them and for larger or differently structured imports.

### Fidelity, verification and latency

The [storage replay](../../scripts/audit/storage.py) compared all ten tab-separated fields of each data line in row order against the single-sample BGZF input using the registered database and its INFO decoder. Both runs matched **4,102,517 of 4,102,517** rows. HG002 packed 4,022,526 of 4,048,342 annotations and kept the others as text. HG00096 packed all 54,175. This comparison excludes headers and line endings. This establishes storage fidelity on these inputs. The accuracy of the original calls is a separate question.

| Two independent builds per input | Register, s | Warm verification, ms | Same-source import, s | Peak parent RSS, KiB |
|---|---:|---:|---:|---:|
| HG002 [first](results/storage-exact-giab.txt) / [repeat trial](results/storage-checked-giab.txt) | 82.17 / 75.80 | 1,383 / 1,186 | 8.35 / 4.73 | 389,856 / 389,964 |
| HG00096 [first](results/storage-exact-kg.txt) / [repeat trial](results/storage-checked-kg.txt) | 2.21 / 2.77 | 15.09 / 15.40 | 0.125 / 0.121 | 115,880 / 115,720 |

Each repeat reconstructed the input and reused the same verified snapshot ID and path. Prefer a ready authorized reader for repeated analysis. Importing again still costs seconds on the larger file. Wall runs overlapped other work and exclude child RSS from the reported parent peak.

We timed warm process CPU separately on AGI 11 (`0b11612`) and the new layout (`b5cc216` for HG002). The HG002 run used the order A B B A A B on retained databases. The table reports the median of nine calls after one warm-up, then the median across three processes for each version. The chromosome 22 comparison uses one process per version. Each pair had identical SHA-256 values for the serialized results of all three operations.

| Ready reader, CPU ms | 256 scattered anchors | 16 grouped 101 bp windows | 256 site assessments |
|---|---:|---:|---:|
| [HG002 AGI 11](results/storage-cpu-baseline.txt) | 36.67 | 6.67 | 22.80 |
| [HG002 AGI 12](results/storage-cpu-current.txt) | 56.26 | 8.21 | 17.55 |
| [HG00096 AGI 11](results/storage-cpu11-kg.txt) | 27.92 | 5.70 | 10.78 |
| [HG00096 AGI 12](results/storage-cpu12-kg.txt) | 40.67 | 7.57 | 10.29 |

**Scattered full records cost 53% more CPU on HG002.** Site assessment avoids inflating annotations. The [HG002](results/storage-managed-giab.txt) and [HG00096](results/storage-managed-kg.txt) end-to-end checks retained all 213 panel terms on HG002 and 213 of 214 on HG00096 with the same overlap exclusion. The latter still reported 255 low-quality sites and one conflict. These results justify a storage tradeoff. They do not establish a general speedup.


### How much smaller could the raw store be?

The [native prototype](../../scripts/audit/indexed_vcf.py) copies a prepared sorted BGZF file, builds tabix and a SQLite mapping of individual identifiers to BGZF virtual offsets, then hashes all three files. The hashes stay in memory. The table reports wall times and logical file sizes. Setup includes copying, indexing and initial hashing. Warm lookups keep handles open.

| Input | Bytes | Setup, s | Verify, ms | 256 raw anchors, ms | 16 windows, ms | ID entries |
|---|---:|---:|---:|---:|---:|---:|
| [HG002](results/storage-native-giab.txt) | 157,910,559 | 13.47 | 148.44 | 40.65 | 2.34 | 0 |
| [HG00096](results/storage-native-kg.txt) | 3,032,755 | 0.49 | 3.14 | 78.79 | 3.87 | 54,636 |

All 256 sampled data lines per file appeared at the requested positions. Windows contained 21 and 27 events with matching positions, REF and ordered ALT against a second htslib access path. This is a consistency check using a shared implementation. The 256 identifier lookups on HG00096 included their expected lines and took 66.15 ms together. HG002 provides no identifier workload.

The new HG002 database is still **6.63 times** the size of those files. Raw extraction alone cannot justify the extra space. The prototype lacks the approved reader's session and revision handling, sample filters, reference readiness and call classification. It starts from an already suitable file. Test those additional costs and the same missing-evidence cases before considering a replacement. The raw wall times and reader CPU figures measure different work.

### Independent checks and reproduction

Separate detached checkouts exercised the following boundaries on synthetic inputs.

* Four combinations of immediate and deferred ingestion with one and three workers preserved all 1,537 input lines after removing the source and canonical copy. Replay covered 971 passing intervals, 140 anchors and 14 matches each through direct and identity-lifted ClinVar paths. A three-sample file exercised 1,536 rows, phasing, numeric and UTF-8 annotations, and fields around the 1 MiB limit. A separate run checked 10,011 fields across 313 blocks and rejected 21 malformed cases. See the [codec tests](../../tests/test_agi_info.py).
* Four simultaneous managed imports converged on one verified revision. A forced import made a different revision. Repeating a deferred gVCF kept its working database. Compressed input reassignment retained the pin, a conflicting assembly was rejected, and a damaged cache required explicit recovery. See the [publication tests](../../tests/test_agi_revision_storage.py).

Use the [public fixture preparation](#reproduction) above and an isolated, disk-backed `TMPDIR` and `SQLITE_TMPDIR`. Run from the repository root with the project Python environment. The scripts check the input digests before use and create fresh temporary homes. The earlier runtime can replay the CPU probes without importing the new codec. Repeat the two runtime invocations in alternating order for timing comparisons. Rebuilding each time also measures registration and can change cache warmth. For the separate peak-space run, point `HOME`, `TMPDIR` and `SQLITE_TMPDIR` at one fresh empty directory per invocation, redirect the log elsewhere and sample the directory while the `--costs-only` process runs.

```bash
python -m scripts.audit.storage "$public/hg002.vcf.gz" GRCh38
python -m scripts.audit.storage "$public/hg00096.vcf.gz" GRCh37
python -m scripts.audit.indexed_vcf "$public/hg002.vcf.gz" GRCh38
python -m scripts.audit.indexed_vcf "$public/hg00096.vcf.gz" GRCh37

old="$(mktemp -d)"
git archive 0b11612 src skills SKILL.md pyproject.toml | tar -x -C "$old"
PYTHONPATH="$old/src:$PWD" python -m scripts.audit.storage "$public/hg002.vcf.gz" GRCh38 --costs-only
PYTHONPATH="$old/src:$PWD" python -m scripts.audit.storage "$public/hg00096.vcf.gz" GRCh37 --costs-only
```

### Release checks

At `69b7f87`, pytest collected 1,773 tests in 168 modules. Four disjoint groups of 42 modules ran in separate homes with warnings treated as errors on Python 3.13.5. **1,773 tests and 3,819 subtests passed with no skips**, including actual Java PharmCAT execution, native sequencing tools, public liftover resources and loopback dashboard tests. The first full run caught a PharmCAT assertion that assumed parse output still named a separate working file. The revised test verifies the runner receives the same live published path and snapshot identity as the parse result and that the work file is absent. The locked dependency check, Ruff and generated skill parameters passed. Regenerating the LLM documents produced no changes. All profiling used public or synthetic fixtures and disk-backed scratch space.

## Compact reader trial

**Keep AGI 12 as the production reader.** The [second BGZF experiment](../../scripts/audit/packed_vcf.py) makes a smaller representation credible for single-sample, sorted BGZF inputs. It still needs a complete approved AGI for creation, has no durable registration of its own and supports a bounded selection of records. The application, public tool surface and installed storage format are unchanged.

### What fits on disk

Logical file lengths for one representation of each public fixture. The prototype includes its own BGZF copy and its entire SQLite directory of coordinates and identifiers. It uses the directory in place of tabix. All sizes exclude the supplied input, registry and temporary processing space.

| Input | AGI 12 database | Earlier raw prototype | Compact directory | BGZF plus directory | Reduction vs AGI 12 |
|---|---:|---:|---:|---:|---:|
| HG002 GRCh38 | 1,047,166,976 | 157,910,559 | 14,794,752 | 171,047,696 | 83.67% |
| HG00096 chr22 GRCh37 | 12,156,928 | 3,032,755 | 1,605,632 | 3,308,166 | 72.79% |

The sample-aware representation costs 8.32% more than the raw prototype on HG002. The difference will depend on the frequency of identifiers, record lengths and span distribution. HG002 has no ID entries. The smaller chromosome 22 fixture exercises that path. The percentages describe possible replacement savings. The audit kept AGI 12 available throughout, so adding the experiment to an installation would use additional space.

### Why file overlap alone failed

On a 17-line synthetic input, raw pysam tabix lookups and AGI 12 returned different anchor lists at 19 of 101 positions. Five differences followed a sample length of four at position 10, where the file's END was 18. Nine followed a reference genotype at a structural ALT spanning 30–39. Five reflected two anonymous blocks that AGI represented as one. Those last positions retained reference evidence under a different anchor. File overlap and personal evidence are different contracts. See the [design and specification](research.md#what-belongs-in-a-bgzf-directory).

The two scanning methods also exposed a difference **within AGI 12**. With an intervening variant, a delayed reference pass could merge two blocks that a single pass would keep separate. On a 6,000-row contiguous run, a one-worker build returned one record and a three-worker build split at 2,241 and 4,454. With a one-record limit, that changed complete coverage to an unknown total due to pagination. Both experimental scans rejected those mismatches and removed the incomplete copies. The third approach copies the registered grouping directly. That preserved all 4,723 stored records including offsets and line lengths across four synthetic inputs. At limits of one and two records, the split run still correctly withheld the total. At three it yielded 6,000 bases. The two public directories built by projection matched the corresponding scan hashes.

### Evidence and permission checks

* Independent synthetic replays exercised 17- and 4,702-line gVCFs with a deletion extending across multiple directory pages, duplicate identifiers, partial and phased genotypes, long UTF-8 annotations, sample filters and conflicting observations. After source removal, each scan mode matched 2,352 region groups, 624 anchor groups, 147 site states and 147 dosage results per input. An additional 6,756 results matched under repeated queries with changed thresholds, filters, order, operation and subset. A completed reference pass matched 6,001 site assessments and 12 windows.
* The independent review found that a panel opened before a batch could fail to bind its first read to that batch. Every read now binds the current batch, including a cache hit. Synthetic checks rejected cross-session reuse even after separate approval, revocation during computation, forced replacement, changed or missing components, a different revision in the same batch and reuse after close. Incomplete, capped and unsupported sample counts were refused.
* [Regression tests](../../tests/test_packed_vcf_audit.py) retain the important counterexamples. Comparisons share Genomi's query logic and test storage and selection parity. They cannot establish that the underlying scientific rules are correct or that the approach scales to genome-wide joins.

### How the comparison works

The [replay](../../scripts/audit/replay_packed.py) registers each approved public input in a fresh temporary home. It times a scan with deferred decoding, an optional fully decoded scan, and a direct projection of the registered layout. Creation includes the byte copy, approval, hashes and exhaustive location comparison. AGI registration is separate and precedes all three. A fresh compact open verifies its two files against an in-process pin. It checks the active registry and approval without rehashing the old AGI. This models a replacement read inside the lifetime of that pin. The in-memory pin does not survive a restart.

The query timings use one verified session, alternated order and seven measured iterations after a warm-up. The AGI arm calls `open_agi` inside a scoped batch. The compact arm checks scope and file identity on each operation. The first compact measurement gathers a fresh selection. The second reuses its in-memory rows with the same reader, rerunning the evidence logic. Neither timing includes the independent open. A three-operation workflow asks for passing anchors, site calls at minimum depth 20 and additive dosage. The first run pays for the gather once, then uses the staged rows for two different operations. The second repeats that whole workflow. An agent could cache unchanged final answers for identical work.

For each operation the harness checks full outputs against AGI 12, including missing results, and records a digest. The 256 evenly spaced positions, 16 grouped 101-base windows, 256 additional positions shifted by 17 bases and four wider windows exercise several access patterns. Only the chromosome 22 fixture supplies 256 identifier probes. Dosage covers 213 and 214 terms respectively. Time spent hashing JSON for comparison is outside the measurements.

Use the [public fixture preparation](#reproduction) and disk-backed scratch settings. The input allowlist applies before registration. The command below runs all three methods. Omit `--eager` to skip the slowest cross-check.

```bash
python -m scripts.audit.replay_packed "$public/hg002.vcf.gz" GRCh38 --eager
python -m scripts.audit.replay_packed "$public/hg00096.vcf.gz" GRCh37 --eager
python -m pytest -q -W error tests/test_packed_vcf_audit.py
```

### Measured costs

All three construction methods produced identical file digests per input. The main [HG002](results/compact-giab.txt) and [HG00096](results/compact-kg.txt) replays compared the two source scans. The [HG002 projection](results/compact-projected-giab.txt) used a separately registered copy and the [HG00096 projection trial](results/compact-projected-kg.txt) ran all three methods together. Directory hashes and result hashes matched across the runs. The initial replay preceded the nested-batch fix. The subsequent projection trials used the corrected binding.

| Input | AGI registration | Scan and validate | Eager and validate | Project and validate | AGI open | Compact open |
|---|---:|---:|---:|---:|---:|---:|
| HG002 | 100.58 s | 73.57 s | 220.45 s | 51.69 s | 960 ms | 177 ms |
| HG00096 | 2.81 s | 0.96 s | 2.58 s | 1.32 s | 14.3 ms | 7.8 ms |

The first three costs and the warm median opens use the main replays. Projection times come from the separate trials. The numbers are wall times on a shared host. The alternate HG002 run measured 2,612 ms and 494 ms for the two opens while other jobs were running. Treat small differences cautiously. Projection and both scans are **additional** work in the experiment. The original database is required for every build.

| Measurement, ms | AGI 12 | Compact fresh selection | Compact reused selection |
|---|---:|---:|---:|
| HG002, 256 anchors | 63.55 | 103.88 | 23.11 |
| HG002, 16 windows | 8.33 | 12.07 | 4.72 |
| HG002, site assessment | 20.30 | 71.03 | 7.38 |
| HG002, dosage | 22.14 | 72.94 | 12.50 |
| HG002, three operations | 101.66 | 121.43 | 52.46 |
| HG00096, 256 anchors | 50.77 | 116.32 | 24.32 |
| HG00096, 16 windows | 8.73 | 14.89 | 5.55 |
| HG00096, site assessment | 11.65 | 89.69 | 8.66 |
| HG00096, dosage | 14.61 | 84.35 | 12.67 |
| HG00096, 256 identifiers | 48.36 | 108.37 | 20.04 |
| HG00096, three operations | 70.26 | 125.70 | 44.67 |

**The size advantage is clear. The speed advantage depends on reuse.** Adding measured medians for one HG002 open and a fresh three-operation panel gives about 1.06 s for AGI 12 and 0.30 s for compact. At the measured difference per fresh panel, roughly 40 disjoint panels erase that opening advantage. HG00096 already favors AGI 12 on the first such panel. This is an estimate after both representations exist. Actual multi-panel sessions, an equally cached AGI 12 and unrelated workloads may change the crossover. Reusing the same small SQL subset is a separate optimization that could benefit either storage layout.

The audit-only change left installed readers unchanged. The suite passed 1,777 tests and 3,819 subtests. After adding registered projection, all five prototype tests including the new worker-boundary test passed again. A collection diff confirmed that this was the only additional case. The subsequent source-format audit below ran the combined suite.

## Fidelity across supported inputs

**No compression-induced mismatch appeared in these tests.** The checks distinguish preserving a VCF line, reproducing the records an importer derives and reproducing an entire input file. AGI 12 stores observations. Keep the original files for raw reads, alignment details, bundle columns outside the intake contract, archive structure and exact newline conventions. The compact experiment retains a byte-identical BGZF copy and targets complete, sorted single-sample callsets. The remaining formats exercise the production AGI 12 path.

### More public VCFs

The [replay](../../scripts/audit/lossless_vcf.py) verifies source SHA-256 digests before ingestion. For each single-sample file it checked the header in order and rebuilt every data line from the registered database with the production INFO decoder. All ten fields matched the input bytes, excluding line terminators. The comparison for subsets starts at the prepared bcftools output. Sample selection can change allele counts and other fields.

| Additional GRCh37 input | Selections | Data rows matched | INFO values packed | Header lines matched |
|---|---:|---:|---:|---:|
| [HG001 autosomes](results/fidelity-hg001.jsonl) | 1 | 3,891,440 | 3,865,338 | 121 |
| [Chromosome 22](results/fidelity-chr22.jsonl) | 4 | 236,268 | 236,268 | 1,012 |
| [Chromosome Y](results/fidelity-y.jsonl) | 3 | 186,126 | 186,126 | 375 |
| **Additional total** | **8** | **4,313,834** | **4,287,732** | **1,508** |

Together with the [two previous comparisons](#agi-12-storage-and-reuse), that gives **8,416,351 matching single-sample data rows**. These are repeated tests of different representations and subsets. HG001 and NA12878 refer to the same individual. The counts measure records tested, with no inference about the accuracy or diversity of the underlying calls.

For the eight additional files we verified the hash of each compact copy and decoded every directory entry against its registered chromosome, position, end and virtual offset. We compared full results for 256 coordinate and 256 identifier probes, 256 site classifications, 256 dosage requests and 256 windows per file. The probes include unresolved results. These are sampled query checks.

We also [read every projected record](results/fidelity-projected.jsonl) in the two original public files through the compact reader, page by page. All 23 logical columns matched the decoded AGI 12 row for each of 4,048,342 HG002 and 54,175 HG00096 records, including sample, genotype, depth, quality, record kind, alleles, annotation text and offsets. Both directory hashes matched the timing trials. HG002 reused a previously registered public revision. The reproduction command below creates a fresh one. The two readers share parsing code, so independent comparison with the VCF fields remains important.

A separate three-worker build kept all three Y samples together. It reconstructed all 62,042 lines with the sample labels, indexes and column order intact, including the 186,126 individual observations already counted above. Calling the personal evidence reader on the cohort raised `MultipleSamples` as required.

### Where input handling matters

The cross-format checks used synthetic fixtures with known expectations and repeated the imports with packing disabled. Counts include rewrapped data. The 61 cases span ten source types.

* [VCF and gVCF](../../tests/test_agi_lossless_intake.py) covered 12 cases and 1,614 data rows across plain files, gzip, bzip2, xz, ZIP and tar.gz. After removing each source, both snapshots were read back. Headers, ten source fields, all decoded record columns and selected queries matched. The fixtures exercise CRLF, phased multiple alternatives, sample filters, aliases, numeric spelling, Unicode and a field over 80 KB.
* [Five consumer array formats](results/fidelity-arrays.jsonl) covered 35 cases across 23andMe, AncestryDNA, Living DNA, FamilyTreeDNA and MyHeritage. All 50,333 observations, including 17,714 no-calls, matched the expected 23 columns after normalization. Header, statistics, stable metadata, anchors, call states and dosages also passed. One input crossed the 50,000-row write boundary. The INFO value is a literal dot on arrays, so the writer packed zero fields.
* [BAM, paired FASTQ and .genome bundles](results/fidelity-sequencing.jsonl) covered 14 cases. Three alignment and five paired-read cases used synthetic reads with native tools. All 72 derived VCF lines and 232 header lines matched. Each control used the same caller output to avoid differences in timestamps. Six bundle cases supplied 24 records including long identifiers. Across all 96 records, 76 INFO values were packed and 20 remained plain. Decoded records, statistics, coverage, callability, locus support, ranking and dosage matched the controls.

The [array probes before the fix](results/fidelity-array-before.jsonl) show why a control that shares a parser can miss data loss. Four observations vanished, six received calls and two were correctly unresolved. Both storage paths agreed on the same errors. The [corrected intake](../../src/genomi/active_genome_index/source_intake/arrays.py) preserves trailing tab fields, keeps the missing allele's place in a pair and limits consumer calls to one or two supported bases. [All 12 probes](results/fidelity-array-after.jsonl) now return no-call with no dosage. This rule is specific to these array importers.

Direct reads of old synthetic snapshots still gave the old answers. A normal `genomi.parse_source` of each approved original file produced a new revision with corrected rows for all five providers. The next identical parse reused it. [Array row version 2](../../src/genomi/active_genome_index/source_intake/agi_store.py) invalidates the old array work file on reimport. No private data or installed indexes were touched.

### Reproduce the fidelity checks

Use the [disk-backed setup and chromosome 22 source](#reproduction). Also save [NIST GIAB HG001 v4.2.1 GRCh37](https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/giab/release/NA12878_HG001/NISTv4.2.1/GRCh37/HG001_GRCh37_1_22_v4.2.1_benchmark.vcf.gz) as `hg001.vcf.gz` and [1000 Genomes Phase 3 GRCh37 chromosome Y](https://1000genomes.s3.amazonaws.com/release/20130502/ALL.chrY.phase3_integrated_v1b.20130502.genotypes.vcf.gz) as `y.vcf.gz` in the same public directory. The replay selects NA12878, NA18525, HG02057 and HG02568 on chromosome 22 and keeps records with at least one non-reference allele per selected individual. On Y it selects HG00101, HG01879 and NA18507 and retains all rows. The sequencing runs used samtools and bcftools 1.21, bgzip and minimap2 2.27-r1193.

```bash
for case in hg001 chr22 y hg00096 hg002; do
  python -m scripts.audit.lossless_vcf "$public" "$case"
done
python -m scripts.audit.lossless_arrays --probe
python -m scripts.audit.lossless_arrays
python -m scripts.audit.lossless_sequencing
python -m pytest -q -W error tests/test_agi_lossless_intake.py tests/test_packed_vcf_audit.py
```

At `adf941d`, all 1,795 tests and 3,819 subtests passed in four disjoint groups on Python 3.13.5 with warnings treated as errors and no skips. The subsequent cohort and full-field replay additions run separately from pytest.
