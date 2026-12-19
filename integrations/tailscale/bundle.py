"""A private, disposable copy of the two encrypted artifacts. No AGI row access."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shutil

CHUNK = 4 * 1024 * 1024
NAMES = ("index", "journal")


def require(condition, message):
    if not condition:
        raise ValueError(message)


class Bundle:
    def __init__(self, directory: Path, journal: bool):
        self.paths = {"index": directory / "copy.agi.age", "journal": directory / "copy.journal.age"}
        self.journal = journal
        self.receipt = None

    def export(self, client, snapshot: str, recipient: str):
        context = client.call("genomi.describe_context")
        require(context.get("active_agi_snapshot_id") == snapshot, "Selected snapshot changed")
        invoke(client, "approve_access", approved_by_user=True, agi_id=context["active_agi_id"],
               reason="User confirmed sending this snapshot to the selected Tailscale peer.")
        result = invoke(client, "export_transfer", agi_snapshot_id=snapshot, recipient=recipient,
                        destination=str(self.paths["index"]), confirmed_by_user=True)
        require(result["agi_origin_snapshot_id"] == snapshot, "Exported the wrong revision")
        self.receipt = {"snapshot": result["agi_snapshot_id"], "index": {
            "size": result["size_bytes"], "sha256": result["sha256"],
        }}
        if self.journal and result.get("journal_file_name"):
            self.receipt["journal"] = {"size": result["journal_size_bytes"], "sha256": result["journal_sha256"]}
        return self.receipt

    def validate(self, receipt: dict):
        require(isinstance(receipt, dict) and set(receipt) in (
            {"snapshot", "index"}, {"snapshot", "index", "journal"},
        ), "Unexpected receipt")
        require(self.journal or "journal" not in receipt, "Journal transfer was not approved")
        require(isinstance(receipt["snapshot"], str)
                and re.fullmatch(r"agi-snapshot-sha256-[0-9a-f]{64}", receipt["snapshot"]), "Bad snapshot ID")
        total = 0
        for name in NAMES:
            if name in receipt:
                entry = receipt[name]
                require(isinstance(entry, dict) and set(entry) == {"size", "sha256"}
                        and type(entry["size"]) is int and entry["size"] > 0
                        and isinstance(entry["sha256"], str)
                        and re.fullmatch("[0-9a-f]{64}", entry["sha256"]), "Bad file metadata")
                total += entry["size"]
        return total

    def accept(self, receipt: dict, *, recovering=False):
        total = self.validate(receipt)
        if self.receipt is not None:
            require(self.receipt == receipt, "Receipt changed during transfer")
            return
        require(shutil.disk_usage(self.paths["index"].parent).free > total * 3,
                "Insufficient free space for receiving and restoring the package")
        for name in NAMES:
            if name in receipt and not recovering:
                self.paths[name].touch(mode=0o600, exist_ok=False)
        self.receipt = receipt

    def offset(self, name):
        return self.paths[name].stat().st_size

    def prefix_digest(self, name, size):
        require(type(size) is int and 0 < size <= self.receipt[name]["size"], "Invalid prefix")
        digest = hashlib.sha256()
        with self.paths[name].open("rb") as f:
            while size:
                block = f.read(min(size, CHUNK))
                require(block, "Incomplete prefix")
                digest.update(block)
                size -= len(block)
        return digest.hexdigest()

    def read(self, name, start, end):
        require(0 <= start < end <= self.receipt[name]["size"] and end - start <= CHUNK, "Invalid range")
        with self.paths[name].open("rb") as f:
            f.seek(start)
            data = f.read(end - start)
        require(len(data) == end - start, "Short read")
        return data

    def append(self, name, start, data, checksum):
        require(start == self.offset(name) and 0 < len(data) <= CHUNK
                and start + len(data) <= self.receipt[name]["size"], "Invalid checkpoint")
        require(hashlib.sha256(data).hexdigest() == checksum, "Block checksum mismatch")
        with self.paths[name].open("ab") as f:
            f.write(data)

    def verify_files(self):
        for name in NAMES:
            if name in self.receipt:
                entry = self.receipt[name]
                with self.paths[name].open("rb") as f:
                    require(self.offset(name) == entry["size"]
                            and hashlib.file_digest(f, "sha256").hexdigest() == entry["sha256"],
                            "Ciphertext incomplete or changed")

    def registered(self, client, profile):
        """Confirm a completed detached restore after the polling session was lost."""
        inventory = invoke(client, "list")
        matches = [row for row in inventory["active_genome_indexes"]
                   if row["agi_snapshot_id"] == self.receipt["snapshot"]]
        if not matches:
            return False
        require(len(matches) == 1 and matches[0]["status"] == "parsed"
                and any(user["active"] and user["nickname"].casefold() == profile.casefold()
                        for user in matches[0]["users"]), "Restored snapshot or profile mismatch")
        invoke(client, "approve_access", approved_by_user=True, agi_id=matches[0]["agi_id"],
               reason="Verify the exact snapshot the user approved for this transfer.")
        context = client.call("genomi.describe_context")
        require(context["active_agi_snapshot_id"] == self.receipt["snapshot"], "Restored snapshot changed")
        invoke(client, "summarize")
        return True

    def restore(self, client, profile: str, *, recovering=False, verify_only=False):
        self.verify_files()
        if recovering and "journal" not in self.receipt and self.registered(client, profile):
            return self.receipt["snapshot"]
        require(not verify_only, "The transfer has no verified index-only restore yet")
        extra = {}
        if "journal" in self.receipt:
            extra = dict(journal=str(self.paths["journal"]), journal_sha256=self.receipt["journal"]["sha256"])
        result = invoke(client, "restore_transfer", backup=str(self.paths["index"]),
                        sha256=self.receipt["index"]["sha256"], user_nickname=profile,
                        confirmed_by_user=True, **extra)
        require(result["agi_snapshot_id"] == self.receipt["snapshot"], "Restore snapshot mismatch")
        require(not result.get("warnings"), f"Restored with warnings: {result.get('warnings')}")
        invoke(client, "summarize")
        return result["agi_snapshot_id"]


def invoke(client, operation, **params):
    value = client.call("genomi.invoke", tool="active_genome_index." + operation, params=params)
    require(not value.get("error") and not value.get("ask_user"), f"Genomi could not complete {operation}")
    return value
