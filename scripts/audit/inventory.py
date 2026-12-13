"""Emit a non-personal manifest of installed code contracts, without probing libraries."""

import csv
import json
import os
from pathlib import Path
from unittest.mock import patch

from genomi.operations import (
    EVIDENCE_PRODUCING_OPERATIONS,
    OPERATIONS,
    operation_discovery_payload,
)
from genomi.runtime.libraries.registry import all_specs

ROOT = Path(__file__).resolve().parents[2] / "docs" / "architecture-audit"


def emit(filename, rows):
    with (ROOT / filename).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(
            file, fieldnames=rows[0].keys(), delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def main():
    with patch.dict(os.environ, GENOMI_MCP_GENOMILAB="0"):
        default = {tool["name"] for tool in operation_discovery_payload()["tools"]}
    operations = []
    for op in sorted(OPERATIONS, key=lambda op: op.name):
        definition = op.tool_definition()
        meta = definition["annotations"]
        operations.append(
            dict(
                name=op.name,
                capability=meta["toolCapability"],
                default=int(op.name in default),
                evidence=int(op.name in EVIDENCE_PRODUCING_OPERATIONS),
                mutating=int(op.mutating),
                external_io=",".join(op.external_io) or "-",
                privacy=op.privacy_scope,
                role=meta["discoveryRole"],
                skill=op.skill,
                definition_bytes=len(
                    json.dumps(definition, separators=(",", ":")).encode()
                ),
                handler=f"{op.handler.__module__}.{op.handler.__name__}",
            )
        )
    ROOT.mkdir(parents=True, exist_ok=True)
    emit("operations.tsv", operations)
    emit(
        "libraries.tsv",
        [
            dict(
                id=spec.id,
                kind=spec.kind.value,
                freshness=spec.freshness.value,
                declared_size=spec.size_class,
                transform=spec.transform.value,
                manual=int(spec.manual_source_required),
                linux_x64_only=int(spec.platform_linux_x64_only),
                purpose=spec.helps,
            )
            for spec in sorted(all_specs(), key=lambda spec: spec.id)
        ],
    )


if __name__ == "__main__":
    main()
