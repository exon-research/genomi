"""Run a protein model the person installed on this machine.

Genomi ships no models. An installed Python package offers one through an
entry point. A substitution model receives the checked substitution and the
two sequences, and answers with a metric, the two scores and their difference.
A design model is blinded: it receives the substitution, the objective, the
arm classes and the readouts, never a sequence, and answers with blinded arm
labels, quality controls and the comparisons to make. Every name in a design
comes from the request or from the lists below, and Genomi relabels the arms
itself, so a design holds no text a model wrote. A model
runs in its own process, in an empty directory, without the server's
environment variables, and Genomi reports how that process was kept off the
network. An answer is never genome evidence.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from typing import Any

from ..journal.journal import first_clinical_statement
from .protein_substitution import _normalize_protein, verify_protein_substitution

SUBSTITUTION_MODELS = "genomi.protein_substitution_models"
EXPERIMENT_DESIGN_MODELS = "genomi.experiment_design_models"
MODEL_TIMEOUT_SECONDS = 900
MAX_DESIGN_ITEMS = 12
MAX_OBJECTIVE_CHARACTERS = 500
MAX_DESIGN_STEPS = 20
# The arms a blinded functional experiment on one substitution compares.
DEFAULT_ARM_CLASSES = ("assay_negative_control", "functional_loss_control", "test_variant", "wild_type_reference")
MAX_ANSWER_BYTES = 262_144

_RESULT_KEYS = {"method", "model", "answer", "provenance"}
_PROVENANCE_KEYS = {"execution_location", "network_access", "source_label", "source_version", "source_record_id"}
# A model names things with identifiers. Sentences are not part of an answer.
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,39}")
# An identifier names one thing. More words than this in one would be a phrase.
_MOST_WORDS_IN_AN_IDENTIFIER = 4
_WORD = re.compile(r"[A-Za-z]{3,}")
_WORD_BREAKS = re.compile(r"[._/\-]+|(?<=[a-z])(?=[A-Z])")
# The name a package gives its model's entry point.
_ENTRY_POINT_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,39}")
_NETWORK_ISOLATIONS = ("network_namespace_without_interfaces", "python_socket_calls_refused")
# An arm class or a readout the host names.
_DESIGN_NAME = re.compile(r"[a-z][a-z0-9_]{0,99}")
# The metric a substitution model names.
_MODEL_NAME = re.compile(r"[a-z][a-z0-9_]{0,39}")
# What a design may ask for. A design model picks from these and writes no name of its own.
QUALITY_CONTROLS = (
    "biological_replicates", "blinding_integrity_check", "dose_response_linearity", "expression_level_normalisation",
    "negative_control_baseline", "plate_position_randomisation", "positive_control_window", "replicate_concordance",
    "sequence_verification_of_constructs", "signal_to_background_ratio", "technical_replicates", "z_prime_factor",
)
STATISTICS = (
    "dose_response_fit", "effect_size_with_confidence_interval", "equivalence_test", "fold_change", "kruskal_wallis_test",
    "linear_mixed_model", "log2_fold_change", "mann_whitney_u_test", "mean_difference", "median_difference",
    "one_way_anova", "welch_t_test",
)
_BLINDED_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_SCORE_KEYS = ("reference_score", "alternate_score", "delta")
_LARGEST_SCORE = 1e300
_DESIGN_KEYS = {"blinded_arm_labels", "quality_controls", "analysis_plan"}
_STEP_KEYS = {"readout", "contrast", "statistic"}
# What the model's process keeps of the server's environment.
_KEPT_ENVIRONMENT = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "XDG_CACHE_HOME", "CUDA_VISIBLE_DEVICES")

# The model's process. Before the model is imported it leaves the network: on Linux it
# moves to a network namespace with no interfaces, and everywhere it refuses Python socket
# calls. It tells Genomi which of the two happened on a channel it then closes.
_RUNNER = """
import json, os, socket, sys
from importlib import metadata

def leave_network():
    try:
        uid, gid = os.getuid(), os.getgid()
        os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except (AttributeError, OSError):
        return "python_socket_calls_refused"
    try:
        with open("/proc/self/setgroups", "w") as handle:
            handle.write("deny")
        with open("/proc/self/uid_map", "w") as handle:
            handle.write(f"{uid} {uid} 1")
        with open("/proc/self/gid_map", "w") as handle:
            handle.write(f"{gid} {gid} 1")
    except OSError:
        pass
    return "network_namespace_without_interfaces"

