# Unreleased

- Run `genomi install` to update the runtime and schedule approved AGI
  migrations. A partial install returns its JSON report and exits with
  code 1. See [storage and recovery](docs/agi-storage.md) for older array
  and bundle imports that require the original data.

- [Journal review](skills/journal/SKILL.md#checking-saved-clinvar-evidence)
  now tracks additions to verified empty ClinVar lookups. Older personal
  lookups without a saved comparison remain in history. Repeat them under
  current approval before using them as sole support for a new decision.
- Older PRS reference caches can require an approved reimport with
  `prs.import_reference_genotypes`. Unresolved marker copy counts remain
  unknown. Treat a missing count as unavailable, never as zero.

- GenomiLab and the decode dashboard are dissolved into Genomi's own tools.
  The host agent owns the conversation, planning, subagents and the written
  answer; Genomi supplies evidence and the record. `genomilab.*`, `decode.*`,
  the Research Desk portal and their extra dependencies are removed. What
  each did is now done this way:

  | Before | Now |
  | --- | --- |
  | Investigation, plan, hypotheses, gaps and brief records | `journal.append_entry` with `scope` `genome`; `journal.summarize` by `target` or `tags` returns one investigation's patient reports, plans, observations, hypotheses, decisions, contradictions, open questions and summaries |
  | Patient observations | `patient_report` journal entries, kept in the session or genome journal and refused by project journals |
  | Workspace authorization and revocation | `active_genome_index.approve_access` and `revoke_access`; a genome's journal opens only after approval in the current chat and is deleted with the genome |
  | Authorization for one variant or a bounded gene list | `read_targets` on `active_genome_index.approve_access`, with up to 10 genes, 100 rsIDs and 100 exact alleles. `variant.resolve` and `variant.find_gene_variants` read the genome for those targets only, with bounded row counts. Every other genome read returns `outside_approved_read_targets`, or answers from public sources and reports `genome_not_read`. The limit covers every genome read in the chat and stays until the person's next approval, which reports any limit it drops as `session_limits_removed` |
  | Specialist board and progress reports | The host's own subagents; each records findings as journal entries under its `created_by` name. `journal.summarize` lists `contributors` and `journal.search_entries` filters by `created_by` |
  | Immutable investigation records | Journal entries, evidence links and amendments are append-only in the journal database itself; an edit, a delete or a second record under an existing id is refused |
  | Profile snapshots bound to an investigation | Each genome-journal entry records the genome snapshot it was written against and reports whether that snapshot is still current |
  | Hypothesis and brief versions with a diff | `supersedes_entry_id` on `journal.append_entry` records a new version of the same kind of entry and returns `version` and `changes_from_superseded`. `journal.summarize` shows current versions and counts the superseded ones |
  | Listing a person's investigations | `journal.summarize` without a target lists the `targets` under investigation with entry counts and latest activity |
  | Idempotent specialist reports | `deduplication_key` on `journal.append_entry`: a repeated write returns the recorded entry; a different entry under the same key is refused |
  | ESM and Proto executors | `sequence.run_substitution_model` and `sequence.run_experiment_design_model` run a model that an installed Python package offers through the `genomi.protein_substitution_models` or `genomi.experiment_design_models` entry point group. GenomiLab also ran these only through a locally installed executor; its Biohub and Modal code tested a connection and sent no sequence. Genomi checks the substitution and runs the model in its own process, away from the server's folder and environment. On Linux that process has no network interface; elsewhere its Python socket calls are refused. `model_run.network_isolation` says which. A substitution model receives the two sequences and answers with exactly `metric`, `reference_score`, `alternate_score` and `delta`, which must equal the alternate minus the reference. A design model is blinded: it receives the substitution, the objective, the arm classes and the readouts, and no sequence. Its design comes back with arm labels Genomi deals afresh (`arm_01` onward), `quality_controls` picked from a fixed list, and `analysis_plan` as comparisons of a requested `readout` between two arm labels with a `statistic` from a fixed list. A design holds no text a model wrote, so a model cannot address the host; the host writes the protocol's prose. The objective passes the journal's wording check. Without `required_arm_classes` a design compares the four arms GenomiLab fixed. With no model installed the result is `model_not_installed`. Genomi ships no model |
  | Encrypted store with its key in the operating system keyring | Every journal file is sealed whole with AES-256-GCM: nothing of it, table names included, can be read from the file. Its key is kept apart from it, in the operating system keyring when the machine has one and otherwise in a private key file under Genomi's data root, so Genomi also runs where GenomiLab refused to start. An altered file, or one whose key this computer does not hold, is refused and left as it is (`sealed_store_unreadable`, `sealed_store_key_unavailable`). The journals an earlier release wrote are listed once, the first time a journal is used or `genomi install` runs, and sealed; one whose folder is not attached then is sealed by the `genomi install` that finds it. A plain database that appears anywhere else, or later, is refused, never opened. `genomi.list_resources` reports each journal's `key_storage`. Removing a genome removes its journal's key |
  | Privacy and activity view | `active_genome_index.list_privacy_activity` lists, newest first, each approval of genome access with what the person did that gave it and how many targets it was limited to, each time an approval ended and why, each approved public lookup, and every call that reached an operation with a network source, with its sources, listed before it is sent and again if it then fails. No request, result or digest of one is kept |
  | Provider credentials and remote literature search | `research.fetch_source_records` searches PubMed, ClinicalTrials.gov and FDA drug labels directly and returns each source's own records with identifiers and links. None needs a key or an account, so Genomi stores no credential. Under `confirm_public_lookups` each search is put to the person first. A service the person subscribes to is connected in the host, and its findings are recorded through `research.record` or a journal link as supplied work |
  | Approval in the portal, outside the chat | Where the host can prompt its user (MCP elicitation), Genomi puts each genome-access approval, each genome file or backup a call names, and each held public lookup to the person in the host's own prompt before acting on it. The prompt names the genome from Genomi's own record, says what the lookup sends, and says which earlier limit an approval would end. The agent cannot answer that prompt; a decline, a dismissed prompt or a prompt that fails records nothing. `active_genome_index.list_privacy_activity` marks such approvals with `approval_confirmed_by_person`. A host without a prompt keeps the agent's `approved_by_user` statement |
  | Research artifacts kept apart from evidence | A journal link is Genomi evidence only when it names an evidence-producing operation and its `params` match a call that returned evidence in the chat, for the genome the chat may read or for no genome. Genomi then writes the link's `input_digest` and `output_digest` itself. A link to a call that read the genome is private to that genome's journal, and one that read no genome is returned with `genome_not_read`. Any other link (a web source, a model the host ran, an installed-model run, a call recorded on another computer) is returned as `host_supplied`, listed apart from `evidence_operations`, and cannot make a claim `supported`. `journal.search_entries` with `evidence_operation` lists the entries linked to one operation |
  | Brief validation against cited evidence | `cited_entry_ids` on `journal.append_entry`: a summary may cite only entries of its own journal. Every read returns the cited entries' current state and `review_reasons`, which follow citations to any depth; `journal.summarize` lists `entries_to_review` and counts them |
  | Approval of each outbound provider request | `confirm_public_lookups` on `active_genome_index.approve_access`, with or without a genome. Each operation that contacts a network source is then refused with `public_lookup_approval_required` and the exact operation, parameters and sources. It runs once after the person approves that request by its `request_sha256`. Lookups stay held until the person's next approval. No tool sends genotypes to a network source |
  | Narrative checks against diagnosis and treatment directives | A genome's journal refuses an entry or amendment that, in the writer's own voice, states the person's diagnosis, directs their care, states a dose, claims what care suits them or waives confirmation, with `diagnosis_or_treatment_directive`, the `statement_kind` and the `clause`. A sentence is refused when it has that form and names a condition, a medicine, a procedure or a dose. It reads every text field, link fields and object keys included, in time proportional to the text, through line breaks, markup, hidden characters and look-alike letters. A statement of what a variant is or causes is refused with `variant_verdict_without_source` unless it names its source or the entry links a call Genomi completed. What a named source or the person said, what is open or denied, and instructions about the analysis are recorded. A `patient_report` keeps what the person says of themselves and refuses a statement about them in another voice. The check reads plain wording and is not a proof against rewording |
  | Clinician questions | The `clinician_question` entry type: one open question about evidence or mechanism that names a term of an entry it cites and no other identifier, and does not ask whether to start, stop or change care. `journal.summarize` lists `clinician_questions` |
  | Plan requests and request polling | Direct tool calls and `genomi.check_background_job` |
  | Sequence-substitution verification | `sequence.verify_protein_substitution`, which also checks the coding change against a supplied coding sequence |
  | Public effect predictions | `variant.fetch_effect_predictions` (AlphaMissense, LOFTEE, gnomAD constraint) |
  | Disease, phenotype, pathway and drug-target evidence | The same `phenotype.*`, `pathway.*`, `variant.*` and `rare_variants.*` tools, called directly |
  | Literature, regulatory, trial-registry, protein and structure sources | `research.fetch_source_records` finds PubMed, ClinicalTrials.gov and FDA label records; `research.list_sources` lists those beside UniProt, RCSB PDB, ChEMBL and the other FDA sources; `research.inspect_publications` and `research.record` keep what the host reviewed |
  | Evidence refresh state | `evidence_updates.record_finding_snapshot` and `compare_finding_snapshot` report what changed after a library refresh |
  | Research artifacts with method and digests | Journal evidence links carry the `operation`, the `params` of the call, and the `input_digest` and `output_digest` Genomi writes for it |
  | Whole-genome dashboard | The host composes the same capability tools in the chat |

- Genomi now needs Python 3.11 or later, and installs `cryptography` and
  `keyring` for the sealed journal.

- An approval given before a genome was removed no longer opens a genome
  added again under the same id: each chat approves it afresh.

- A file's content digest is no longer remembered until the file has been
  unchanged for a second, so a file rewritten in place within one clock tick
  of its last change is read again. Archive capture waits out that tick
  before it reads a file changed a moment ago, so a change during the read
  is always seen.

- An encrypted index transfer now brings the genome's journal with it.
  `active_genome_index.export_transfer` writes a second encrypted file,
  named like the index with `.journal.age`, when the journal has entries.
  Pass it to `active_genome_index.restore_transfer` as `journal` with its
  `journal_sha256`. Restore accepts only the journal sealed with that index,
  adds the entries the receiving journal lacks and keeps every entry it
  already holds. The index file itself is unchanged. `.agi` backups do not
  include the journal. When a restore replaces an index, the entries written
  in the replaced index's journal are kept in the incoming one and reported
  as `journal_entries_kept_from_replaced_index`. Journal entries stay current
  when `genomi install` migrates an index.

- Journal entries have one way to be replaced: a new entry with
  `supersedes_entry_id`. The `superseded` decision status and the
  `supersession` amendment type are removed. With `entry_id`,
  `journal.append_entry` accepts an amendment and evidence links only.

- An observation, hypothesis, decision, contradiction or summary is recorded
  as `supported` only when it links a call Genomi completed in the chat, or
  cites such entries that do. No other entry type is recorded as
  `supported`. A link names that call by its `operation` and `params`, and
  holds no field beyond `operation`, `params`, `evidence_id`, `finding_id`,
  `coverage_state`, `source_url` and `linked_payload`. A journal carried from
  another computer keeps that computer's calls as pointers, and lists a
  carried `supported` entry for review with
  `supported_on_evidence_not_recorded_on_this_computer`. `input_digest` and
  `output_digest` are no longer accepted from the host.
  `journal.search_entries` takes `text` and `tags`; `query` and `tag` are
  removed. `total_matches` counts every match when host terms rank a limited
  page.

- A chat's journal returns evidence about a genome only while that genome is
  the approved one, and chats whose context files share a folder keep
  separate journals.

- When a person's changed source file is parsed again, or their index is
  extended with more files, the notes about the earlier index follow it.
  `genomi.parse_source` reports `journal_entries_kept_from_earlier_index`,
  and the journal lists those entries for review. Notes follow only between
  indexes of one profile, and only from an index the chat has approved. When
  two computers revised the same entry, both revisions are listed for review
  as `revised_in_parallel`. A carried journal must meet the rules for new
  entries, or the restore is refused with `transfer_journal_entry_refused`.

- Tidying the registry no longer merges two profiles' indexes parsed from
  one file path, and no longer passes a chat's approval from a removed index
  to the one kept.

- Samples using the same installed ClinVar file and genome build now share a
  compressed, read-only index. Matching and candidate scans automatically
  reclaim verified duplicates in the selected genome's evidence database
  and retry interrupted cleanup. Private evidence stays in place.

- Genomi now recognizes [Sequencing.com reference blocks](https://sequencing.com/knowledge-center/faqs/what-types-data-are-provided-your-dna-testing-and-genome-sequencing)
  in VCF and gVCF files. A passing reference block with explicit positive
  `MIN_DP` can support a call at the required depth even when its recorded
  `GQ` is zero. Variant calls and other providers keep their existing quality
  rules. AGI 12 and 13 snapshots already contain the necessary evidence.

- Reparse earlier Active Genome Indexes from the approved source for schema 8.
  Genomi now checks every genotype copy against the ordered ALT list before
  indexing a call. Unresolved copies withhold dosage and reference support.
  Phased calls retain their separators, haploid calls retain their ploidy,
  and adjacent named reference sites stay individually searchable.
  See [genotype integrity checks](evals/genotype_integrity.md).

- Use `prs.check_score_overlap` for [paged score evidence](evals/score_sensitivity.md),
  including observed contributions, exclusion reasons and absolute weight
  coverage. `prs.calculate_score` reports bounds for unresolved autosomal
  terms. Custom loss simulations now belong in the researcher's analysis.
  Reimport scoring files cached before additive weight validation.

- Default-user selection is metadata-only; previously imported Active Genome
  Index data now always requires explicit current-session read approval.
- Runtime context, registry, and background-job state now use private file
  permissions, atomic JSON writes, and symlink refusal.
- Tool errors now carry the facts needed to correct the call instead of prose
  to guess from: an omitted, non-existent, or directory genome source returns
  `invalid_genome_source_path` with the genome-like files found beside it, an
  unknown library
  returns `unknown_library` with the known library ids, and an unknown
  operation returns `unknown_operation` with the operations registered in that
  namespace and the resolved skill document. `unknown_tool` is replaced by
  `unknown_operation`.
- Repeating a failed MCP call with identical arguments is reported with
  `identical_failed_call_count` and the
  `repeated_identical_failed_call:change_arguments_or_ask_user` guidance code.
- `clinvar.scan_candidates` reserves part of its capped inventory for every
  evidence group, so risk-factor and drug-response rows are no longer cut off
  by the far larger conflicting and uncertain groups on a whole genome. It
  returns `candidates_by_evidence_group`, a compact candidate table per group
  with selected and emitted counts that MCP presentation no longer cuts to the
  first few rows, orders homozygous observations first at equal ClinVar
  evidence strength, and accepts `evidence_groups` to inventory one group in
  more depth.
- Added the `health-markers` capability. `health_markers.scan_markers` reads
  a curated table of well-established markers (APOE ε2/ε3/ε4, Factor V Leiden,
  prothrombin G20210A, HFE C282Y/H63D, alpha-1 antitrypsin Pi*Z/Pi*S, Lp(a),
  9p21, TCF7L2) directly from the Active Genome Index in one call. It counts
  the named effect allele from the observed genotype, so results are correct
  where a reference assembly carries the effect allele (Factor V Leiden on
  GRCh37), gives every marker a typed call state so an unread or low-quality
  marker is never reported as absent, and lists what the screen does not cover
  with the operation that does.
- VCF genome-build detection also recognises 1000 Genomes/GATK reference
  names (`human_g1k_v37`, `hs37d5`, `Homo_sapiens_assembly19`/`38`) and the
  declared length of chromosome 1. When a VCF names no build and none was
  requested, the parse result carries the typed warning
  `genome_build_assumed:confirm_build_or_reparse_with_genome_build`.
- `variant.resolve` uses the approved Active Genome Index's genome build when
  `genome_build` is omitted, and `defaults_applied` now reports that build for
  every operation whose schema declares the contextual genome-build default
  (previously a hand-kept list of six operations).
- `health_markers.scan_markers` reports
  `genome_build_mismatch_suspected:reparse_source_with_other_genome_build` when
  nothing is read on the index's build but marker alleles sit at the other
  build's coordinates.
- A result dispatched through `genomi.invoke` is presented with the dispatched
  operation's own presenter, so it reads the same as a direct call. Previously
  the dispatcher applied only generic compaction, which cut the ClinVar
  candidate table and other capability results to eight rows.
- `genomi.check_libraries` presents one compact row per library instead of the
  first eight.
- A VCF/gVCF parsed over MCP now exposes its reference blocks once the
  background reference pass finishes. The parse registered the index revision
  taken when variants were ready, and readers kept following that revision, so
  reference-confirmed genotypes never became readable and readiness stayed
  `reference_pending`; the finished build is now registered when the pass
  completes.
- A VCF whose every record is a variant is complete after one pass. It no
  longer reports `variants_ready` and starts a reference pass that has nothing
  to append.
- `genomi.invoke` checks `params` against the dispatched tool's input schema
  before running it. An unknown or missing required parameter returns
  `invalid_params` with `unknown_params`, `missing_required_params`, and
  `accepted_params` (type, enum choices, default), and the envelope's
  `fix_inputs` action lists the missing ones.
- Every tool section in the focused skill documents carries a `**Params**` line
  generated from the tool's input schema by `scripts/build_skill_params.py`; a
  test keeps the documents in step with the schemas.
- Added `variant.fetch_rsid_coordinates`, which returns the chromosome,
  position, and alleles of an rsID in GRCh37 or GRCh38 from the Ensembl
  Variation REST API (new `ensembl-variation` and `ensembl-variation-grch37`
  libraries) together with the ready-to-run genotype read. `variant.resolve`
  names it as the next action when an rsID has no coordinates and the genome
  has no record labelled with it. Only the public rsID is sent.
- A public-only `phenotype.plan_risk_investigation` result carries
  `personal_genome_not_consulted:verify_reported_variant_in_genome_before_personal_interpretation`
  and names the reads that verify a user-reported variant in `next_actions`,
  so a hereditary-disease or cancer-risk answer is not built on an unread
  genotype.
- `health_markers.scan_markers` and `health_markers.list_domains` return
  `clinical_measurements`: the routine lab measurements, with LOINC codes, that
  show whether a marker's effect is being expressed (ferritin and transferrin
  saturation for HFE, Lp(a) for LPA, HbA1c and fasting glucose for TCF7L2,
  alpha-1 antitrypsin for SERPINA1), so a host can relate a genotype to lab
  values the user has shared.
- Direct MCP tool calls get the same parameter check as dispatched ones.
- `variant.resolve`, `variant.gather_gene_context`, and
  `variant.gather_allele_context` report a ClinVar library that is not
  installed (`coverage.libraries` with `state: missing`, an `install_library`
  next action) instead of returning an empty ClinVar section that reads as "no
  record". `variant.gather_allele_context` no longer fails when the selected
  genome has no ClinVar matches artifact yet.
- `variant.resolve` and `variant.fetch_rsid_coordinates` name the tool that
  holds the effect evidence for the variant that was read:
  `health_markers.scan_markers` for a curated marker,
  `gwas.compare_variant_associations` for any other rsID.
- `variant.fetch_rsid_coordinates` returns one position read per placement
  instead of one exact-allele read per alternate allele.
- `genomi.parse_source` states the session read access it granted
  (`active_genome_index_access`), and a complete index reports
  `variants_ready: true`.
- The public-only `phenotype.plan_risk_investigation` plan uses the approved
  genome's build and offers the gene-interval scan only when that genome is a
  variant callset.
- Skill `**Params**` lines mark the parameters Genomi fills from the session.
- The Genomi Dashboard has a Health Markers section built from
  `health_markers.scan_markers`: conditions with an effect allele first, the
  genotype and effect-allele copies per marker, the cited effect and caveats
  for carried markers, the APOE combined genotype, and the lab measurements
  that show whether an effect is being expressed. `panels` accepts
  `health_markers`.
- The dashboard no longer fails when the ClinVar library is not installed:
  the risk panel reports the blocked ClinVar scan and skips the reviews that
  read its matches.
- `gwas.compare_variant_associations` reads the current GWAS Catalog API
  (`/v2/associations?rs_id=`), strongest associations first. The legacy API it
  called has been retired by the GWAS Catalog and answered HTTP 410. Records
  carry `effect.odds_ratio`, `effect.beta`, and `effect.confidence_interval`
  as the catalog reports them.
- `gwas.compare_variant_associations` reads a heavily studied variant for the
  queried phenotype beyond its strongest associations: when a variant has more
  associations than one request returns, its associations for the phenotype's
  catalog traits are read too, and a variant reported without a phenotype match
  was read in full. `variant_summaries` reports `catalog_association_count`
  beside the count read. (rs7412 has 1185 associations; its Alzheimer disease
  ones start past the 300th.)
- A p-value below the float range is reported as its catalog form (`"2e-369"`)
  and ranks by magnitude instead of collapsing to `0.0`.
- A lookup that gathers ClinVar context keeps the evidence from its other
  sources when the ClinVar library is not installed, names the library for
  `hg19`/`GRCh37` builds correctly, and leased `variant.resolve` reads state
  the missing library too.
- The dashboard's Health Markers section reads the genome the dashboard was
  asked for, and a panel whose source fails is reported as that panel's state
  (`panel_states[].error`) while the other panels render.
- `genomi.check_background_job` waits for a running job as long as the
  original call did, so one check usually returns the result and hosts do not
  pace their own polling.
- A variant whose GWAS Catalog read failed is reported as
  `answerability: source_unavailable` with a
  `gwas_catalog_read_failed_for_some_variants:…` warning instead of as an
  unmatched candidate, and a comparison with a failed read and no match is
  `source_unavailable`, not an empty result. Catalog requests allow 60 s.
- GWAS variant records name the catalog's allele as `effect_alleles`, and the
  finding text carries the reported odds ratio or beta, so the direction of the
  effect is read with the allele.
- GWAS trait matching reads the lipoprotein classes on their short form, so
  "LDL cholesterol" is an exact match for the catalog's "low density
  lipoprotein cholesterol levels".
- The dashboard result delivers every panel state.
- Candidate-ranking results are presented with the ranking once, as
  `candidate_matrix`; the repeats (`rankings`, `top_observed`, `evidence_view`)
  are no longer delivered to hosts. A two-variant GWAS comparison drops from
  about 72 KB to under half that.
- A GWAS trait is an `exact_trait_match` only when it names nothing beyond the
  queried phenotype; a narrower trait that merely contains the words (an LDL
  subfraction for "LDL cholesterol") is a `nearby_trait_match`.
- Refreshing the dashboard reuses the local server already serving it
  (`serve.status: already_running`) instead of starting one per render, and a
  panel blocked on a library names the library and its install command in
  `panel_states`.
- `variant.resolve` reports `not_assessed` with
  `rsid_position_not_read:fetch_rsid_coordinates_then_read_the_genome_by_position`
  when an rsID has no coordinates in the installed sources and the genome
  carries no rsID labels, instead of `not_observed_in_consulted_scope`.
- `genomi.describe_context` returns live session state only. The static
  selection, access, and digitization rules it repeated on every call are in
  the root skill, and unset fields are left out.
- ClinPGx reads use the current API host (`api.clinpgx.org`); the former
  `api.pharmgkb.org` host no longer resolves, so every ClinPGx guideline,
  annotation, and label read had been returning `source_unavailable`.
- Reactome pathway reads no longer fail with HTTP 403. Every public-source read
  now goes through shared helpers in `genomi.runtime.http_json` /
  `http_text` that identify the client; the per-capability copies are gone.
- `phenotype.compare_gene_hpo_evidence` and `phenotype.compare_disease_evidence`
  return `requires_library_install` (`blocked_missing_library`) when the HPO
  library is their only evidence source and is not installed, instead of
  `not_observed_in_consulted_scope`. When supplied or stored records carry the
  comparison, the result keeps that evidence and lists the missing library
  with `evidence_library_not_installed:do_not_read_its_missing_records_as_no_record`
  (the same code ClinVar-backed reads now use).
- A candidate comparison with no source records to compare against
  (`phenotype.compare_drug_target_evidence`, the two phenotype comparators)
  reports `source_records_required` / `not_assessed` with
  `source_records_required:supply_or_retrieve_source_records_before_comparing`
  instead of an empty "not observed" ranking.
- Result lists are delivered whole. The presenter cut every list to its first
  eight rows whatever the tool's `limit`, so a 67-gene pathway arrived as eight
  genes and a variant's gnomAD table as eight exome rows; a result's own record
  lists are now bounded by the tool and its `limit`, and only detail lists
  nested inside a record are capped. MCP results are sent as compact JSON, and
  a finished background job's result is no longer compacted a second time.
- `gnomad.fetch_population_frequency` returns one `populations` table of the
  ancestry groups (global first) for exomes and genomes, and counts the
  sex-split and reference-subpopulation rows it stored
  (`rows_in_evidence_storage`) instead of listing all ~300 of them.
- Open Targets reads resolve a trait to the entry that names it. "LDL
  cholesterol" used to resolve to five LDL-subfraction measurements; the
  spelled-out form is now searched as well and each entry is marked
  `exact_trait_match` or `nearby_trait_match`. GWAS Catalog trait resolution
  uses the same rule (its trait search has the same gap), from one shared
  trait-wording module.
- `phenotype.retrieve_disease_drug_targets` ranks Open Targets' current stage
  names. Approved drugs are labelled `APPROVAL`, which Genomi ranked as stage 0
  and dropped under the default Phase 2 minimum, so asthma's targets came back
  without beta agonists or corticosteroids. `limit` (default 25) now keeps the
  most advanced targets with a record behind each, `coverage` counts the rest,
  and an unrecognised `minimum_clinical_stage` is refused.
- `phenotype.retrieve_trait_gene_records` returns each gene once, strongest
  association first (`gene_records`), bounded by `limit`; the gene-keyed copy,
  the comparison copy and the raw source rows are gone (1.6 MB to about 28 KB
  for LDL cholesterol).
- `gwas.compare_gene_associations` reads each candidate gene for the trait
  itself, strongest association first, with the catalog's own count
  (`summary.gene_reads`). It used to read the first 200 unordered associations
  per gene, so PCSK9's best "LDL cholesterol" record was a VLDL trait; it took
  up to 200 s and returned 200 KB. A nearby trait naming a gene only in the
  mapped-gene field no longer outranks the queried trait doing the same, p-values
  below the float range keep their reported form, and each candidate lists its
  ten strongest records with `supporting_evidence_count`.
- `functional_genomics.retrieve_perturbation_records` and
  `compare_gene_perturbation` report `source_access_not_configured`
  (`source_access_not_configured:ask_user_to_configure_source_access`, with the
  setting each source needs) when BioGRID ORCS or DepMap access is not set up,
  instead of `source_unavailable:retry_or_use_alternate_source`. GEO hits and
  perturbation records are delivered once.
- `prs.fetch_score_metadata` returns the score metadata once, with its
  development method and licence terms.
- `pathway.retrieve_members` reads a KEGG pathway's genes from the pathway's own
  entry: one request instead of one per gene (`hsa00010`: 46 s to 2 s). KEGG
  enzyme genes for a compound are named a batch per request. Pathway members and
  cell-type markers state the source, relationship type, and evidence class once
  per result (`source_evidence`); each row keeps its own record id and reference.
- `gwas.compare_gene_associations`, `phenotype.compare_gene_hpo_evidence`, and
  `phenotype.compare_drug_target_evidence` state each candidate once (`ranking`)
  and each record once (`evidence_records`); `decision_evidence` and
  `source_local_ordering` name candidates and record ids instead of repeating
  rows whose records were delivered as `[omitted_nested_value]`.
- `genomi.list_resources` lists every public library (one row each) under
  `resource_groups.public_libraries` and every public source once under
  `source_catalog`; groups are keyed by name. `research.list_sources` states how
  sources are queried and how findings are recorded once per catalog
  (`storage_contract`), with `query_mode` and `public_target_inputs` on each
  source.
- `pharmacogenomics.fetch_clinpgx` and `review_medication` name related genes,
  chemicals, and haplotypes by id, symbol, and name; each record carries
  `last_updated` in place of its curation log; sample follow-up targets are
  delivered once (`sample_follow_up_targets`).
- A GEO query that matches dataset descriptions but no readable table reports
  `source_metadata_only:treat_matches_as_leads_not_evidence`.
- `phenotype.normalize_terms` returns the normalized terms without an evidence
  envelope: it normalizes wording and observes nothing.
- A missing-library result no longer lists local paths, and the MSigDB install
  command shows `--msigdb-gmt <h.all.symbols.gmt>` for the user's own download.
- Results deliver their nested objects. Anything more than four levels deep
  used to arrive as `[omitted_nested_value]`: a variant's genotype source
  record in `variant.resolve`, genotype support and population evidence on
  ClinVar candidates, PharmCAT diplotypes, and the fields a
  `source_records_required` result asks the host to fill in. Detail lists nested
  inside a record are capped at 25 items (was 8) with `omitted_count`.
- `pharmacogenomics.review_medication` shows every matrix row, sample genotype
  match, star-allele marker call, and source record it found; each list was cut
  to eight without a count (a clopidogrel review showed 8 of 24 rows). Rows
  leave out unset fields, and the matrix states `clinical_boundary` once.
  `phenotype.plan_risk_investigation` likewise shows every candidate summary,
  review group, ranking row, and planned source.
- Candidate-gene comparisons place the source's own read facts in
  `source_result` at the top of the result.
- `prs.fetch_score_metadata` lists each sample set's cohorts by short name and
  leaves out fields the catalog left empty.
- A list that stops at `limit` says so. `pathway.retrieve_members`,
  `cell_type.retrieve_markers`, `region.retrieve_features`, and gene
  relationship retrieval add `coverage.truncated`, with the matched count where
  the source reports every match (`matched_member_count`,
  `matched_feature_count`). A GWAS gene ranking row adds `listed_evidence_count`
  when it lists fewer records than `evidence_count` read.
- `pharmacogenomics.review_medication` states each source recommendation as a
  matrix row and a source record, no longer a third time under
  `answer_support`; matrix `traceability` gives the row counts. A review made
  without sample context reports `technical_sample_support.status` as
  `sample_context_not_requested`.
- Result fields holding only a local path are left out instead of presented as
  `[omitted_local_path]`.
- Skill parameter lines state a tool's either-or input requirement, such as a
  drug, drug class, or mechanism for `phenotype.compare_drug_target_evidence`.
- `gwas.compare_gene_associations` puts the catalog's own count of a gene's
  associations for the trait on its ranking row
  (`evidence_discriminators.catalog_association_count`), and
  `coverage.records_examined` counts every record read; it stopped at the 25
  records delivered.
- GWAS `association_limit` declares its range (1 to 500). A larger value is
  refused; it was lowered to 500 without notice.
- `pathway.retrieve_members` reads KEGG global and overview maps (for example
  `hsa01100`, `hsa01200`) from their gene links; their entries list no genes and
  the read reported a clean empty result. A KEGG pathway name now resolves to
  its human pathway, and `map` ids are read as the human pathway of the same
  number. An unknown pathway is reported as not assessed rather than as
  evidence present.
- `gwas.compare_variant_associations` states each candidate's row once, in
  `candidate_matrix`: `top_observed`, the ordering, and `decision_evidence` name
  the candidate and keep only what they add (an LDL comparison of two variants
  went from 230 KB to about a third of that).
- Records from `phenotype.retrieve_disease_drug_targets` verify when passed to
  `phenotype.compare_drug_target_evidence`: a record's verified fields are
  checked against the finding text it states.
- `genomi.list_resources` lists evidence sources by id, title, purpose, and
  operations under `resource_groups.evidence_sources`; `research.list_sources`
  holds each source's full review contract.
- `phenotype.normalize_terms` refuses a request that names no phenotype. A
  missing analytical library reports `coverage_state` `source_unavailable`.
  Lists of names nested in a record are delivered up to 200 items.
- Candidate-gene comparisons name the decision-grade candidate as
  `decision_evidence.decision_grade_candidate`. It shared the name
  `top_observed_candidate` with the top-ranked candidate, so a result could show
  a top candidate and a null one side by side.
- **Polygenic scores you can read.** `prs.calculate_score` places a score among
  1000 Genomes reference samples scored on the same variants and reports an
  ancestry-adjusted z-score and percentile, with the reference sample count, the
  fraction of the score compared, and how far the genome sits from the score's
  development population. `prs.import_reference_genotypes` fetches the reference
  genotypes per score (up to 5,000 variants, resumable). `score_mean` and
  `score_sd` are removed; no absolute risk or clinical category is given.
  Ancestry projection with missing markers is solved on the usable markers, and
  `pca_projection.missing_markers_imputed_to_panel_mean` is now
  `missing_marker_count`.
- **Computational effect predictions for variants no catalogue covers.**
  `variant.fetch_effect_predictions` returns AlphaMissense missense scores,
  LOFTEE loss-of-function confidence and gnomAD gene constraint for up to 50
  variants on GRCh37 or GRCh38, read live from Ensembl VEP and gnomAD. Every
  result names the model, release, published thresholds and the variant types
  each model does not score; a variant outside a model's scope is out of scope,
  never benign. `variant.resolve` points to it for a variant ClinVar holds no
  record of.
- **Rare-variant triage and the ACMG secondary-findings screen.**
  `rare_variants.triage_candidates` ranks a genome's rare ClinVar-recorded
  variants into evidence rows (rarity and source, consequence, ClinVar review
  state, gene constraint, inheritance fit including carrier and possible
  compound heterozygote with phase unknown, optional HPO match).
  `rare_variants.screen_secondary_findings` screens the ACMG SF v3.3 genes with
  per-gene assessability, so an unassessed gene is never reported as clear.
  Variants without a ClinVar record are stated in `coverage` as not assessed.
  Adds the optional `gnomad-gene-constraint` library.
- **Medication reviews state what was not determined for CYP2D6 and the HLA risk
  alleles.** A review names the allele-defining markers that were read and the
  structural and copy-number allele classes an array or VCF-derived index cannot
  show, and states no CYP2D6 metabolizer phenotype from such data. For
  HLA-B\*57:01, \*58:01 and \*15:02 the tag SNP is reported as a cited proxy
  with the populations it was validated in and a requirement for clinical HLA
  typing; an allele with no validated tag is not determined, never negative.
- **Evidence updates: "what changed for me since last time?"**
  `evidence_updates.record_finding_snapshot` saves the ClinVar classifications
  of the variants a genome carries with the ClinVar release they were read from.
  After a library refresh, `evidence_updates.compare_finding_snapshot` reports
  reclassified, newly matched and no-longer-matched variants between the two
  named releases. An unrefreshed library and a missing baseline are their own
  states. ClinVar only for now.
- **Lab results beside your genotype.** `health_markers.relate_measurements`
  takes dated ferritin, transferrin saturation, alpha-1 antitrypsin, Lp(a),
  HbA1c, fasting glucose or LDL cholesterol values and returns each beside the
  HFE, SERPINA1, LPA, TCF7L2 or APOE genotype that bears on it, compared only
  against cited guideline thresholds. Undeclared analytes, units or implausible
  values are refused; unread genotypes and unsupplied measurements are not
  assessed.

# Genomi 0.1.0 Release Notes

Released July 2026.

Genomi 0.1.0 is the first public release. These notes focus on release-specific
changes and upgrade-relevant behavior; see `README.md` for the broader product
overview, source support, privacy model, and setup flow.

## Highlights

- First public package metadata and install/update path for `genomi`.
- Local decode dashboard generation is available for broad first-pass genome
  review.
- Active Genome Index parsing now supports variant-ready gVCF imports with
  background reference-block completion.
- `.genome/1.0` bundle intake is supported alongside the source formats
  described in the README.
- Pharmacogenomic and ClinVar review paths now report clearer evidence state,
  missing-source state, and sample-specific context.
- Run `genomi install` again to update an existing installation.

## Decode Dashboard

- Dashboard panels now distinguish ready, empty, blocked, and unavailable
  states.
- Missing libraries, unavailable sources, or insufficient overlap are shown as
  limitations instead of negative findings.
- Pharmacogenomic findings are ordered by finding severity.
- Journal content is no longer included in the dashboard; the dashboard focuses
  on current evidence panels.
- Dashboard output is staged for local browser viewing.

## Pharmacogenomics And ClinVar

- Medication-response review separates guideline evidence, label evidence,
  association evidence, sample-specific evidence, and missing evidence more
  clearly.
- PharmCAT workflows handle preflight checks, generated artifacts, imported
  results, calls-only TSV files, and VCF header edge cases more reliably.
- ClinVar matching preserves the connection between public assertions and the
  observed allele evidence from the local genome index.
- Missing optional evidence libraries are reported as blocked evidence scope,
  not as absence of findings.

## Genome Indexing

- Source detection is content-based and can handle compressed or archived inputs.
- gVCF parsing becomes usable for variant interpretation before reference-block
  processing is fully complete.
- Consumer-array no-calls and downstream genotype matching have clearer
  behavior.
- VCF export for downstream pharmacogenomic workflows now normalizes metadata
  and invalidates stale export caches.

## Install And Update

Run `genomi install` to update an existing installation. It refreshes
changed libraries. Use `--force` for an unconditional download.

The updater can:

- Refresh the Genomi runtime.
- Install or update selected public reference libraries.
- Repair host-agent skill links.
- Refresh public retrieval indexes.
- Keep older local Active Genome Index records aligned with the current runtime.

Genomi now also follows modern data-directory defaults when available, while
still supporting `GENOMI_HOME` for explicit installs.

## Known Limits

- Genomi is still experimental, and the tool surface may continue to change.
- Some evidence areas require optional public libraries or external tools before
  they can answer.
- External public sources may be temporarily unavailable.
- Missing data, missing libraries, or low overlap are limitations, not negative
  evidence.
- Polygenic, ancestry, nutrigenomic, and common-trait findings should be
  interpreted qualitatively unless a cited source provides a validated number.
