"""Run on both computers for a single user-approved, index-only Tailscale migration."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sys

ROOT = Path(__file__).resolve().parents[2]
if not __package__:
    sys.path.insert(0, str(ROOT))

from integrations.muse.muse_session import session  # noqa: E402
from integrations.tailscale.bundle import Bundle, invoke, require  # noqa: E402
from integrations.tailscale.checkpoint import Checkpoint, staging, workspace  # noqa: E402
from integrations.tailscale.desktop import Desktop  # noqa: E402
from integrations.tailscale.devices import PORT, address, cleanup_prompt, setup  # noqa: E402
from integrations.tailscale.muse import Muse  # noqa: E402


def report(**values):
    print(json.dumps(values), flush=True)


class Endpoint:
    def __init__(self, client, directory, *, snapshot=None, profile=None, journal=False, pin=None):
        require(bool(snapshot) != bool(profile), "Select one direction")
        self.sending = bool(snapshot)
        self.client = client
        self.bundle = Bundle(directory, journal)
        self.snapshot = snapshot
        self.profile = profile
        self.pin = pin
        self.recipient = None if self.sending else invoke(client, "prepare_transfer")["recipient"]

    def verify_recipient(self, recipient):
        require(isinstance(recipient, str) and recipient.startswith("age1") and len(recipient) == 62,
                "Invalid recipient")
        require(not self.pin or self.pin == recipient, "Receiver identity changed")

    def export(self, recipient):
        self.verify_recipient(recipient)
        receipt = self.bundle.export(self.client, self.snapshot, recipient)
        report(status="exported", recipient=recipient, receipt=receipt)
        return receipt

    def restore(self, *, recovering=False, verify_only=False):
        return self.bundle.restore(self.client, self.profile, recovering=recovering, verify_only=verify_only)


def resumable(home, command, job, cron_id, *, verify_only=False):
    with workspace(home) as root:
        checkpoint = Checkpoint(root, job)
        status = checkpoint.load()
        if status != "pending":
            task = checkpoint.state.get("cron_id")
            report(status=status, job=job, **({"delete_cron": task} if task else {}))
            return
        schedule = checkpoint.bind(cron_id)
        if not schedule:
            report(**checkpoint.schedule())
            return
        options = checkpoint.state["options"]
        host = address(options["desktop"])
        restarting = checkpoint.state.get("started", False)
        if verify_only:
            require(restarting and options["endpoint"]["profile"] and "receipt" in checkpoint.state
                    and "journal" not in checkpoint.state["receipt"], "Expected a pending index-only receipt")
        with session(command) as client:
            ep = Endpoint(client, checkpoint.directory, **options["endpoint"])
            if not restarting:
                checkpoint.update(started=True)
            report(status="resuming" if restarting else "starting", job=job, cron_id=schedule)
            Muse(host, options["port"]).run(ep, checkpoint, restarting=restarting, verify_only=verify_only)
        checkpoint.clear()
        report(status="verified", job=job, receipt=ep.bundle.receipt, delete_cron=schedule,
               connector="offer_disconnect_after_verification")


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="role", required=True)
    prepare = commands.add_parser("setup", help="Check Tailscale or start approved setup")
    prepare.add_argument("--peer", default="muse")
    prepare.add_argument("--confirmed-by-user", action="store_true",
                         help="The user approved installation, startup and interactive login as needed")
    resume = commands.add_parser("resume", help="Continue a pending Muse transfer")
    resume.add_argument("job")
    resume.add_argument("--cron-id", help="Native Muse recovery task ID")
    resume.add_argument("--verify-only", action="store_true",
                        help="Verify a registered index without downloading or restoring")
    desktop = commands.add_parser("desktop", help="Start the desktop listener")
    desktop.add_argument("--peer", default="muse", help="Exact Muse device name or Tailscale IPv4")
    desktop.add_argument("--temporary-grant", action="store_true",
                         help="The desktop agent created the exact single-port grant for this transfer")
    muse = commands.add_parser("muse", help="Prepare a scheduled transfer over Muse's native connector")
    muse.add_argument("--desktop", type=address, required=True)
    muse.add_argument("--proxy-port", type=int, required=True)
    for side in (desktop, muse):
        action = side.add_mutually_exclusive_group(required=True)
        action.add_argument("--send-snapshot", help="Exact approved, currently selected snapshot")
        action.add_argument("--receive-profile", help="Confirmed receiving nickname")
        side.add_argument("--recipient", help="Pin the receiver's public recipient when sending")
        side.add_argument("--with-journal", action="store_true")
        side.add_argument("--confirmed-by-user", action="store_true", required=True)
    args = parser.parse_args()
    if args.role == "muse" and not 1 <= args.proxy_port <= 65535:
        parser.error("Use the native Muse connector's HTTP proxy port")
    if args.role in {"desktop", "muse"} and args.recipient and not args.send_snapshot:
        parser.error("--recipient pins the receiver when sending")
    return args


def main():
    args = arguments()
    home = ROOT.parent
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    on_muse = (home / "muse-install.json").is_file() or Path(sys.argv[0]).name == "muse_transfer.py"
    if on_muse and args.role in {"setup", "desktop"}:
        report(status="check_native_connector", connector="tailscale",
               disconnected="join", unavailable="enable_connector", connected="resolve_desktop")
        return
    if args.role == "setup":
        report(**setup(args.peer, confirmed=args.confirmed_by_user, notify=report))
        return
    command = (home / "bin/genomi").resolve(strict=True)
    if args.role == "resume":
        try:
            resumable(home, command, args.job, args.cron_id, verify_only=args.verify_only)
        except BlockingIOError:
            report(status="busy")
        return
    options = dict(snapshot=args.send_snapshot, profile=args.receive_profile,
                   journal=args.with_journal, pin=args.recipient)
    if args.role == "muse":
        with workspace(home) as root:
            request = dict(desktop=args.desktop, port=args.proxy_port, endpoint=options)
            report(**Checkpoint.begin(root, request).schedule())
        return
    pair = setup(args.peer)
    if pair["status"] != "ready":
        report(**pair)
        return
    local, peer = pair["desktop"], pair["peer"]
    with staging(home) as directory, session(command) as client:
        ep = Endpoint(client, directory, **options)
        with Desktop(local, peer, ep) as server:
            report(status="listening", desktop=local, peer=peer, port=PORT, recipient=ep.recipient)
            server.wait()
        receipt = ep.bundle.receipt
    report(status="verified", receipt=receipt,
           ask_user=cleanup_prompt(pair, temporary_grant=args.temporary_grant))


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another transfer is active for this Genomi home.")
    except RuntimeError as exc:
        detail = exc.args[0] if exc.args and isinstance(exc.args[0], dict) else {}
        error = detail.get("error", {})
        code = error.get("code") if isinstance(error, dict) else error
        if not isinstance(code, str) or not code.isidentifier() or len(code) > 96:
            code = "genomi_operation_failed"
        report(status="unverified", error=code)
        sys.exit(1)
    except (ValueError, OSError) as exc:
        sys.exit(str(exc))
