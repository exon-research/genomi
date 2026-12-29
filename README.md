<p align="center">
  <img src="assets/genomi-logo.png" alt="Genomi logo" width="160">
  <br>
  <strong>Your DNA, your discovery.</strong>
  <br>
  <a href="https://www.genomiagent.com/">Website</a>
  ·
  <a href="INSTALL_FOR_AGENTS.md">Install guide</a>
  ·
  <a href="docs/sources-and-libraries.md">Sources &amp; manual setup</a>
  ·
  <a href="README.zh-CN.md">简体中文</a>
</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white&labelColor=111827"></a>
  <a href="https://github.com/exon-research/genomi/releases/tag/v0.1.0"><img alt="Version" src="https://img.shields.io/badge/version-0.1.0-2563EB?style=flat-square&labelColor=111827"></a>
  <a href="https://modelcontextprotocol.io/"><img alt="MCP" src="https://img.shields.io/badge/MCP-agent--native-7C3AED?style=flat-square&labelColor=111827"></a>
  <a href="SKILL.md"><img alt="Skill" src="https://img.shields.io/badge/skill-agent--ready-0E7490?style=flat-square&labelColor=111827"></a>
  <a href="#privacy-and-evidence"><img alt="Local-first" src="https://img.shields.io/badge/privacy-local--first-15803D?style=flat-square&labelColor=111827"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-Apache--2.0-64748B?style=flat-square&labelColor=111827"></a>
</p>

# Genomi

**The next breakthrough in biology could change what we know about your DNA. The next breakthrough in AI could change what you're able to discover about it. Genomi gives you a way to benefit from both.**

**Genomi** is an open-source **agent harness for personal genomics**. It gives your AI agent—Codex, Claude Code, Gemini CLI, OpenCode, OpenClaw, Hermes, or any MCP host—a searchable local index of your DNA, offline scientific evidence, versioned model predictions, and a research memory that grows with you.

Ask a question today. Revisit it when a new study or model comes out. Bring your investigation to a better model next year.

*Your DNA stays the same. What you can discover keeps growing. As science advances, so can you.*

