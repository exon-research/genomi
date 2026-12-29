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
  only after scoped Active Genome Index access is approved for this session,
  and returns that evidence only while the same genome is the approved one.
- `project`: current workspace notebook. It is public/target-scoped and
  rejects private/sample evidence links and patient reports.
- `genome`: the notebook that belongs to the approved, selected genome. It
  persists across chats, opens only after Active Genome Index access is
  approved in the current session, and is removed with the genome.

Every journal file is encrypted on disk, and its key is kept apart from it.
`sealed_store_key_unavailable` means this computer does not hold the key: the
file was copied from elsewhere, or the key was removed. `sealed_store_unreadable`
means the file was altered. Tell the person; do not delete or replace the
file. A journal moves between computers with an encrypted index transfer.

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

One write holds at most 100,000 characters of text.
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

## Checking saved ClinVar evidence

With full approval for the same genome, the Journal rechecks the ClinVar
rows returned by a linked `variant.resolve` within its original limit.
A verified empty result from a complete index can flag a later addition.
A new release date alone does not trigger review.

- `clinvar_evidence_changed` means a record was added, lost or changed.
  A change can leave the specific conclusion intact. Review the evidence
  before deciding whether to revise it.
- `clinvar_evidence_unverified` means the saved reading could not be checked.
  This includes older personal lookups without a comparison digest and
  empty lookups against incomplete indexes. Keep the note as history.
  It cannot by itself support a new `supported` decision.

If no ClinVar source was consulted, the sample call can still document
the observed genotype. It gives no evidence of absence from ClinVar.
An unavailable release, a transferred link or an unreplayable custom
database needs separate verification.

### Following a review flag under the current approval

1. Read `summary.entries_to_review` from `journal.summarize`. A
   `cited_entry_` prefix identifies a dependency. Follow `cited_entries`
   through each level with `journal.search_entries` in the same scope,
   passing the exact entry ID as `text`.
2. Find the observation's `variant.resolve` link in `evidence_links`.
   Check the genome, build and target in the visible `linked_payload.params`.
   Repeat the lookup only within current access. Leave hidden links alone.
3. If a finding snapshot was recorded before the refresh, compare its
   `finding_snapshot_id` with `evidence_updates.compare_finding_snapshot`.
   Check both releases and the sample revision. Page through changes for
   the same `clinvar_id` and exact allele on that build. Review `from` and
   `to` where present, limited to `compared_fields`.

Snapshots cover carried matches. A missing baseline, an untracked field
or no matching change cannot establish that every queried record is stable.
See [Evidence Updates](../evidence-updates/SKILL.md) for recording a baseline.

## Evidence links

Private results belong to the access granted when the lookup ran. If access
changes, run the lookup again within the current approval before linking it.
A restricted session cannot use hidden private links in earlier notes to
support a new decision.

Link a Genomi result by naming the call that produced it: the `operation`
and the `params` it was called with in this chat.

```json
{"operation": "variant.resolve", "params": {"rsid": "rs429358"}}
```

Genomi matches the link to a call of an evidence-producing operation that
returned evidence in this chat, either from the currently approved genome
revision or from public sources. It writes the link's `input_digest` and
`output_digest` itself. After a revision changes, run a private operation
again before citing its result in a new entry. For repeated calls with
identical parameters, the newest eligible result determines whether the
link is public or private. A link whose `params` match no such call is refused with
`evidence_link_call_not_completed_in_this_session`. Call the operation, then
link it. A call that was blocked, or whose `finding_state` is `not_assessed`,
returned no evidence to link.

A matched call that read the genome is private to that genome's journal. A
matched call that read no genome is returned with `genome_not_read`. Genomi
checks that the call was made, not that it bears on the claim: that judgment
is the host's.

A link holds `operation`, `params`, `evidence_id`, `finding_id`,
`coverage_state`, `source_url` and `linked_payload`. Any other field is
refused with `invalid_params`.

A link that names anything else is kept as a pointer and returned with
`host_supplied`: a web source, a model the host ran itself, one of the
`sequence` installed-model operations, `genomi.invoke`. Record such work
with its method, model, version and digests in `linked_payload`.

`cited_evidence_operations` lists the operations Genomi completed behind
everything an entry rests on, and each cited entry lists its own as
`evidence_operations`. Everything else is listed apart as
`host_supplied_operations`. `journal.search_entries` with
`evidence_operation` lists the entries linked to one operation.

An `observation`, `hypothesis`, `decision`, `contradiction` or `summary` is
recorded as `supported` only when it links a call Genomi completed, or cites
such entries that do and are not marked `unsupported`. Without that it is
recorded as `unresolved`, and one sent as `supported` is refused with
`supported_claim_without_genomi_evidence_or_citation`. No other entry type is
recorded as `supported`.

Entries in a genome's journal carry `genome_snapshot`, the snapshot of the
genome index they were written against, and whether it is still current.
An upgrade that only reorganizes records preserves their standing. When an
upgrade corrects sample measurements, earlier findings and notes with
private evidence need review. Citations carry that review forward. Independent
reports and plans remain usable. The original decisions and links stay in
the journal. Each private result retains the revision it read, including a
result added to a note later. A note can belong to the active revision and
still show `private_evidence_from_different_snapshot` for a later attachment.
An older result with no record of the revision it read carries
`private_evidence_snapshot_unverified` in either journal. A current entry
alone cannot verify that result. Check `review_reasons` before relying on it.
For new decisions, run the call
again and write a new finding if the prior result came from a different
revision or an older journal lacks the revision for that result.

