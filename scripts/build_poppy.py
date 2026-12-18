"""Build the public, signed-out Poppy discovery tree for the Genomi website."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

DOMAIN = "www.genomiagent.com"
ORIGIN = f"https://{DOMAIN}"
SKILL = Path(__file__).resolve().parents[1] / "integrations/poppy/genomi-muse/SKILL.md"


def artifacts() -> dict[str, bytes]:
    skill = SKILL.read_bytes()
    header = skill.decode().split("---\n", 2)[1]
    fields = dict(line.split(": ", 1) for line in header.splitlines())
    skill_path = f"poppy/{fields['name']}/SKILL.md"
    tasks_path = "poppy/tasks.json"
    manifest = {
        "protocol_version": "1.0",
        "organization": {"name": "Genomi", "domain": DOMAIN},
        "web": {},
        "tasks": {"endpoint": f"{ORIGIN}/{tasks_path}"},
    }
    index = {
        "$schema": "https://schemas.agentskills.io/discovery/0.2.0/schema.json",
        "skills": [{
            "name": fields["name"],
            "description": fields["description"],
            "type": "skill-md",
            "url": f"{ORIGIN}/{skill_path}",
            "digest": "sha256:" + hashlib.sha256(skill).hexdigest(),
        }],
    }
    return {
        ".well-known/poppy.json": (json.dumps(manifest, indent=2) + "\n").encode(),
        tasks_path: (json.dumps({"skill_index": index}, indent=2) + "\n").encode(),
        skill_path: skill,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path, help="Landing site public directory")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for name, data in artifacts().items():
        path = args.public / name
        if args.check:
            if not path.is_file() or path.read_bytes() != data:
                raise SystemExit(f"Stale Poppy artifact: {path}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