[Watch the demo](#demo) · [Get started](#get-started) · [AlphaGenome predictions](#which-discoveries-matter-to-you) · [Try a public genome](#no-dna-file-yet-try-a-public-one)

---

## Demo

<p align="center">
  <a href="https://youtu.be/8CkoDNlyvZ0">
    <img src="https://img.youtube.com/vi/8CkoDNlyvZ0/maxresdefault.jpg" alt="Genomi launch video" width="640">
  </a>
</p>

- [Parse your raw DNA file into a local searchable index](https://youtu.be/mJUw6Lf8zEk)
- [Keep your raw DNA file on your own host](https://youtu.be/Paj2ixdeZGk)
- [Know when to say "No" and "I don't know"](https://youtu.be/-yXZhFDiYP0)
- [Re-evaluate as new research arrives](https://youtu.be/ih_7elp2H2w)

---

## Why an Agent Harness?

Frontier and persistent-reasoning agents excel at synthesis, hypothesis testing, and multi-hour research. Genomi supplies the deterministic foundation underneath them:

| Capability | What Genomi handles in code |
| --- | --- |
| **Hard privacy & integrity boundary** | Immutable SHA-256-verified snapshots, per-session approval gates, and strictly offline whole-genome matching. |
| **Deterministic personal genome kernel (AGI)** | Exact callability, reference blocks, multiallelic splitting, `FILTER` + `FORMAT/FT`, and retained read evidence on every query. |
| **Structured scientific evidence** | Observations, computational predictions, clinical assertions, and agent memory stay cleanly separated with explicit model dependencies. |
| **Longitudinal continuity** | Versioned personal predictions, release-over-release diffs (`evidence_updates`), append-only Journal, and encrypted `.agi.age` transfers across devices and future models. |

> **Local-first. Agent-native. Evidence-grounded.**
> You sequenced your DNA once. Every better model and every new study should keep making it more useful.

---

## Get Started

| On your computer | On your Muse |
| --- | --- |
| Works with Claude Code, Codex, OpenCode, Gemini CLI, Cursor, and MCP hosts | Chat with Meta's personal AI agent directly from your phone |
| Builds the Active Genome Index locally on your machine | Runs on your private Muse cloud VM |
| Best for large WGS/FASTQ imports and bulk offline matching | Continue existing investigations anywhere |
| Paste one install instruction to your agent | Ask Muse to install from `poppy.json` |

**On your computer** — paste this to your agent:

```text
Install and configure Genomi by following the instructions here:
https://raw.githubusercontent.com/exon-research/genomi/master/INSTALL_FOR_AGENTS.md
```

**On Muse** — ask Muse to install Genomi from `https://www.genomiagent.com/.well-known/poppy.json` ([Muse setup](INSTALL_FOR_AGENTS.md#muse-setup) · [Tailscale migration](docs/muse.md#automatic-migration-over-tailscale)).

> **Start on your computer. Continue on your phone.**
> Transfer your genome index (`.agi.age`), research journal (`.journal.age`), and personal predictions & finding snapshots (`.evidence.age`) between devices with end-to-end `age` encryption.

Need manual setup, CLI flags, or MCP JSON snippets? See [Sources & manual setup](docs/sources-and-libraries.md#manual-installation--mcp-configuration). For URL-based ingestion, see [`llms.txt`](llms.txt) and [`llms-full.txt`](llms-full.txt).

---

## Which Discoveries Matter to You?

**AlphaGenome Atlas** predicts the molecular impact of ~9 billion possible single-letter DNA changes across the human genome. Genomi matches those predictions locally against the DNA *you* actually carry.

1. **Install the optional GRCh38 AVI library** with `genomi install --alphagenome-avi-source official` (88.5 GB) or choose the [indexed third-party VCF](docs/sources-and-libraries.md) with `--alphagenome-avi-source huggingface` (75.8 GB). Routine updates exclude AVI.
2. **Match your genome offline** (`variant.match_effect_predictions`) with multi-core 50 Mb Tabix sharding and per-chromosome resume checkpoints.
3. **Choose whether to keep the shared download.** By default it remains available for other genomes. Ask Genomi to free the space after a verified whole-genome match. Personal predictions stay available offline.
4. **Filter personal predictions using local evidence** (`variant.query_effect_predictions`): combine AVI PHRED/raw scores with sequencing quality, GENCODE coding/UTR/intronic overlap, ENCODE cCRE regulatory elements, gnomAD v4.1 gene constraint (LOEUF/pLI), local ClinVar matches, and local population frequencies.
5. **Connected everywhere**: matched predictions surface directly in `variant.resolve`, `variant.gather_allele_context`, `active_genome_index.summarize`, `rare_variants.triage_candidates`, and `evidence_updates`.

> Ask your agent:
> - *Which of my confidently called variants have the strongest predicted regulatory impact (`AVI PHRED >= 20`) inside constrained genes or ENCODE enhancers, and no ClinVar record yet?*
> - *What changed in my high-impact predictions after updating to the latest AlphaGenome AVI release?*

Supports GRCh38 nuclear SNVs from precomputed AlphaGenome AVI scores, keeping composite-model dependencies (AlphaMissense and gnomAD v4.1 frequency labels) explicit alongside every prediction.

---

## What Is the Active Genome Index?

The **Active Genome Index (AGI)** turns one or more DNA files for a person into a single compact, searchable local database—so your agent queries exact genotypes, coverage, and retained reads without reopening massive raw files. *(In one five-file WGS example, **51.20 GB** indexed down to **8.32 GB**.)*

```text
Small variants (VCF/gVCF) ─┐
Copy number changes (CNV) ─┤
Structural variants (SV)  ─┼──▶ Active Genome Index (AGI)
FASTQ · Read 1            ─┤            compact local DB
FASTQ · Read 2            ─┘               │
                                           ├── Ask site, gene & callability questions
                                           ├── Match ClinVar & AlphaGenome AVI offline
                                           ├── Track release changes over time
                                           └── Migrate encrypted across devices
```

- **Import once.** Combine VCF, gVCF, CNV, SV, BAM/CRAM, or paired FASTQ files for one individual with automatic sample-consistency checks.
- **Unplug the drive.** Default `compact` mode retains genotypes, reference blocks, [targeted read evidence](docs/targeted-read-review.md) (such as CFTR TG/poly-T and secondary-finding reads), and [genome-wide base counts](docs/agi-storage.md#genome-wide-observations) at a fraction of the raw footprint. Choose `complete` mode to archive byte-exact originals as well.
- **Know reference from unmeasured.** High-quality gVCF reference blocks support reference calls; absent sites in variant-only VCFs stay explicitly unresolved.
- **Native format support:** 23andMe, AncestryDNA, MyHeritage, FamilyTreeDNA, Living DNA, `genome.computer` (`.genome/1.0`), Nebula Genomics, Dante Labs, and Sequencing.com.

### No DNA file yet? Try a public one

Grab a real public deliverable (consumer array, VCF, gVCF, BAM, or paired FASTQ) from the [Personal Genome Project — Harvard Medical School](https://my.pgp-hms.org/public_genetic_data) and point Genomi at it. Public-only genetics questions work without a genome file.

---

## Same DNA. One Year Later.

Science advances while your DNA stays constant. Comparing ClinVar `2025-12-08` against `2026-12-08` across four public NIST Genome in a Bottle GRCh38 callsets in the [public VCF benchmark](evals/public_vcf/README.md#measured-results):

| Public genome | Reclassified interpretations |
| --- | ---: |
| HG001 (GRCh38) | 8 |
| HG002 (GRCh38) | 11 |
| HG003 (GRCh38) | 9 |
| HG004 (GRCh38) | 7 |
| **Total** | **35** *(+ 2 newly matched, 5 no longer matched)* |

> **35 interpretations changed. The DNA didn't.**

With `evidence_updates.record_finding_snapshot` and `evidence_updates.compare_finding_snapshot`, you can track release-over-release updates across **both ClinVar and AlphaGenome AVI**—separating classification or score shifts, newly covered variants, calibration drift, and live sequencing call support.

---

## Your Next AI Can Pick Up Where You Left Off

In July, you investigate a family trait or a set of unexplained variants. Six months later, there are new papers, updated ClinVar and AlphaGenome releases, and a stronger AI model. Open a new chat and ask:

> **“What's changed since we last checked?”**

- **An append-only Journal per genome.** Stored beside the genome and deleted with it. A saved observation can cite the call that produced it. The Journal flags changes to the genome revision, corrections to cited notes, and changes in tracked ClinVar records returned by `variant.resolve`. It also flags decisions that depend on those notes. See [what the Journal checks](skills/journal/SKILL.md#checking-saved-clinvar-evidence).
- **Built for long-running research.** Heavy matching reports live per-chromosome progress via `genomi.check_background_job`, and [research parameters](docs/research-parameters.md) tune thresholds per call without touching the AGI.
- **Portable across devices and models.** Export encrypted `.agi.age` + `.journal.age` + `.evidence.age` bundles and pick up immediately on another computer or Muse.

---

## What Can You Ask?

Use `/genomi` in Claude Code or `$genomi` in Codex. Start simple:

> `/genomi` What does my DNA say about Alzheimer's risk?
>
> `/genomi` Am I a fast or slow metabolizer?
>
> `/genomi` Am I lactose intolerant? Is alcohol bad for me specifically?

Hand it something bigger:

> `/genomi` I'm about to start an SSRI. Walk me through my CYP2D6 and CYP2C19 status, what the major guideline sources say about dosing, and what's preliminary vs actionable.
>
> `/genomi` Run a pharmacogenomic review across every medication I take. Lead with guideline-backed dose adjustments, flag lower-evidence signals second, and say what's outside scope.
>
> `/genomi` Build a rare-disease workup for my HPO terms. Keep ClinVar assertions, gene constraint, local AVI predictions, and missing coverage separate.

Go open-ended, or come back months later:

> `/genomi` Find my highest-impact unclassified SNVs (`AVI PHRED >= 20`) overlapping ENCODE regulatory elements near loss-of-function-intolerant genes (`LOEUF <= 0.35`), inspect PubMed and functional screens, and log open questions to my Journal.
>
> `/genomi` Pick up my cataract investigation where we left off—and check what changed in ClinVar and AlphaGenome AVI since our last baseline.

---

## Why We Built This

A single human genome is overwhelming: ~3 billion base pairs, 20,000+ genes, millions of variants per person. Labs spend careers on one gene. Static PDF reports flatten thousands of variants into a single line. No clinician holds all of it in their head.

We built Genomi for our own health and our families' health—a private workspace where an AI agent shows its work, keeps observations separate from predictions and clinical assertions, and builds a record that stays useful as both AI and biology move forward.

---

## Performance

**3.67× faster imports · 16.45× faster regional queries · 24.17× faster repeated gene lookups**

<details>
<summary>Full timing comparison</summary>

| Operation | Before | After | Speedup |
| --- | ---: | ---: | ---: |
| Index construction | 295.64 s | 80.65 s | **3.67×** |
| Single-variant lookup | 3.834 s | 0.876 s | **4.38×** |
| Index summary | 5.892 s | 1.274 s | **4.62×** |
| ClinVar candidate generation | 176.94 s | 19.96 s | **8.87×** |
| First gene lookup | 29.30 s | 3.242 s | **9.04×** |
| Eight queries | 127.84 s | 9.952 s | **12.85×** |
| 100 regional queries | 2.844 s | 0.173 s | **16.45×** |
| Repeated gene lookup | 22.93 s | 0.949 s | **24.17×** |

</details>

See also the reproducible benchmarks in [public VCF evaluations](evals/public_vcf/README.md) and [architecture measurements](docs/architecture-audit/measurements.md).

---

## Privacy and Evidence

Genomi separates four layers so every answer shows its work:

1. **Personal observations** — genotypes, zygosity, depth, GQ, site `FILTER` & sample `FORMAT/FT`, read panels, and callability.
2. **Computational predictions** — AlphaGenome AVI, AlphaMissense, LOFTEE, and gnomAD gene constraint, with explicit scope and dependency metadata.
3. **Public & clinical evidence** — ClinVar assertions, population frequencies, GWAS, HPO, GenCC, PGx guidelines, pathways, ENCODE cCREs, and PubMed/ClinicalTrials/openFDA records.
4. **Agent memory** — append-only Journal entries, hypotheses, and open questions.

**Privacy by construction:**
- Raw genome files stay on the host running Genomi (your machine, or your private Muse cloud VM).
- Reading an existing AGI or its journal requires explicit approval per chat.
- Whole-genome matching (`clinvar.match_variants`, `variant.match_effect_predictions`, `variant.query_effect_predictions`) runs 100% offline.
- Live public adapters query explicit public targets (rsIDs, genes, drugs, or conditions).

---

## Compatible Hosts & Build With Genomi

| Host family | Connection |
| --- | --- |
| Claude Code | MCP server + Genomi skills |
| Codex CLI | MCP server + Genomi skill |
| OpenCode, OpenClaw, Hermes | MCP server + host skill where supported |
| Cursor, Gemini CLI, Cline, Goose, Roo Code, Windsurf, Claude Desktop | MCP server (`genomi serve` over stdio) |

- **Library catalog, AlphaGenome AVI setup, manual MCP config & shared ClinVar storage:** [`docs/sources-and-libraries.md`](docs/sources-and-libraries.md)
- [Compare VCFs and BEDs or read multi-sample genotype matrices in Python](docs/python.md) with `genomi.Callsets` and `genomi.GenotypePanel`.
- **Local Python composition (`genomi.tables.GenomeTables`, `genomi.analysis.analyze`) & architecture audit:** [`docs/architecture-audit/README.md`](docs/architecture-audit/README.md)
- **Evaluations:** [personal research](evals/personal_research.md) · [release comparisons](evals/longitudinal_research.md) · [public VCF benchmark](evals/public_vcf/README.md) · [score audit](evals/score_sensitivity.md) · [tooling](evals/tooling.md)

---

## Status

> [!WARNING]
> **Experimental. Research and informational use only.**
> Genomi is not a diagnostic device and does not replace qualified clinical review for diagnosis or treatment.

## License

Released under the [Apache License 2.0](LICENSE).

## Citation

If you use Genomi in research, publications, reports, benchmarks, demos, or derived tools, please cite [CITATION.cff](CITATION.cff):

```bibtex
@software{genomi2026,
  title = {Genomi: A Local Genomics Harness for AI Agents},
  author = {Zeng, Mingde and Zhou, Hongjian and Liu, Fenglin and Wu, Jinge},
  year = {2026},
  url = {https://www.genomiagent.com/},
  version = {0.1.0}
}
```

## Contributing & Acknowledgements

Issues and pull requests are welcome—include the genome source format, operation name, and structured error envelope when reporting bugs.

Genomi builds on the [Personal Genome Project — Harvard Medical School](https://my.pgp-hms.org/public_genetic_data) public genetic data catalog for validating native multi-provider support, and thanks [GBrain](https://github.com/garrytan/gbrain) for inspiration around source-grounded, memory-aware agent systems.
