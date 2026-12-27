---
name: genomi
description: Use this skill for genetics, genome source, variant, gene, phenotype, disease, screen, pharmacogenomics, and Genomi install/setup maintenance questions.
---

# Genomi

## Local Python

Use authorized files only. Try `import genomi` and `help(genomi.Callsets)`.

- `VariantWindows(path).fetch(contig, start, stop)` reuses nearby reads.
  It returns pysam records and uses zero-based, half-open intervals.
- `Callsets.base_calls` joins indexed VCF/gVCF and BED for pandas.
  Pass `reference=fasta.fetch` for reference blocks. `join_sites` keeps full records.
- `GenotypePanel.batches` streams NumPy genotypes. `GenotypePanel.decode`
  accepts filtered pysam records from VCF or BCF. `batch.alleles()` gives
  REF or ALT text per GT slot. `phase_blocks` links
  copies. `align` joins samples and ALTs with `allele_field` for depths.
  `arrays` shares matrices.
- `project_haplotypes` projects diploid calls onto reference text.
- `GenomeTables` reads an approved genome. `query_matches` selects ClinVar
  INFO and `match_calls` adds FORMAT. Pass the host call function to share
  its session. Local readers do not select a genome or inherit MCP access.

## Call tools

Discover focused tools with `genomi.list_resources`.

- `{"tools":{"match":"overlap"}}` matches all terms in tool metadata,
  inputs, sources and output IDs. Try `BAM` or `CPIC`. Check
  `matching_word_forms` for fallback matches. Refine broad searches.
  `{"tools":{"match":"python"}}` lists `python_matches` for local Python
  only, separate from `operation_matches`.
- `{"tools":{"operation":"ancestry.check_sample_overlap"}}` returns the full
  definition and skill. Read before dispatch.
- `{"tools":{"operations":["ancestry.check_sample_overlap","ancestry.project_pca"]}}`
  takes 2–8 distinct names in order and returns each skill once.
- `{"tools":{}}` lists capabilities. Select one with `{"tools":{"capability":"ancestry"}}`
  for all definitions and guidance. MCP `tools/list` also supports exact selectors.

Use `genomi.invoke` for focused calls, e.g.
`{"tool":"health_markers.review_genome","params":{}}` on an approved index.
Inspect `dependencyContract`, defaults and the skill's **Params** line.
Use only arguments grounded in the request, context, results or explicit
approval. Omit unknown options and session values supplied by context.
For searches with `semantic_context`, preserve the wording in `raw_query`.
Check term hits and misses. Expansions and entities are search hints.

## Start with the right context

- Public questions need public evidence only. Send only selected public
  targets to external services. Keep genomes, observations and notes local.
- For personal questions, a genome, user or previous run, call
  `genomi.describe_context`. Check user, approval, readiness and
  `active_response_profile.guidance`. Recheck after changes. Use one approved
  genome per answer. Profile and default selections supply metadata only.
- A path supplied in this chat authorizes that file this session. For MCP, reuse its
  approved complete Active Genome Index or call `genomi.parse_source` with
  the path and any stated build. A request about "my genome" permits a
  context check. Get explicit current-session approval to search imports
  or read a previous index. Record it with `active_genome_index.approve_access`.
- On an approved index, `active_genome_index.query_records` returns overlapping
  VCF or gVCF records for a list of regions, with optional BED coverage.
  Use `active_genome_index.join_sites` to export observations beside each row
  of a local sites-only VCF or TSV, including unfiltered calls and allele links.
  For evidence about an exact allele use `active_genome_index.classify_genotype_support`.
  For retained or archived reads see `active_genome_index.inspect_reads`.
- For open DNA questions read `skills/genomic-inquiry/SKILL.md`. For broad
  personal review see `skills/health-markers/SKILL.md` for curated markers
  and ClinVar.

## Optional compact evidence

Add `"view":"compact"` to `genomi.invoke` or `genomi.check_background_job`.
Completed jobs may encode repeated records as `{"columns":[...],"rows":[[...]]}`.
Pair rows with ordered columns. Inline results retain their shape.
Follow `check` for pending work. For original records replay
`full_trace.operation` with `full_trace.params` in the same approved
session and read `operation_result`. Changed data, access or expired jobs
can prevent replay.

## Continue from evidence

Read `defaults_applied`, `evidence_envelope`, sources and warnings.
Keep snapshot IDs, evidence links, limitations and pending jobs for follow-up.
Journal material findings or multi-tool investigations. Cite original records.

- `in_progress` — poll `genomi.check_background_job` with the job ID
  until `operation_result` or failure.
- `requires_library_install` or `ask_user` — explain the blocked scope,
  relay the question and use the supplied command only after approval.
- `source_unavailable` — try independent sources or report the gap.
  For other failures, fix the cause before retrying. Report unresolved gaps.

## Genome intake and setup

For migration to or from Muse, read `docs/muse.md` and the Active Genome
Index skill. Explain that automatic migration uses Tailscale. Check setup
before transfer, offer to install missing software, and open sign-in with
consent. After verification ask whether to keep or remove Tailscale.
For a manual encrypted handoff, start with `active_genome_index.prepare_transfer`
on the receiving computer.

Parse completely. Verify assumed builds before coordinate claims.
`variants_ready` permits variant queries. With `reference_pending`, follow
`next_actions` before claiming absence or callability. For formats,
selection and recovery see `skills/active-genome-index/SKILL.md`.

See `INSTALL_FOR_AGENTS.md` for setup. Check `genomi.check_libraries`.
Installation and updates default to all libraries. Narrow downloads to
approved IDs. Restart the host if the server is missing.

## Continuing an investigation

Use `journal.append_entry` with `scope` `genome` for self-reports and
lasting findings. After renewed approval use `journal.summarize` with
matching `target` or `tags`. The host plans and delegates. Each subagent
uses its own `created_by`. A `summary` lists `cited_entry_ids`.

## Default Tools

### Genomi context and users

- `genomi.check_background_job`
- `genomi.check_libraries`
- `genomi.describe_context`
- `genomi.install`
- `genomi.invoke`
- `genomi.list_resources`
- `genomi.search_indexes`
- `genomi.set_response_profile`

### Active Genome Index

- `genomi.parse_source`

### Public research

- `research.build_target_packet`
- `research.fetch_source_records`
- `research.inspect_publications`
- `research.list_sources`
- `research.query`
- `research.record`
- `research.search`

### Journal

- `journal.append_entry`
- `journal.export_memory`
- `journal.search_entries`
- `journal.summarize`

## Answering

Lead with the answer. Name material datasets inline. Separate observations,
associations and predictions. Weigh alternatives using source quality,
coverage, agreement and uncertainty. Preserve source-specific priors.
Limit empty results to the scope checked. Cite numbers. Explain cost
tradeoffs when material. Adapt depth to the profile while keeping clinical
advice informational and recommending clinical confirmation for decisions.
