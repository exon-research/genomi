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

**Break-even.** Let B be Genomi build time less tabix build time, V one verification, P the faster comparable ordinary query and R the ready reader. For a single scoped computation the optimistic crossover is ceil((B + V)/(P − R)). When verification recurs every request, use ceil(B/(P − R − V)). A nonpositive denominator means no crossover under those assumptions.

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
