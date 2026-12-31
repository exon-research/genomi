---
name: journal-source-research
description: |
  Journal sub-skill for focused public/source evidence review and reviewed
  finding write-back before interpretation or answer synthesis.
tools:
  - research.inspect_publications
  - research.fetch_source_records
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
Check the selected profile before saving. In a registered store, each
personal note belongs to that profile across index revisions. Sharing a
file never assigns old or standalone notes to a profile. If a historical
note is missing, verify its provenance before recording it again. Keep
both scope and finding ID when citing an item from mixed results.
When shared copies have the same ID, the latest capture takes precedence.
Use the source access date separately to assess freshness.

## Tools

### gnomad.fetch_population_frequency

**Use when**: gnomAD population frequency would change interpretation of an exact public allele or candidate variant.

**Params**: `chrom` (string, required); `pos` (integer, required); `ref` (string, required); `alt` (string, required); `db` (path, session); `shared_db` (path, session); `sync_shared` (boolean, default true); `dataset` (string); `genome_build` (string, default GRCh38, session); `api_url` (string, default https://gnomad.broadinstitute.org/api).

**Result semantics**: Writes reusable aggregate public gnomAD frequency rows using selected public allele data.

### research.build_target_packet

**Use when**: The agent has selected a gene, drug, condition, topic, or allele and needs local/source context for synthesis.

**Params**: `target_type` (string, required, one of condition | drug | gene | topic | variant); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `gene` (string); `drug` (string); `condition` (string); `topic` (string); `db` (path, session); `genome_build` (string, default GRCh38, session); `source_id` (string); `limit` (integer, default 20).

**Result semantics**: Returns context and source candidates for agent synthesis.

### research.inspect_publications

**Use when**: Check study types, citation identity or notice links in a saved PubMed article set or Europe PMC search response. Use `pmids` for exact MED identifiers and `include_abstracts` for source sections.

**Params**: `export` (path, required); `pmids` (array of string); `include_abstracts` (boolean, default false); `offset` (integer, default 0, at least 0); `limit` (integer [1, 20] = 5).

**Result semantics**: Record numbers are one-based within the file. Page with `next_offset` over matching records in file order. A missing field or ID only describes the supplied export. The file hash identifies the input. It does not verify its origin or freshness. Check linked notices and the original paper before making claims.

### research.fetch_source_records

**Use when**: Finding publications, registered studies or drug labels on a public target. `pubmed` takes a PubMed query, `clinicaltrials_gov` free terms, and `openfda_drug_label` an openFDA search such as `openfda.generic_name:clopidogrel`; its terms must all match unless the query uses `AND`, `OR` or brackets itself. Put no personal detail in `query`.

**Params**: `source` (string, required, one of pubmed | clinicaltrials_gov | openfda_drug_label); `query` (string, required); `limit` (integer [1, 25] = 10).

**Result semantics**: `records` are the source's own, in its order, each with `record_id` and `url`; `matching_record_count` is the source's total for the query. A label record lists the `sections` the label holds, not their text. Read a record at its `url` before recording a finding from it. `in_scope_empty` means this source returned nothing for this query. `source_unavailable` is an evidence gap, not an empty result. `out_of_scope_for_input` means the source refused the query as written.

### research.list_sources

**Use when**: choosing public source families for a target type or inspecting one source contract.

**Params**: `target_type` (string, one of condition | drug | gene | topic | variant); `source_id` (string).

**Result semantics**: Returns source adapter and focused-review contracts for the host agent's selected public target.

### research.query

**Use when**: the agent needs stored reviewed research for one exact target.

**Params**: `target_type` (string, required, one of condition | drug | gene | topic | variant); `chrom` (string); `pos` (integer); `ref` (string); `alt` (string); `gene` (string); `drug` (string); `condition` (string); `topic` (string); `db` (path, session); `genome_build` (string, default GRCh38, session); `scope` (string, one of private | shared); `limit` (integer, default 20).

### research.record

**Use when**: Use after the agent has a reviewed source finding or tool-returned research payload that should be stored with scope.

**Params**: `db` (path, session); `shared_db` (path, session); `input` (path); `payload` (any); `scope` (string, one of private | shared, default shared); `sync_shared` (boolean, default true).

**Result semantics**: Writes reviewed public-target or private user-specific findings according to scope; private scope requires an active/private evidence DB.

### research.search

**Use when**: the agent needs token search across stored reviewed findings and does not have exact target fields.

**Params**: `query` (string, required); `expansion_weight` (number [0.001, 10] = 0.7); `rank_fusion_constant` (integer [1, 10000] = 60); `db` (path, session); `semantic_context` (object); `target_type` (string, one of condition | drug | gene | topic | variant); `scope` (string, one of private | shared); `limit` (integer, default 50, at least 1).

## Related guidance

> **Convention:** See `skills/conventions/evidence-quality.md`.
> **Convention:** See `skills/_output-rules.md`.
