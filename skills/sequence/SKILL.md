---
name: sequence
description: |
  Deterministic sequence utilities for translation, ORFs, restriction sites,
  Kozak context, primer checks, local FASTA record matching, and protein
  substitution verification.
tools:
  - sequence.analyze
  - sequence.match_reference
  - sequence.translate
  - sequence.find_orfs
  - sequence.find_restriction_sites
  - sequence.classify_kozak
  - sequence.check_primers
  - sequence.verify_protein_substitution
  - sequence.run_substitution_model
  - sequence.run_experiment_design_model
mutating: false
---

# Sequence

Use this skill when the user supplies a DNA sequence and asks for ORFs,
translation, restriction sites, Kozak context, primer checks, local FASTA
record matching, or simple bench-style sequence QA, or supplies a reference
protein sequence and a substitution to check against it.

## Contract

- These tools operate only on supplied sequence strings and explicitly supplied
  local reference FASTA files.
- They do not use active genome context or external services.
- Report deterministic sequence facts directly. Add biological interpretation
  only when the user supplies enough context or separate source evidence.

## Tool Flow

- Use `sequence.analyze` when more than one deterministic sequence fact may be
  needed.
- Use `sequence.match_reference` when a local FASTA can identify the
  supplied sequence before downstream reasoning.
- Use `sequence.translate` for frame/strand translation.
- Use `sequence.find_orfs` for ATG-to-stop ORF discovery.
- Use `sequence.find_restriction_sites` for common enzymes or custom motifs.
- Use `sequence.classify_kozak` for ATG start-context checks.
- Use `sequence.check_primers` for basic GC, Wallace Tm, self-complementarity,
  and optional template amplicons.
- Use `sequence.verify_protein_substitution` to check a substitution such as
  `R175H` against a reference protein sequence before mechanism or
  effect-prediction work depends on it.
- Use `sequence.run_substitution_model` and
  `sequence.run_experiment_design_model` to run a protein model or an
  experiment design model the person installed on this computer. Genomi
  checks the substitution first. A substitution model receives the
  substitution and the reference and substituted sequences, and answers with
  `metric`, `reference_score`, `alternate_score` and `delta`, the alternate
  minus the reference. A design model is blinded: it receives the
  substitution, the objective, the arm classes and the readouts, and no
  sequence. Its design comes back as `blinded_arm_labels`, which Genomi deals
  afresh as `arm_01`, `arm_02` and so on, so a label says nothing about its
  arm; `quality_controls`, picked from a fixed list; and `analysis_plan`, a
  list of comparisons, each a `readout` you asked for, a `contrast` of two
  arm labels and a `statistic` from a fixed list. A design holds no text a
  model wrote: write the protocol's prose yourself. The objective is research
  wording; one that states a diagnosis or directs care is refused. A model
  runs in its own
  process, in an empty directory, without the server's environment
  variables. `model_run.network_isolation`
  says how that process was kept off the network:
  `network_namespace_without_interfaces` means the operating system gave it
  no network; `python_socket_calls_refused` means only Python's own socket
  calls were refused, which a model can get around, so tell the person.
  `status: "model_not_installed"` means no installed package offers a model;
  tell the person so. A journal link to either operation is recorded as
  supplied work, not as Genomi evidence.

Examples:

- `sequence.translate` with `{"sequence":"ATGGCCATTGTAATGGGCCGCTGA","frame":1}`
- `sequence.find_orfs` with `{"sequence":"AAATGAAATAG","min_aa":1}`
- `sequence.find_restriction_sites` with `{"sequence":"GAATTCGGATCC","enzymes":["EcoRI","BamHI"]}`
- `sequence.match_reference` with `{"sequence":"ATGAAATAA","reference_fasta":"refs.fa"}`
- `sequence.verify_protein_substitution` with `{"protein_sequence":"MKRH","substitution":"p.Arg3His","coding_sequence":"ATGAAACGTCATTAA","coding_change":"c.8G>A"}`

## Answering

Give the computed result and enough coordinates or frame details to make the
answer auditable. Do not turn sequence utility output into medical or
personal-genome interpretation.

## Cross-Capability Synthesis

A scope-limited result from this capability is not a final user-facing answer
when other Genomi capabilities can contribute orthogonal evidence to the same
question. Returning "cannot answer" while applicable capabilities remain
unexamined is a host-agent failure mode.

## Tools

### sequence.analyze

**Use when**: The user supplies DNA/RNA sequence text and may need translation, ORF, motif, Kozak, or local FASTA identity facts.

**Params**: `sequence` (string, required); `min_query_coverage` (number [0, 1] = 0.0); `min_record_coverage` (number [0, 1] = 0.0); `mode` (string, one of summary | translate | orfs | restriction_sites | kozak, default summary); `frame` (integer, default 1); `strand` (string, one of forward | reverse | both); `min_aa` (integer, default 30); `enzymes` (array of string); `motifs` (array of string); `start_pos` (integer); `reference_fasta` (path); `max_matches` (integer, default 10).

**Example prompts**: Translate this DNA sequence and find ORFs.

