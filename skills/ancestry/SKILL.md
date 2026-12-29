---
name: ancestry
description: |
  Use local ancestry reference-panel tools for 1000 Genomes GRCh37/GRCh38 PCA
  projection, marker overlap QC, and qualitative reference-neighbor context.
tools:
  - genomi.check_libraries
  - genomi.describe_context
  - ancestry.list_reference_panels
  - ancestry.build_source_context
  - ancestry.check_sample_overlap
  - ancestry.project_pca
  - ancestry.estimate_population_context
  - active_genome_index.approve_access
  - genomi.parse_source
mutating: true
---

# Ancestry Reference-Panel Context

Use this skill when the user asks about ancestry, population context, PCA
projection, reference-panel similarity, or which public reference samples their
genome is closest to.

## Contract

- This capability is a local reference-panel workflow, not an ethnicity or race
  predictor.
- Private tools require current-session Active Genome Index access approval or a genome source
  path supplied in the current chat.
- Public metadata tools do not read an Active Genome Index.
- Private genotype data stays local. Do not upload sample genotypes to external
  APIs or URLs.
- The MVP supports GRCh38 and GRCh37. If `genome_build` is omitted, the tool
  default is GRCh38 unless an approved Active Genome Index provides another
  build; the returned `defaults_applied` records that default.
- Labels are 1000 Genomes reference-panel labels, not ethnicity, nationality,
  race, tribe, caste, religion, or personal identity.
- Output is qualitative reference-panel similarity in PCA space. Do not produce
  component percentages, admixture proportions, haplogroups, local ancestry,
  ancestry dates, or relative matching.

> **Convention:** See `skills/conventions/context-routing.md`.
> **Convention:** See `skills/conventions/evidence-quality.md`.
> **Convention:** See `skills/_output-rules.md`.

## First Actions

1. Use `ancestry.list_reference_panels` to check whether the matching-build
   1000 Genomes 30x panel is installed and to inspect source URLs and label
   definitions.
2. Use `ancestry.build_source_context` when the user asks what the panel means
   or when you need explicit label and method boundaries before answering.
3. For sample-specific questions, use `genomi.describe_context` only
   when the chat asks about current Active Genome Index context or already mentioned a
   genome source. If the user supplied a genome source path, that is approval to read
   it for this session.
4. Use `ancestry.estimate_population_context` as the default sample-specific
   entry point. It runs overlap QC and PCA projection when enough markers are
   usable.
5. Use `ancestry.check_sample_overlap` when you only need QC readiness, and
   `ancestry.project_pca` when the host agent needs raw PCA coordinates and
   nearest reference-neighbor distances.

## Library Handling

The required optional library is build-specific:
`ancestry-1000g-30x-grch38` for GRCh38 samples and
`ancestry-1000g-30x-grch37` for GRCh37 samples. If a private ancestry tool
returns `requires_library_install`, explain that the compact local panel is
needed for marker overlap and PCA projection, then ask before installing with
the returned `ask_user.install_command` or `missing_library.install_command`.
For example:

```bash
genomi install --libraries ancestry-1000g-30x-grch38
genomi install --libraries ancestry-1000g-30x-grch38,liftover-chains,ancestry-1000g-30x-grch37
```

`invalid_reference_panel` means the installed files failed validation.
After approval use the returned repair command with `--force`.
`reference_scale_unavailable` means a lifted panel lacks the original PCA
scale. With the GRCh38 panel and chains installed, request approval to
rebuild it locally with `genomi install --libraries ancestry-1000g-30x-grch37`.
Retry the overlap and projection checks after repair.

Do not treat a missing panel as evidence about the sample.

## Interpretation Rules

- Report marker overlap, projection readiness, marker-overlap quality, nearest reference
  group labels, and the method boundary.
- Marker overlap is the fraction of the original PCA panel with usable
  diploid sample dosages. Markers lost during coordinate conversion count
  as missing. Even at high overlap, projection requires enough independent
  marker information to recover every component.
- Read `sample_qc.thresholds` for the active projection and grading cutoffs.
  An allowed projection carries the approved index ID, build and cutoffs
  in the `params` of its `ancestry.project_pca` action. A direct request
  accepts one selector, `agi_id` or `agi_path`. Without either, it uses
  the current selection.
  Defaults require 20% usable overlap for projection. Moderate and high
  overlap begin at 50% and 80%. Low overlap supports neighbor context only.
