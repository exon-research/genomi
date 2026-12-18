---
name: journal
description: |
  Maintain investigation memory over Genomi evidence links, reviewed source
  findings, decisions, contradictions, unresolved questions, and what a person
  reports about themselves. A genome's journal carries an investigation from
  one chat to the next.
tools:
  - journal.append_entry
  - journal.search_entries
  - journal.summarize
  - journal.export_memory
  - research.list_sources
  - research.build_target_packet
  - gnomad.fetch_population_frequency
  - research.record
  - research.query
  - research.search
mutating: true
---

# Journal and Research Memory

Use journal when an investigation spans multiple Genomi tools and the host
agent needs to record reasoning, evidence links, or reviewed source findings.

## Goal

Record the host agent's observations, hypotheses, decisions, contradictions,
plans, summaries, and unresolved questions while preserving traceability to
Genomi operations and evidence identifiers. Record what the person states
about themselves (conditions, symptoms, family history, medications, lab
values) as `patient_report` entries.

Journal entries are the append-only notebook. Reviewed research records are
source-memory entries in the evidence DB. They live in the same capability
because both preserve investigation memory, but they have different roles:
journal entries explain what the host agent concluded or still needs to check;
reviewed research records store source-backed findings for reuse.

Neither journal entries nor reviewed research records rank candidates by
themselves. Candidate ranking still belongs to the relevant evidence tools, with
reviewed source records passed only when a tool explicitly accepts them.

## Scopes

- `session`: current chat/session notebook. It may link private/sample evidence
  only after scoped Active Genome Index access is approved for this session.
- `project`: current workspace notebook. It is public/target-scoped and
  rejects private/sample evidence links and patient reports.
- `genome`: the notebook that belongs to the approved, selected genome. It
  persists across chats, opens only after Active Genome Index access is
  approved in the current session, and is removed with the genome.

## Continuing an investigation

Give every entry of one investigation the same `target` or tag. In a later
chat, after the person approves access to their genome, call
`journal.summarize` without a target to list the `targets` under
investigation, then with one `target` or `tags` to recover its patient
reports, plans, hypotheses, decisions, contradictions, open questions and
summaries.

When the picture changes, write the new hypothesis or summary with
`supersedes_entry_id` naming the version it replaces. The result reports
its `version` and `changes_from_superseded`. `journal.summarize` shows
current versions; earlier versions stay readable through
`journal.search_entries`.

Recorded entries, evidence links and amendments are never edited or removed.
An amendment adds a correction, clarification or note to an entry. Any other
change, including a new `decision_status`, is a new entry that supersedes it.

## Summaries that cite their entries

Pass `cited_entry_ids` when a `summary`, `decision` or `hypothesis` rests on
earlier entries of the same journal. Each read returns `cited_entries` with
the current state of every cited entry, and `review_reasons` when something
the entry rests on has changed: an entry it cites, directly or through other
entries, was corrected or superseded, is unresolved or unsupported, or was
written against an earlier genome snapshot. `journal.summarize` lists those
entries under `entries_to_review` and counts them in
`entries_to_review_count`.

`cited_evidence_operations` lists the Genomi operations behind everything
an entry rests on, and each cited entry lists its own as
`evidence_operations`. A link that names anything else, such as a model the
host ran itself, is returned with `host_supplied` and listed apart as
`host_supplied_operations`. Record such work with its method, model,
version and digests in the link. A claim with no Genomi evidence link, no
cited entry and no `decision_status` is recorded as `unresolved`.
`journal.search_entries` with `evidence_operation` lists the entries linked
to one operation.

Entries in a genome's journal carry `genome_snapshot`, the snapshot of the
genome index they were written against, and whether it is still current.

A genome's journal can follow an encrypted index transfer to another
computer. `active_genome_index.export_transfer` seals it beside the index
and `active_genome_index.restore_transfer` adds its entries on arrival.
When the restore replaces an index, the entries written in the replaced
index's journal are kept in the incoming one.

## Work shared between subagents

When subagents each review one area, give each a `created_by` name and have
it write its findings as entries. `journal.summarize` lists `contributors`,
and `journal.search_entries` with `created_by` returns one contributor's
entries. The summary that combines them cites their entries.

Give each subagent report a `deduplication_key`, such as
`round-1/cardiology_reviewer`. A repeated write under the same key returns
the entry already recorded, and a different report under that key is refused.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### journal.append_entry

**Use when**: Record an observation, hypothesis, decision, contradiction, plan, summary, unresolved question, or patient report, or append evidence/amendment to an existing entry.

**Params**: `scope` (string, one of session | project | genome); `entry_type` (string, one of observation | hypothesis | decision | contradiction | unresolved_question | protocol_note | plan | summary | patient_report); `content` (string); `title` (string); `tags` (array of string); `target` (object); `evidence_links` (array of object); `cited_entry_ids` (array of string); `supersedes_entry_id` (string); `deduplication_key` (string); `decision_status` (string, one of supported | unresolved | unsupported); `created_by` (string); `entry_id` (string); `amendment_type` (string, one of correction | clarification | note); `rationale` (string).

**Not for**: Not source evidence and not a candidate-ranking input by itself.

**Example prompts**: Record this supported Genomi finding with evidence links.

**Result semantics**: With no entry_id, creates a new entry. With entry_id, adds evidence_links and/or stores content as an append-only amendment; original entry text is preserved.

### journal.export_memory

**Use when**: The user or host agent explicitly wants the journal exported for ingestion by another memory system.

**Params**: `scope` (string, one of session | project | genome); `include_private_evidence` (boolean, default false).

**Result semantics**: Exports journal memory records only; private evidence links are omitted unless explicitly requested and approved.

### journal.search_entries

**Use when**: The host agent needs to recover recorded investigation state before continuing a multi-tool Genomi analysis.

**Params**: `expansion_weight` (number [0.001, 10] = 0.7); `rank_fusion_constant` (integer [1, 10000] = 60); `scope` (string, one of session | project | genome); `text` (string); `query` (string); `semantic_context` (object); `target` (object); `tag` (string); `tags` (array of string); `entry_type` (string, one of observation | hypothesis | decision | contradiction | unresolved_question | protocol_note | plan | summary | patient_report); `created_by` (string); `evidence_operation` (string); `limit` (integer, default 25).

**Result semantics**: Returns agent-authored notes and traceability links; journal entries are not source evidence.

### journal.summarize

**Use when**: The host agent needs a compact state of an ongoing Genomi investigation, or of one investigation selected by `target` or `tags`, before deciding next evidence steps.

**Params**: `scope` (string, one of session | project | genome); `target` (object); `tags` (array of string); `limit` (integer, default 8).

**Result semantics**: Summarizes journaled reasoning and patient reports only; evidence authority remains in the linked Genomi outputs and public sources.

## Operating Checks

- Link evidence for traceability, but treat linked Genomi outputs and public
  sources as the authority.
- When a downstream tool needs `source_records`, provide reviewed research or
  tool-returned source records that satisfy that tool's verified source-record
  input contract.
- Use `journal.append_entry` with `entry_id` for corrections; do not silently
  overwrite entries.
- Omit private evidence links from memory exports unless the user explicitly
  requests them and scoped Active Genome Index access is approved for the
  session.