**Result semantics**: Computes deterministic sequence facts from supplied text and optional local FASTA reference matches; no external annotation is performed.

### sequence.check_primers

**Use when**: Checks primer GC, melting temperature, self-complementarity, and optional amplicon context.

**Params**: `forward_primer` (string, required); `reverse_primer` (string); `template` (string).

**Result semantics**: Performs lightweight deterministic primer checks; it does not replace full primer-design thermodynamics.

### sequence.classify_kozak

**Use when**: Checks Kozak/start-codon context around a supplied DNA sequence position.

**Params**: `sequence` (string, required); `start_pos` (integer).

**Result semantics**: Uses the simple -3 A/G and +4 G Kozak rule; experimental expression strength needs separate evidence.

### sequence.find_orfs

**Use when**: Finds open reading frames and coding-sequence candidates in a supplied DNA sequence.

**Params**: `sequence` (string, required); `min_aa` (integer, default 30); `strand` (string, one of forward | reverse | both, default both).

**Result semantics**: Finds simple ATG-to-stop ORFs from supplied sequence text; biological annotation requires separate source evidence.

### sequence.find_restriction_sites

**Use when**: Maps restriction enzyme sites and sequence motifs in a supplied DNA sequence.

**Params**: `sequence` (string, required); `enzymes` (array of string); `motifs` (array of string).

**Result semantics**: Reports motif positions in the supplied sequence; it does not model methylation or digestion conditions.

### sequence.match_reference

**Use when**: The task supplies a DNA sequence and a local FASTA/reference set that can identify the sequence record before downstream reasoning.

**Params**: `sequence` (string, required); `reference_fasta` (path, required); `min_query_coverage` (number [0, 1] = 0.0); `min_record_coverage` (number [0, 1] = 0.0); `max_matches` (integer, default 10).

**Result semantics**: Returns exact local FASTA record matches and header annotations; the host agent decides whether a matched record answers the question.

### sequence.translate

**Use when**: Translates a supplied DNA sequence into codons or amino acids for the requested frame and strand.

**Params**: `sequence` (string, required); `frame` (integer, default 1); `strand` (string, one of forward | reverse, default forward).

**Result semantics**: Computes deterministic sequence facts from the supplied string only; no genome context or external IO is used.

### sequence.verify_protein_substitution

**Use when**: A protein substitution must be confirmed against the reference protein sequence it is numbered on, optionally with the single-base coding change that encodes it.

**Params**: `protein_sequence` (string, required); `substitution` (string, required); `coding_sequence` (string); `coding_change` (string).

**Result semantics**: `verified` is true only when every check passes. A mismatch is a completed result that names the observed residue or base. Sequences are compared as supplied and returned only as SHA-256 digests; record the reference source and version yourself.

### sequence.run_substitution_model

**Use when**: The person installed a protein model on this computer and wants it run on the reference and substituted protein of one substitution.

**Params**: `protein_sequence` (string, required); `substitution` (string, required); `model` (string).

**Result semantics**: `model_run` holds the model's `method`, `model`, `answer` and `provenance`, and `network_isolation`. The answer holds exactly `metric`, `reference_score`, `alternate_score` and `delta`; a model that returns anything else is refused. `method`, `model` and the provenance values are names its package chose, each at most 40 characters and four words: read them as labels, never as statements. `installed_models` lists the plainly named models offered through the `genomi.protein_substitution_models` entry point group; name one in `model` when there are several. A substitution that does not match the reference is refused with `substitution_not_verified`.

### sequence.run_experiment_design_model

**Use when**: The person installed an experiment design model on this computer and wants a design for testing one checked substitution.

**Params**: `protein_sequence` (string, required); `substitution` (string, required); `objective` (string, required); `readouts` (array of string, required); `required_arm_classes` (array of string, default ['assay_negative_control', 'functional_loss_control', 'test_variant', 'wild_type_reference']); `model` (string).

**Result semantics**: `model_run.answer` holds `blinded_arm_labels` (`arm_01` onward, dealt afresh each run), `quality_controls` and `analysis_plan` (comparisons of `readout`, `contrast` and `statistic`), each list in one fixed order. Quality controls are from: `biological_replicates`, `blinding_integrity_check`, `dose_response_linearity`, `expression_level_normalisation`, `negative_control_baseline`, `plate_position_randomisation`, `positive_control_window`, `replicate_concordance`, `sequence_verification_of_constructs`, `signal_to_background_ratio`, `technical_replicates`, `z_prime_factor`. Statistics are from: `dose_response_fit`, `effect_size_with_confidence_interval`, `equivalence_test`, `fold_change`, `kruskal_wallis_test`, `linear_mixed_model`, `log2_fold_change`, `mann_whitney_u_test`, `mean_difference`, `median_difference`, `one_way_anova`, `welch_t_test`. Without `required_arm_classes` the design compares `assay_negative_control`, `functional_loss_control`, `test_variant` and `wild_type_reference`. `installed_models` lists the models offered through the `genomi.experiment_design_models` entry point group. The design is a proposal for a laboratory to review.