- Use wording like: "The sample projects closest to the EUR reference cluster
  in this panel."
- Do not say "predict ethnicity", "determine origin", or imply personal
  identity from a reference-panel label.

## User-Facing Answer Shape

If an Active Genome Index was projected, give the qualitative reference-panel
similarity, marker-overlap quality, and limitations. If the tool only returned public
metadata, answer directly without an Active Genome Index status disclaimer.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### ancestry.build_source_context

**Use when**: The user asks what the ancestry panel means, where labels come from, or why output is reference similarity rather than identity.

**Params**: none.

**Not for**: Reading or projecting a user's genome; use ancestry.estimate_population_context after approval.

**Example prompts**: Explain the source and limitations of the ancestry panel.

**Result semantics**: Public metadata only; no Active Genome Index is read.

### ancestry.check_sample_overlap

**Use when**: The agent needs to know if a selected sample has enough overlap with the installed ancestry reference panel before projection.

**Params**: `min_ancestry_overlap` (number [0.2, 1.0] = 0.2); `moderate_ancestry_overlap` (number [0.2, 1.0] = 0.5); `high_ancestry_overlap` (number [0.2, 1.0] = 0.8); `agi_id` (string, session); `agi_path` (path, session); `genome_build` (string, default GRCh38, session).

**Not for**: Public panel metadata; use ancestry.list_reference_panels. Ethnicity or origin prediction; ancestry tools provide reference-panel similarity only.

**Example prompts**: Does my Active Genome Index have enough overlap with the ancestry panel?

**Result semantics**: Reports usable marker count and projection readiness. It must not be interpreted as ethnicity, nationality, race, tribe, caste, religion, or identity.

### ancestry.estimate_population_context

**Use when**: The user asks for ancestry or population context from their genome and has approved Active Genome Index use in this session.

**Params**: `min_ancestry_overlap` (number [0.2, 1.0] = 0.2); `moderate_ancestry_overlap` (number [0.2, 1.0] = 0.5); `high_ancestry_overlap` (number [0.2, 1.0] = 0.8); `agi_id` (string, session); `agi_path` (path, session); `genome_build` (string, default GRCh38, session); `nearest_reference_count` (integer, default 10).

**Not for**: Ethnicity prediction, determining origin, component percentages, haplogroups, local ancestry, or relative matching.

**Example prompts**: What 1000 Genomes reference cluster is my Active Genome Index closest to?

**Result semantics**: The interpretation is qualitative reference-panel similarity only and must never be phrased as ethnicity, nationality, race, tribe, caste, religion, or personal identity.

### ancestry.list_reference_panels

**Use when**: The user asks what ancestry reference panels are available, whether the 1000 Genomes panel is installed, or what source data and labels are used.

**Params**: none.

**Why necessary**: Public panel metadata can be inspected without Active Genome Index access approval and tells agents whether private projection tools are answerable.

**Not for**: Projecting or interpreting a user's genome; use ancestry.estimate_population_context after Active Genome Index access approval.

**Example prompts**: What ancestry reference panel does Genomi have installed?

**Result semantics**: Returns public reference-panel metadata and install status only; it does not read Active Genome Index.

### ancestry.project_pca

**Use when**: The user or host agent needs PCA coordinates and nearest reference neighbors after scoped Active Genome Index access is approved.

**Params**: `min_ancestry_overlap` (number [0.2, 1.0] = 0.2); `moderate_ancestry_overlap` (number [0.2, 1.0] = 0.5); `high_ancestry_overlap` (number [0.2, 1.0] = 0.8); `agi_id` (string, session); `agi_path` (path, session); `genome_build` (string, default GRCh38, session); `nearest_reference_count` (integer, default 10).

**Not for**: Haplogroups, local ancestry, relative matching, component proportions, or identity/origin prediction.

**Example prompts**: Project my genome into the matching-build 1000 Genomes PCA panel.

**Result semantics**: Returns PCA coordinates and reference-neighbor distances only; labels are reference-panel labels, not personal identity labels.

