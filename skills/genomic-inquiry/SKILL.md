---
name: genomic-inquiry
description: |
  Default entry for natural-language DNA questions. The host agent resolves
  intent, reads focused skills, calls narrow evidence tools, and adapts after
  inspecting tool output.
tools:
  - genomi.describe_context
mutating: false
---

# Genomic Inquiry

Use public evidence for general questions. For personal research check the
current selection and access with `genomi.describe_context`. After approval,
let tools resolve the genome, build and libraries from context. See
`skills/conventions/context-routing.md` for multiple genomes and
`skills/conventions/evidence-quality.md` for clinical evidence.

## Personal research

For “what matters in this genome?” read `skills/health-markers/SKILL.md` and
invoke `health_markers.review_genome` with empty params. Review established
marker effects, unresolved calls and ClinVar groups separately. Include
supported common-trait observations in the first answer even when the same
allele has conflicting clinical assertions. Explain the coverage, limits
and practical significance of each material finding. Name consequential
untested areas and the evidence needed to resolve them.

Choose follow-ups from the evidence already returned for this snapshot.

Use `research.record` with `scope=private` for personal notes. In a registered
store these notes follow the approved genome across revisions. Verify the
current sample evidence separately. Two genomes can use the same database.
A named profile omits older private notes that have no recorded owner. Keep
such notes local and establish who they belong to before recording them again.
Use `scope=shared` only for reusable findings.

| Evidence needed | Focused skill and operation |
| --- | --- |
| One marker domain or dated labs | health-markers · `health_markers.scan_markers` or `health_markers.relate_measurements` |
| Additional ClinVar rows | clinvar · `clinvar.scan_candidates` filtered by the returned evidence group |
| Rarity, inheritance or secondary findings | rare-variants · `rare_variants.triage_candidates` or `rare_variants.screen_secondary_findings` |
| Reported hereditary variant | variant-evidence · resolve the exact allele, then active-genome-index · `active_genome_index.classify_genotype_support`. Keep self-report separate from observed genotype. |
| Cancer or carrier review | rare-disease-cancer · `phenotype.plan_risk_investigation`. Anchor personal interpretation to observed support and recommend clinical confirmation. |
| Medication response | pharmacogenomics · `pharmacogenomics.review_medication`. Use observed calls and identify unresolved genes. |
| Polygenic context | prs · `prs.search_scores`, then assess overlap and calibration for a relevant score |
| Changes since an earlier snapshot | evidence-updates · `evidence_updates.compare_finding_snapshot` after approval |

## Specific Questions

- Personal rsID question with an Active Genome Index: use `variant.resolve` first.
- Personal exact allele question: use `active_genome_index.classify_genotype_support` and
  `variant.gather_allele_context` when allele support and source context are needed.
- Gene-level sample question: use `variant.gather_gene_context` and only make
  sample-specific statements for observed/sample-supported variants.
- Absence/reference claims require `active_genome_index.classify_region_callability`.
- Public variant/gene question with public-only context: use `research.list_sources`,
  `research.build_target_packet`, focused source review, and `research.record` when
  useful.
- Candidate genes: use the source-specific tool when the source family is clear:
  `phenotype.compare_gene_hpo_evidence` for HPO or single-subject phenotype
  matching, `gwas.compare_gene_associations` for explicit GWAS Catalog
  reported_gene/mapped_gene/source gene-field evidence,
  and `phenotype.compare_drug_target_evidence` for drug-target or mechanism evidence.
  `phenotype.retrieve_trait_gene_records` retrieves trait-to-gene records from integrated
  public sources and can be filtered by candidate genes. If several source
  families could answer the question, call the relevant source-specific tools
  separately and keep their evidence priors separate in the answer. GWAS
  Catalog mapped genes are not causal-gene assignments, and
  `association_only_not_causal` records cannot be the final support for a
  causal-gene answer.
- Analytical grounding: use `pathway.retrieve_members` for Reactome, KEGG, or
  Hallmark pathway member genes; `cell_type.retrieve_markers` for HPA,
  CellMarker, PanglaoDB, or ENCODE marker sources; and
  `region.retrieve_features` for local GENCODE/ENCODE interval overlaps.
- GWAS phenotype plus candidate rsIDs: load the GWAS Catalog skill, call
  `gwas.compare_variant_associations`, then select additional operations from the returned
  evidence. Variant lookup, ClinVar, Mendelian, sample, same-gene, or pathway
  context is follow-up context to report beside the population-trait GWAS
  Catalog rsID ranking.
- Functional-genomics perturbation context plus candidate genes: load the
  functional genomics skill, call
  `functional_genomics.compare_gene_perturbation` for the normal native-retrieve,
  verify, and compare flow, and answer from verified perturbation-source evidence
  rather than generic co-mention.

## Tools

### phenotype.retrieve_trait_gene_records

**Use when**: Retrieves trait-to-gene records from Open Targets target-disease associations and disease clinical drug candidate records. The genes array is an optional filter, not the scope of the capability.

**Params**: `trait` (string, required); `min_trait_tokens` (integer [1, 100] = 2); `nearby_trait_limit` (integer [0, 10] = 5); `min_trait_target_depth` (integer [1, 500] = 100); `trait_query_limit` (integer [1, 8] = 8); `genes` (array of string); `opentargets_api_url` (string, default https://api.platform.opentargets.org/api/v4/graphql); `limit` (integer, default 25); `semantic_context` (object); `minimum_clinical_stage` (string, one of APPROVAL | APPROVED | PREAPPROVAL | PHASE_4 | PHASE_3 | PHASE_2_3 | PHASE_2 | PHASE_1_2 | PHASE_1 | EARLY_PHASE_1 | IND | PRECLINICAL, default PHASE_2).

**Result semantics**: Returns native retrieved source records grouped by gene and evidence regime; it does not return a recommended answer. Association-only records are labelled as association_only_not_causal. A clean empty result means the declared sources had no matching trait-to-gene records for the input trait and optional gene filter.

## Resuming a review

Keep the profile, genome build and requested evidence store with the
follow-up. Supply any missing inputs before submitting it. A saved
profile identifies whose evidence to read. A write uses the revision
and source release current when it runs. Check both before saving.
