"""Run a protein model the person installed on this machine.

Genomi ships no models. An installed Python package offers one through an
entry point. The model receives the checked substitution, the two sequences
and, for a design, the stated objective, arm classes and readouts. It runs in
its own process, in an empty directory, without the server's environment
variables, and Genomi reports how that process was kept off the network. The
answer is numbers and identifiers only, and is never genome evidence.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path
from typing import Any

from .protein_substitution import _normalize_protein, verify_protein_substitution

SUBSTITUTION_MODELS = "genomi.protein_substitution_models"
EXPERIMENT_DESIGN_MODELS = "genomi.experiment_design_models"
MODEL_TIMEOUT_SECONDS = 900
MAX_DESIGN_ITEMS = 12
MAX_ANSWER_BYTES = 262_144
MAX_ANSWER_DEPTH = 8

_RESULT_KEYS = {"method", "model", "answer", "provenance"}
_PROVENANCE_KEYS = {"execution_location", "network_access", "source_label", "source_version", "source_record_id"}
# A model names things with identifiers. Sentences are not part of an answer.
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,119}")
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
    return _run(SUBSTITUTION_MODELS, model, protein_sequence, substitution, "run_substitution_model", {})


def run_experiment_design_model(
    *,
    protein_sequence: str,
    substitution: str,
    objective: str,
    required_arm_classes: list[str],
    readouts: list[str],
    model: str | None = None,
) -> dict[str, Any]:
    """Ask an installed model for an experiment design around one checked substitution."""
    design = {
        "objective": _text(objective, "objective"),
        "required_arm_classes": _texts(required_arm_classes, "required_arm_classes"),
        "readouts": _texts(readouts, "readouts"),
    }
    return _run(EXPERIMENT_DESIGN_MODELS, model, protein_sequence, substitution, "run_experiment_design_model", design)


def _run(
    group: str, model: str | None, protein_sequence: str, substitution: str, operation: str, extra: dict[str, Any]
) -> dict[str, Any]:
    checked = verify_protein_substitution(protein_sequence=protein_sequence, substitution=substitution)
    verification = checked["verification"]
    if not checked["verified"] or "alternate_sequence_sha256" not in verification:
        raise ModelRunRefused(
            "substitution_not_verified",
            "The substitution must replace the reference residue at that position with another residue.",
        )
    offered = [entry.name for entry in metadata.entry_points(group=group)]
    installed = sorted(set(offered))
    result: dict[str, Any] = {
        "operation": operation,
        "query": {**checked["query"], **extra},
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

    protein = _normalize_protein(protein_sequence)
    position = verification["position"]
    request = {
        "substitution": checked["query"]["substitution"],
        "reference_sequence": protein,
        "alternate_sequence": protein[: position - 1] + verification["alternate_residue"] + protein[position:],
        **extra,
        "required_execution_location": "local",
        "required_network_access": "disabled",
    }
    return {**result, "status": "completed", "model_run": {"model_entry_point": selected, **_answer(group, selected, request)}}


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
    provenance = answer.get("provenance") if isinstance(answer, dict) else None
    if not isinstance(answer, dict) or set(answer) != _RESULT_KEYS or not isinstance(provenance, dict) \
            or set(provenance) != _PROVENANCE_KEYS \
            or not all(_is_identifier(answer[key]) for key in ("method", "model")) \
            or not all(_is_identifier(value) for value in provenance.values()) \
            or not _is_answer_value(answer["answer"], MAX_ANSWER_DEPTH):
        raise ModelRunRefused(
            "model_answer_invalid",
            "An installed model returns exactly method, model, answer and provenance. method, model and the "
            "provenance values execution_location, network_access, source_label, source_version and "
            "source_record_id are identifiers. answer holds numbers, booleans and identifiers.",
        )
    if provenance["execution_location"] != "local" or provenance["network_access"] != "disabled":
        raise ModelRunRefused(
            "model_did_not_run_locally", "An installed model must attest local execution without network access."
        )
    return {"network_isolation": network_isolation, **answer}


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
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


def _is_answer_value(value: object, depth: int) -> bool:
    if value is None or isinstance(value, (bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, str):
        return _is_identifier(value)
    if depth == 0:
        return False
    if isinstance(value, list):
        return all(_is_answer_value(item, depth - 1) for item in value)
    return isinstance(value, dict) and all(
        _is_identifier(key) and _is_answer_value(item, depth - 1) for key, item in value.items()
    )


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ModelRunRefused("invalid_params", f"{name} is required.")
    return value.strip()


def _texts(value: object, name: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > MAX_DESIGN_ITEMS:
        raise ModelRunRefused("invalid_params", f"{name} lists 1 to {MAX_DESIGN_ITEMS} items.")
    return [_text(item, name) for item in value]
