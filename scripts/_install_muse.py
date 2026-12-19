"""Wire a single self-contained Muse skill to this installation's stable shim."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def record_muse_install(repo: Path, home: Path, args) -> None:
    """Record only reusable setup choices after both verification steps pass."""
    from genomi.runtime.private_storage import atomic_write_private_json

    settings = {
        "libraries": args.libraries.strip().lower(),
        "python": os.path.abspath(sys.executable),  # Preserve the venv symlink.
        "skip_package": args.skip_package,
    }
    if args.pharmcat_version:
        settings["pharmcat_version"] = args.pharmcat_version
    if (repo / ".git").exists():
        settings["installed_commit"] = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True,
        ).strip()
    atomic_write_private_json(home / "muse-install.json", settings, private_root=home)


def install_muse(repo: Path, command: Path, *, parent: Path, profile: str | None) -> None:
    # Verify the crypto backend in the interpreter that owns the shim,
    # including installs using an already prepared virtual environment.
    from genomi.active_genome_index.portable import transfer  # noqa: F401

    source = repo / "integrations" / "muse"
    sys.path.insert(0, str(source))
    try:
        from muse_session import session
    finally:
        sys.path.pop(0)

    folder = parent.expanduser() / "genomi"
    if folder.is_symlink():
        raise SystemExit(f"Choose an unused Muse skill directory. Existing link at {folder}")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    links = {
        "genomi": command,
        "GUIDE.md": repo / "SKILL.md",
        "muse_session.py": source / "muse_session.py",
        "muse_update.py": source / "muse_update.py",
        "muse_transfer.py": source.parent / "tailscale" / "transfer.py",
        "muse_check.py": source.parent / "tailscale" / "check.py",
        "SKILL.md": source / "SKILL.md",
    }
    for name, target in links.items():
        link = folder / name
        if os.path.lexists(link) and not (link.is_symlink() and link.resolve() == target.resolve()):
            raise SystemExit(f"Conflicting Muse installation at {link}. Choose another skill directory.")

    with session(command) as client:
        tools = {tool["name"] for tool in client.request("tools/list", {})["tools"]}
        if not {"genomi.invoke", "genomi.list_resources", "genomi.check_background_job"} <= tools:
            raise SystemExit("Genomi MCP verification failed.")
        for action in ("prepare_transfer", "export_transfer", "restore_transfer"):
            op = "active_genome_index." + action
            result = client.request("tools/list", {"operation": op})
            if [tool["name"] for tool in result["tools"]] != [op]:
                raise SystemExit(f"Missing transfer operation {op}")
        if profile:
            result = client.call("genomi.set_response_profile", profile=profile)
            if result["active_response_profile"]["id"] != profile:
                raise SystemExit("Genomi response profile verification failed.")

    for name, target in links.items():
        if not (folder / name).is_symlink():
            (folder / name).symlink_to(target)
    print(f"Verified Genomi MCP over stdio. Muse skill: {folder / 'SKILL.md'}")
