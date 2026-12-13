---
name: genomi
description: Use this skill for genetics, genome source, variant, gene, phenotype, disease, screen, pharmacogenomics, and Genomi install/setup maintenance questions.
---

# Genomi

Genomi supplies local genome observations and public genetics evidence through MCP.
Use the user's question to choose the smallest useful investigation. Live state
comes from tool results.

## Start with the right context

- Public genetics needs only public evidence. Send external services selected
  public targets only. Keep genome files, observations and private notes local.
- For a personal question, a supplied genome, a selected user or a previous run,
  call `genomi.describe_context`. Inspect the active user, genome, approval,
  readiness and `active_response_profile.guidance`. Recheck when the selection,
  approval or snapshot changes. Keep one approved genome per personal answer.
- A file path supplied in this conversation authorizes that source for this
  session. Reuse its complete, approved Active Genome Index or call
  `genomi.parse_source` with the supplied path and any stated `genome_build`.
  Omit unknown optional inputs.
  Without a path, a request about "my genome" allows a context check. Get
  explicit approval in this chat before searching imported genomes or reading
  an existing index. Record it with `active_genome_index.approve_access`.
  Profile and default selection supply metadata only. Ask for missing inputs.
- For natural-language DNA questions start with `skills/genomic-inquiry/SKILL.md`.
  For a broad personal review load `skills/health-markers/SKILL.md` and call
  `health_markers.review_genome` on the approved index. It covers curated
  markers and ClinVar in one pass. Use focused tools for narrower questions.

## Call tools

Call default tools directly via MCP. Load `skills/genomilab/SKILL.md` before
GenomiLab work. For focused tools, read the matching skill and use its
**Params** line. Omit `session` parameters when approved context supplies them.

For discovery, `tools/list` includes a `capability_index` with skill paths and
entry operations. Tool-only hosts can call `genomi.list_resources` with
`{"tools":{}}` for the index or `{"tools":{"operation":"variant.resolve"}}`
for a definition and its skill. Use `capability` for a whole category.
Dispatch focused calls with `genomi.invoke`.

```json
{"tool":"health_markers.review_genome","params":{}}
```

If the server is missing from the host tool list, start a new host session.
Use namespace filters for audits. Inspect `dependencyContract` and `parameterDefaults`.

Use arguments grounded in this chat, selected context, prior results or an
explicit override. For searches supply the original wording as
`semantic_context.raw_query`. Optional `host_expansions` and `host_entities`
are retrieval terms. Check `term_matches`, `term_misses` and source coverage.

## Optional compact evidence

Pass `"view":"compact"` beside `tool` and `params` in `genomi.invoke`, or
beside `job_id` in `genomi.check_background_job`. Completed evidence jobs
can return repeated records as `{"columns":[...],"rows":[[...]]}`.
Pair each row with its table's ordered columns. Every value is retained.
Small results, irregular records and inline calls keep their usual shape.

For the original records, call `full_trace.operation` with `full_trace.params`
in the same approved session and read `operation_result`. A changed result,
lost job or changed authorization can prevent replay. For pending work
use the returned `check` parameters to keep the view.

## Continue from evidence

Read `defaults_applied`, the `evidence_envelope`, source records and warnings.
Carry forward the snapshot ID, observations, citations, limitations and pending
jobs needed for follow-ups. Reuse evidence within its scope. When several
tools contribute or a finding matters, journal it with evidence links.
Journal entries are reasoning notes. Use the original records for claims.

| Result | Next step |
| --- | --- |
| `in_progress` | Call `genomi.check_background_job` with the job ID until the completed `operation_result` or failure. |
| `requires_library_install` or `ask_user` | Explain the blocked scope. Respect any refusal. Otherwise surface the question and use the supplied command only after approval. |
| `source_unavailable` | Try an independent source or report the gap. |
| Failed call | Preserve the actual cause. Resolve the prerequisite or correct the arguments using returned choices before retrying. Otherwise stop that branch and report what remains unknown. |

Combine relevant independent sources when one is inconclusive. If useful
plans differ materially in cost, explain the tradeoff once and follow the
user's choice. Keep direct observations, associations and predictions distinct.
Use source-specific comparisons for phenotype, GWAS, drug-target and screen
evidence. Judge candidates by the supporting records and alternatives.
Report a clean empty search only within the consulted scope.

## Genome intake and setup

`genomi.parse_source` detects VCF/gVCF, BAM, paired FASTQ, supported consumer
arrays, compressed archives and .genome bundles. Use a complete parse for
personal research. Confirm an assumed build before coordinate-based claims.
At `variants_ready`, variants can be queried. While `reference_pending`,
reference and callability conclusions remain provisional. Follow the reference
job in `next_actions`. For selection, profiles and lifecycle recovery see
`skills/active-genome-index/SKILL.md`. Reparse an approved stale index from its
known source for `needs_reparse`. Ask for a moved source or an update for
`schema_too_new`. A profile assignment question needs the user's nickname
and default preference.

For first installation see `INSTALL_FOR_AGENTS.md`. On an installed machine,
`genomi.install`, `genomi install` and `genomi update` update the runtime,
host skills, libraries, indexes and stale genomes. The library selection
defaults to everything. Use approved library IDs to narrow library downloads.
Check availability with `genomi.check_libraries`.

## Optional GenomiLab Research Desk

Request `tools/list` with `{"capability":"genomilab"}` to load the Lab
contracts and skill. For hosts with a fixed tool list, set
`GENOMI_MCP_GENOMILAB=1` in the local MCP server environment and restart the
host and server. Call `genomilab.*` directly in the same stdio session.
The directory marks this capability `direct_only`. Discovery leaves patient authorization unchanged.

## Default Tools

These tools appear in the default tool list. Their full metadata is available
without expansion.

Genomi context and users:

- `genomi.check_background_job`
- `genomi.check_libraries`
- `genomi.describe_context`
- `genomi.install`
- `genomi.invoke`
- `genomi.list_resources`
- `genomi.search_indexes`
- `genomi.set_response_profile`

Active Genome Index:

- `genomi.parse_source`

All other `active_genome_index.*` and focused genetics tools are invoke-only:
reach them via `genomi.invoke` after loading the matching capability skill.

Public research:

- `research.build_target_packet`
- `research.inspect_publications`
- `research.list_sources`
- `research.query`
- `research.record`
- `research.search`

Journal:

- `journal.append_entry`
- `journal.export_memory`
- `journal.search_entries`
- `journal.summarize`

## Answering

Lead with the answer. When a finding is grounded in a public dataset
(ClinVar, GWAS Catalog, PGS Catalog, 1000 Genomes panel, etc.) and that
source materially shapes the result, name the dataset inline in the
prose. Keep clinical language informational and recommend clinical
confirmation for medical decisions. Confidence is an answer-time
synthesis judgment, not static metadata. Adapt explanation depth to the
selected response profile without weakening evidence limits, privacy
boundaries, or clinical-confirmation language.
Explain what materially supports or limits a personal finding. Mention index
status only when it affects the answer. Derive confidence from source quality,
coverage, agreement and uncertainty. Use numbers only with cited support.