A genome's journal can follow an encrypted index transfer to another
computer. `active_genome_index.export_transfer` seals it beside the index
and `active_genome_index.restore_transfer` adds its entries on arrival.
When the restore replaces an index, the entries written in the replaced
index's journal are kept in the incoming one. When two computers revised the
same entry, one revision stands and both are listed for review with
`revised_in_parallel`. Carried entries meet the same wording rules as new
ones. A journal with an entry that does not is refused with
`transfer_journal_entry_refused`, which names the entry. Calls completed on
the other computer are kept as pointers, returned with `host_supplied` and
`recorded_on_another_computer` in `linked_payload`. A carried `supported`
entry is listed for review with
`supported_on_evidence_not_recorded_on_this_computer` until a call completed
on this computer is linked to it. When replacing an index on the original
computer, Genomi retains its local receipt if the returning reference,
entry and recorded result match. Other computers' calls remain pointers.

When the person's own source file changes and is parsed again, or an index is
extended with more of their files, `genomi.parse_source` reports
`journal_entries_kept_from_earlier_index`. Those entries were written against
the earlier data, so they are listed for review. Notes follow only between
indexes of the same profile, and only from an earlier index this chat has
approved. Otherwise the result carries the warning
`earlier_index_journal_not_kept:ask_user_to_approve_earlier_index_then_parse_again`.

## Research notes, not diagnoses

A genome's journal refuses an entry or amendment that, in the writer's own
voice, states the person's diagnosis, directs their care, states a dose,
claims what care suits them, or says a result needs no confirmation, with
`diagnosis_or_treatment_directive`. The refusal names the `statement_kind`
and the `clause` it read. Every text field is read: content, title, tags,
target keys and values, `created_by`, `deduplication_key`, `rationale` and
each link's identifiers and `linked_payload`.

A sentence that names a condition, a medicine, a dose, a procedure or a
verdict about the person must say whose statement it is or how sure it is.
"The person takes warfarin." is refused; "The person reports taking
warfarin." is recorded. These are recorded:

- what a source says, with the source named ("CPIC recommends …", "The
  laboratory report states …", "ClinVar classifies …");
- what the person or their clinician said ("The person reports taking …",
  "self-reported", "Her GP prescribed …");
- what is open, hedged or denied ("may be …", "it is not known whether …",
  "this is not a diagnosis", "does not establish …");
- an open question about evidence or mechanism;
- work on the analysis ("Stop the scan if the library is missing", "Next:
  look up …");
- what a gene, a variant or a score relates to in general ("Variants in HFE
  are associated with haemochromatosis.");
- that a result needs clinical confirmation or is for a clinician to decide.

A sentence that names none of these things is not read this way: a
genotype, a depth, a coordinate, a file. A name alone, as a title or a tag,
is recorded.

A statement of what a variant is or causes ("This variant is pathogenic.")
is refused with `variant_verdict_without_source` unless the sentence names
its source or the entry links a call Genomi completed.

The check reads plain wording. It does not settle what a note may be relied
on for: that comes from the evidence the note links.

A `patient_report` keeps what the person says of themselves: first-person
sentences ("I was told to stop …", "I have …"), what the note attributes to
them, and a bare condition or medicine with its dose ("Levothyroxine 50 mcg
daily."). A statement about the person in another voice ("The person has
…") or an instruction with no speaker is refused there too.

Record what the person should take to their clinician as a
`clinician_question`: one open question of 20 to 2,000 characters about
evidence or mechanism, with `cited_entry_ids`. It names a `target` value or
tag of an entry it cites, and no other gene, variant or transcript
identifier. It does not ask whether to start, stop or change care.
`journal.summarize` lists these under `clinician_questions`.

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

**Params**: `scope` (string, one of session | project | genome); `entry_type` (string, one of observation | hypothesis | decision | contradiction | unresolved_question | protocol_note | plan | summary | patient_report | clinician_question); `content` (string); `title` (string); `tags` (array of string); `target` (object); `evidence_links` (array of object); `cited_entry_ids` (array of string); `supersedes_entry_id` (string); `deduplication_key` (string); `decision_status` (string, one of supported | unresolved | unsupported); `created_by` (string); `entry_id` (string); `amendment_type` (string, one of correction | clarification | note); `rationale` (string).

**Not for**: Not source evidence and not a candidate-ranking input by itself.

**Example prompts**: Record this supported Genomi finding with evidence links.

**Result semantics**: With no entry_id, creates a new entry. With entry_id, adds evidence_links and/or stores content as an append-only amendment; original entry text is preserved.

### journal.export_memory

**Use when**: The user or host agent explicitly wants the journal exported for ingestion by another memory system.

**Params**: `scope` (string, one of session | project | genome); `include_private_evidence` (boolean, default false).

**Result semantics**: Exports journal memory records only; private evidence links are omitted unless explicitly requested and approved.

### journal.search_entries

**Use when**: The host agent needs to recover recorded investigation state before continuing a multi-tool Genomi analysis.

**Params**: `expansion_weight` (number [0.001, 10] = 0.7); `rank_fusion_constant` (integer [1, 10000] = 60); `scope` (string, one of session | project | genome); `text` (string); `semantic_context` (object); `target` (object); `tags` (array of string); `entry_type` (string, one of observation | hypothesis | decision | contradiction | unresolved_question | protocol_note | plan | summary | patient_report | clinician_question); `created_by` (string); `evidence_operation` (string); `limit` (integer, default 25).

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
