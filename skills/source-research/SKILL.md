---
name: journal-source-research
description: |
  Journal sub-skill for focused public/source evidence review and reviewed
  finding write-back before interpretation or answer synthesis.
tools:
  - research.inspect_publications
  - research.list_sources
  - research.build_target_packet
  - gnomad.fetch_population_frequency
  - phenotype.plan_risk_investigation
  - pharmacogenomics.fetch_pgxdb
  - research.record
  - research.query
  - research.search
mutating: true
---

# Source research

Review public evidence about an identified target. Distinguish source
records, reviewed findings and personal interpretation.

## Privacy and storage

Send external services only selected public identifiers, drugs, conditions
or topics. Keep genome files, candidate inventories, and personal medical
and family history local. Use the approved Active Genome Index evidence
database or an explicit private database for personal interpretation.
Use shared storage only for reusable public findings.

## Evidence review

When source choice is uncertain, use `research.list_sources`. Check
`query_mode`, `public_target_inputs` and `genomi_operations`. Use an
implemented adapter or review the original publication or official source.
Check `dependencyContract` for local and network requirements. A source
failure leaves an evidence gap. Consult independent sources when needed.
Keep gene function, disease association and clinical validity separate.

Record reviewed findings before using them in an answer. Follow the
catalog's `storage_contract` for the target, title, URL, access date and
specific finding. Use `research.record` with a reviewed payload or a
file such as `{"input":"finding.json","scope":"shared"}`. A public-only
call can omit `db`. Choose `private` explicitly for personal findings.

## Tools

### gnomad.fetch_population_frequency

Fetch reusable gnomAD public population frequency for one allele and write it into evidence storage.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, session); `shared_db` (path, session); `sync_shared` (boolean, default true); `dataset` (string, default gnomad_r4); `genome_build` (string, default GRCh38, session); `api_url` (string, default https://gnomad.broadinstitute.org/api).

**Use when**: gnomAD population frequency would change interpretation of an exact public allele or candidate variant.

**Why necessary**: gnomAD allele frequency changes interpretation; common and rare variants should not be discussed the same way.

**Result semantics**: Writes reusable aggregate public gnomAD frequency rows using selected public allele data.

### research.build_target_packet

Build a target-centric evidence packet after the agent identifies the user's target.

**Params**: `target_type` (string, required, one of condition | drug | gene | topic | variant); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `gene` (string); `drug` (string); `condition` (string); `topic` (string); `db` (path, session); `genome_build` (string, default GRCh38, session); `source_id` (string); `limit` (integer, default 20).

**Use when**: The agent has selected a gene, drug, condition, topic, or allele and needs local/source context for synthesis.

**Why necessary**: A target packet keeps gene, drug, condition, topic, and allele context grouped before synthesis.

**Result semantics**: Returns context and source candidates for agent synthesis.

### research.inspect_publications

Inspect citations, linked notices and optional abstracts in a supplied PubMed XML or Europe PMC JSON export (up to 16 MiB).

**Params**: `export` (path, required); `pmids` (array of string); `include_abstracts` (boolean, default false); `offset` (integer, default 0, at least 0); `limit` (integer, default 5, at least 1, at most 20).

**Use when**: Check study types, citation identity or notice links in a saved PubMed article set or Europe PMC search response. Use `pmids` for exact MED identifiers and `include_abstracts` for source sections.

**Why necessary**: A correction, the corrected article and a paper citing it can have different identifiers.

**Result semantics**: Record numbers are one-based within the file. Page with `next_offset` over matching records in file order. A missing field or ID only describes the supplied export. The file hash identifies the input. It does not verify its origin or freshness. Check linked notices and the original paper before making claims.

### research.list_sources

List source catalogs relevant to a target type or one source ID.

**Params**: `target_type` (string, one of condition | drug | gene | topic | variant); `source_id` (string).

**Use when**: choosing public source families for a target type or inspecting one source contract.

**Why necessary**: Source choice is part of the evidence contract; agents need to know which public adapters fit a target.

**Result semantics**: Returns source adapter and focused-review contracts for the host agent's selected public target.

### research.query

Retrieve reviewed research for an exact target from local evidence storage.

**Params**: `target_type` (string, required, one of condition | drug | gene | topic | variant); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `gene` (string); `drug` (string); `condition` (string); `topic` (string); `db` (path, session); `genome_build` (string, default GRCh38, session); `scope` (string, one of private | shared); `limit` (integer, default 20).

**Use when**: the agent needs stored reviewed research for one exact target.

**Why necessary**: Exact-target research retrieval prevents agents from relying on vague memory of prior reviews.

### research.record

Store reviewed source findings or tool-returned record_research_payloads in evidence storage with explicit shared/private scope.

**Params**: `db` (path, session); `shared_db` (path, session); `input` (path); `payload` (any); `scope` (string, one of private | shared, default shared); `sync_shared` (boolean, default true).

**Use when**: Use after the agent has a reviewed source finding or tool-returned research payload that should be stored with scope.

**Why necessary**: Reviewed findings need durable, scoped storage so later answers can reuse source-backed evidence.

**Result semantics**: Writes reviewed public-target or private user-specific findings according to scope; private scope requires an active/private evidence DB.

### research.search

Token-search reviewed research findings stored in local evidence storage.

**Params**: `query` (string, required); `db` (path, session); `semantic_context` (object); `target_type` (string, one of condition | drug | gene | topic | variant); `scope` (string, one of private | shared); `limit` (integer, default 50).

**Use when**: the agent needs token search across stored reviewed findings and does not have exact target fields.

**Why necessary**: Token search recovers stored findings when exact target fields are unknown.

## Related guidance

> **Convention:** See `skills/conventions/evidence-quality.md`.
> **Convention:** See `skills/_output-rules.md`.