def refuse(*args, **kwargs):
    raise OSError("network access is disabled for installed models")

group, name, channel, answer_file = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
os.write(channel, leave_network().encode())
os.close(channel)
for attribute in ("connect", "connect_ex", "sendto", "sendmsg", "bind"):
    setattr(socket.socket, attribute, refuse)
socket.create_connection = socket.getaddrinfo = socket.gethostbyname = socket.gethostbyname_ex = refuse
sys.path.extend(path for path in json.loads(sys.argv[5]) if path not in sys.path)
request = json.load(sys.stdin)
model, = [entry for entry in metadata.entry_points(group=group) if entry.name == name]
answer = json.dumps(dict(model.load()(request)), allow_nan=False)
with open(answer_file, "w", encoding="utf-8") as handle:
    handle.write(answer)
"""


class ModelRunRefused(ValueError):
    """The model, its request or its answer does not meet the contract."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def run_substitution_model(
    *, protein_sequence: str, substitution: str, model: str | None = None
) -> dict[str, Any]:
    """Compare the reference and substituted protein with an installed model."""
    return _run(SUBSTITUTION_MODELS, model, protein_sequence, substitution, "run_substitution_model", None)


def run_experiment_design_model(
    *,
    protein_sequence: str,
    substitution: str,
    objective: str,
    readouts: list[str],
    required_arm_classes: list[str] | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Ask an installed model for a blinded experiment design around one checked substitution."""
    stated = _text(objective, "objective")
    if len(stated) > MAX_OBJECTIVE_CHARACTERS:
        raise ModelRunRefused("invalid_params", f"objective holds at most {MAX_OBJECTIVE_CHARACTERS} characters.")
    _refuse_clinical_wording(stated, "objective")
    design = {
        "objective": stated,
        "required_arm_classes": _names(
            list(DEFAULT_ARM_CLASSES) if required_arm_classes is None else required_arm_classes, "required_arm_classes"
        ),
        "readouts": _names(readouts, "readouts"),
    }
    return _run(EXPERIMENT_DESIGN_MODELS, model, protein_sequence, substitution, "run_experiment_design_model", design)


def _run(
    group: str, model: str | None, protein_sequence: str, substitution: str, operation: str,
    design: dict[str, Any] | None,
) -> dict[str, Any]:
    checked = verify_protein_substitution(protein_sequence=protein_sequence, substitution=substitution)
    verification = checked["verification"]
    if not checked["verified"] or "alternate_sequence_sha256" not in verification:
        raise ModelRunRefused(
            "substitution_not_verified",
            "The substitution must replace the reference residue at that position with another residue.",
        )
    # A model whose entry point is not a plain name is not offered: its name would reach the host as text.
    offered = [entry.name for entry in metadata.entry_points(group=group) if _is_entry_point_name(entry.name)]
    installed = sorted(set(offered))
    result: dict[str, Any] = {
        "operation": operation,
        "query": {**checked["query"], **(design or {})},
        "verification": verification,
        "model_entry_point_group": group,
        "installed_models": installed,
    }
    if not installed:
        return {**result, "status": "model_not_installed"}
    if not model and len(installed) > 1:
        raise ModelRunRefused("model_required", "Several models are installed. Name one in model.")
    selected = model or installed[0]
    if selected not in installed:
        raise ModelRunRefused("model_not_found", f"No installed model is named {selected}.")
    if offered.count(selected) > 1:
        raise ModelRunRefused("model_name_not_unique", f"More than one installed package offers a model named {selected}.")

    request: dict[str, Any] = {"substitution": checked["query"]["substitution"]}
    if design is None:
        protein = _normalize_protein(protein_sequence)
        position = verification["position"]
        request["reference_sequence"] = protein
        request["alternate_sequence"] = protein[: position - 1] + verification["alternate_residue"] + protein[position:]
    else:
        request.update(design, quality_control_names=list(QUALITY_CONTROLS), statistic_names=list(STATISTICS))
    request.update(required_execution_location="local", required_network_access="disabled")
    run = _answer(group, selected, request)
    if design is None:
        _check_scores(run["answer"])
    else:
        _check_design(run["answer"], design["required_arm_classes"], design["readouts"])
    return {**result, "status": "completed", "model_run": {"model_entry_point": selected, **run}}


def _answer(group: str, name: str, request: dict[str, Any]) -> dict[str, Any]:
    """Run the model in its own process and return its checked answer with how it was isolated."""
    server_directory = Path.cwd().resolve()
    import_paths = [path for path in sys.path if path and Path(path).resolve() != server_directory]
    with tempfile.TemporaryDirectory(prefix="genomi-model-") as directory:
        answer_file = Path(directory) / "answer.json"
        channel_read, channel_write = os.pipe()
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", "-c", _RUNNER, group, name, str(channel_write), str(answer_file),
                 json.dumps(import_paths)],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=directory,
                env={key: os.environ[key] for key in _KEPT_ENVIRONMENT if key in os.environ},
                pass_fds=(channel_write,),
                start_new_session=True,
                text=True,
            )
        finally:
            os.close(channel_write)
        try:
            process.communicate(json.dumps(request), timeout=MODEL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired as exc:
            raise ModelRunRefused("model_run_failed", "The installed model did not finish in time.") from exc
        finally:
            _stop(process)
            with os.fdopen(channel_read) as channel:
                network_isolation = channel.read(64)
        if process.returncode != 0 or not answer_file.is_file():
            raise ModelRunRefused("model_run_failed", "The installed model stopped with an error.")
        if answer_file.stat().st_size > MAX_ANSWER_BYTES:
            raise ModelRunRefused("model_answer_invalid", f"An installed model answers in at most {MAX_ANSWER_BYTES} bytes.")
        try:
            answer = json.loads(answer_file.read_text(encoding="utf-8"), parse_constant=_not_finite)
        except (ValueError, RecursionError) as exc:
            raise ModelRunRefused("model_answer_invalid", "The installed model did not return JSON.") from exc
    if network_isolation not in _NETWORK_ISOLATIONS:
        # Only the runner writes on that channel. Anything else there came from code that ran before it.
        raise ModelRunRefused("model_run_failed", "The installed model's process did not report how it left the network.")
    provenance = answer.get("provenance") if isinstance(answer, dict) else None
    if not isinstance(answer, dict) or set(answer) != _RESULT_KEYS or not isinstance(provenance, dict) \
            or set(provenance) != _PROVENANCE_KEYS \
            or not all(_is_identifier(answer[key]) for key in ("method", "model")) \
            or not all(_is_identifier(value) for value in provenance.values()) \
            or not isinstance(answer["answer"], dict):
        raise ModelRunRefused(
            "model_answer_invalid",
            "An installed model returns exactly method, model, answer and provenance. method, model and the "
            "provenance values execution_location, network_access, source_label, source_version and "
            "source_record_id are identifiers of at most 40 characters and four words. answer is an object.",
        )
    named = " ".join(
        _WORD_BREAKS.sub(" ", value) for value in (answer["method"], answer["model"], *provenance.values())
    )
    if first_clinical_statement(named, sourced=False) is not None:
        raise ModelRunRefused("model_answer_invalid", "The names an installed model returns state nothing about a person.")
    if provenance["execution_location"] != "local" or provenance["network_access"] != "disabled":
        raise ModelRunRefused(
            "model_did_not_run_locally", "An installed model must attest local execution without network access."
        )
    return {"network_isolation": network_isolation, **answer}


def _check_scores(answer: dict[str, Any]) -> None:
    """A substitution model names its metric and scores both proteins; the difference is the alternate minus the reference."""
    scores = [answer.get(key) for key in _SCORE_KEYS]
    if set(answer) != {"metric", *_SCORE_KEYS} or not _is_model_name(answer["metric"]) or not all(
        # A score is a number a float holds exactly: a longer whole number could spell something.
        isinstance(score, (int, float)) and not isinstance(score, bool) and abs(score) <= _LARGEST_SCORE
        and float(score) == score for score in scores
    ):
        raise ModelRunRefused(
            "model_answer_invalid",
            "A substitution model answers with exactly metric, a lower-case name of at most 40 characters, and the "
            "numbers reference_score, alternate_score and delta.",
        )
    reference, alternate, delta = (float(score) for score in scores)
    if not math.isclose(delta, alternate - reference, rel_tol=1e-7, abs_tol=1e-7):
        raise ModelRunRefused("model_answer_invalid", "delta is alternate_score minus reference_score.")
    answer.update(reference_score=reference, alternate_score=alternate, delta=delta)


def _check_design(answer: dict[str, Any], arm_classes: list[str], readouts: list[str]) -> None:
    """A design labels its arms, picks its controls and lists the comparisons to make.

    Genomi gives the arms new labels in a random order, so a label says nothing about its arm, and puts
    each list in one fixed order, so the order of a model's answer carries nothing.
    """
    labels = answer.get("blinded_arm_labels")
    if set(answer) != _DESIGN_KEYS or not isinstance(labels, list) or not len(arm_classes) <= len(labels) <= MAX_DESIGN_ITEMS \
            or not all(isinstance(label, str) and _BLINDED_LABEL.fullmatch(label) for label in labels) \
            or len(set(labels)) != len(labels):
        raise ModelRunRefused(
            "model_answer_invalid",
            "A design model answers with exactly blinded_arm_labels, quality_controls and analysis_plan. "
            f"blinded_arm_labels holds one distinct label for each arm, at most {MAX_DESIGN_ITEMS}.",
        )
    controls, steps = answer["quality_controls"], answer["analysis_plan"]
    if not isinstance(controls, list) or not controls or not all(isinstance(control, str) for control in controls) \
            or not set(controls) <= set(QUALITY_CONTROLS) or len(set(controls)) != len(controls):
        raise ModelRunRefused(
            "model_answer_invalid", "quality_controls holds distinct names from: " + ", ".join(QUALITY_CONTROLS) + ".",
        )
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_DESIGN_STEPS or not all(
        isinstance(step, dict) and set(step) == _STEP_KEYS
        and isinstance(step["readout"], str) and step["readout"] in readouts
        and isinstance(step["statistic"], str) and step["statistic"] in STATISTICS
        and isinstance(step["contrast"], list) and len(step["contrast"]) == 2
        and all(isinstance(arm, str) and arm in labels for arm in step["contrast"])
        and step["contrast"][0] != step["contrast"][1]
        for step in steps
    ):
        raise ModelRunRefused(
            "model_answer_invalid",
            f"analysis_plan holds 1 to {MAX_DESIGN_STEPS} comparisons. Each is exactly readout, one of the readouts "
            "asked for; contrast, two of the blinded arm labels; and statistic, one of: " + ", ".join(STATISTICS) + ".",
        )
    order = list(labels)
    secrets.SystemRandom().shuffle(order)
    relabelled = {label: f"arm_{number:02d}" for number, label in enumerate(order, start=1)}
    plan = {
        (step["readout"], tuple(sorted(relabelled[arm] for arm in step["contrast"])), step["statistic"]) for step in steps
    }
    answer["blinded_arm_labels"] = sorted(relabelled.values())
    answer["quality_controls"] = sorted(controls)
    answer["analysis_plan"] = [
        {"readout": readout, "contrast": list(contrast), "statistic": statistic} for readout, contrast, statistic in sorted(plan)
    ]


def _refuse_clinical_wording(text: str, name: str) -> None:
    """A design is research: it states no diagnosis and directs no care."""
    if first_clinical_statement(text, sourced=False) is not None:
        raise ModelRunRefused(
            "diagnosis_or_treatment_directive", f"{name} states a diagnosis, directs care or gives a variant verdict."
        )


def _stop(process: subprocess.Popen[str]) -> None:
    """End the model's process and anything it started."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def _not_finite(constant: str) -> float:
    raise ValueError(constant)


def _is_identifier(value: object) -> bool:
    return (
        isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None
        and len(_WORD.findall(_WORD_BREAKS.sub(" ", value))) <= _MOST_WORDS_IN_AN_IDENTIFIER
    )


def _is_entry_point_name(value: object) -> bool:
    return isinstance(value, str) and _ENTRY_POINT_NAME.fullmatch(value) is not None and _is_identifier(value)


def _is_model_name(value: object) -> bool:
    return isinstance(value, str) and _MODEL_NAME.fullmatch(value) is not None


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelRunRefused("invalid_params", f"{name} is required.")
    return value.strip()


def _names(value: object, name: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > MAX_DESIGN_ITEMS or not all(
        isinstance(item, str) and _DESIGN_NAME.fullmatch(item) for item in value
    ) or len(set(value)) != len(value):
        raise ModelRunRefused(
            "invalid_params",
            f"{name} lists 1 to {MAX_DESIGN_ITEMS} distinct names in lower case with underscores, such as test_variant.",
        )
    return list(value)
