---
name: genomi
description: Check for and install Genomi updates on Muse, answer DNA and genetics questions, and transfer an encrypted Active Genome Index between computers.
---

## Check or update Genomi

Run commands from this installed skill directory on Muse. For “Update Genomi”,
“更新 Genomi” or a version question, run `python3 muse_update.py check` immediately.
For other tasks the bundled client checks automatically and prints a
`genomi_muse_update` notice on stderr. With host-managed MCP, run
`python3 muse_update.py check --if-due` once at task start. Automatic checks
run at most once per 24 hours. Continue the user's task even when offline.

- For `update_available`, show the current and latest short commits and
  saved library choice. Ask in the user's language whether to update on Muse
  now. For `setup_incomplete`, offer to finish setup for the indicated revision.
  Give a reminder alongside the requested answer. A decline or silence ends
  the update flow. Keep using the current installation.
- For `up_to_date`, tell the user only if they asked. Suppress routine
  `not_due`, busy and failed background checks. Explain failed explicit checks.
- Only after the user confirms that version, close active Genomi sessions
  and use the full commits from that check in the following command.

```bash
python3 muse_update.py apply --current "$current_commit" --target "$latest_commit" --confirmed-by-user
```

On `updated`, reload the skill and reconnect Genomi MCP in a fresh session.
Report the verified revision. On `confirmation_expired`, check again and
ask about the new version. Report other failures and leave local edits intact.
Use this flow for Muse software updates. It reuses this computer's settings
without repeating setup questions or opening a genome.

## Use Genomi

Read `GUIDE.md` beside this file for the Genomi operating rules. Use the
`genomi` executable here with `serve --transport stdio` if your host manages
local MCP. Otherwise run Python from this skill directory with the bundled
stdio client. Keep one session open for related calls within the current
task. Closing it ends this client's access. Start fresh for each chat.

```python
from muse_session import session
with session() as g:
    definition = g.call("genomi.list_resources", tools={"operation": "active_genome_index.prepare_transfer"})
    print(definition)
```

Read the returned focused skill before invoking an operation. Use
`g.call("genomi.invoke", tool="active_genome_index.prepare_transfer", params={})`
inside the session to prepare an incoming copy. The client follows pending
jobs. For personal work call `g.call("genomi.describe_context")` and check
current approval. After reconnecting, get explicit approval before reopening
a stored index. Never store approval or personal observations in skill files.

## Automatic transfer with Tailscale

For a migration between Muse and a signed-in desktop, use the native
Tailscale connector if the user chooses it. Explain that restoring on Muse
puts the private index on its cloud computer. Read the focused Active
Genome Index skill. Confirm the direction, two devices, sending snapshot,
receiving profile and whether to include the journal. Get approval for
the current sender's index in this chat. Keep both originals and existing
files. For a replacement use the separate manual confirmations below.

The desktop agent starts the listener described in `docs/muse.md`.
Use the connector's approved device list to resolve the chosen desktop's
Tailscale IPv4. If unavailable, use the address from that listener. Use
the native connector's Tailscale HTTP proxy port. Genomi detects
the VM's proxy host from its environment. Respect the authorization prompt. Do not edit network policies or expose a public port.

From this installed skill directory run the appropriate command with
Python 3.11+. For a synthetic check alone, coordinate the desktop check
and run `python3 muse_check.py muse "$DESKTOP" --proxy-port "$PORT"`.
For each migration include automatic restart recovery in the same transfer
confirmation. Mention that scheduled agent checks may consume Muse usage.
Reuse confirmed choices. Resolve the address and connector port yourself.
After confirmation, prepare one transfer with the matching command.

```bash
python3 muse_transfer.py muse --desktop "$DESKTOP" --proxy-port "$PORT" --receive-profile "$PROFILE" --confirmed-by-user
python3 muse_transfer.py muse --desktop "$DESKTOP" --proxy-port "$PORT" --send-snapshot "$SNAPSHOT" --confirmed-by-user
```

Use `--with-journal` on both computers only when approved. Pin a previously
confirmed receiver with `--recipient "$RECIPIENT"` when sending.

### Register recovery and start immediately

Handle all scheduling with Muse's native cron tool in this same turn.
The user only needs to approve the migration and any connector prompts.

1. For `schedule_required`, find the task by the returned `cron.name` and
   reuse it or create exactly one. For `scheduled`, verify the existing ID.
   Use the supplied interval and expiry. The scheduled agent should follow
   step 3 below in this skill directory for this job only. Give it the
   returned resume command, expiry, and its unique task name. Keep personal
   data, IPs, keys and the initial migration command out of cron.
2. Verify the task exists and is enabled. Immediately run the returned
   `cron.command` with `--cron-id` and the actual native task ID in the
   background. Append output to a private log under persistent home named
   for this job. If scheduling fails, report that and leave the job pending.
3. On each wake, inspect this job's log. If the worker was interrupted,
   run the same resume command in the background with the same cron ID.
   A busy result needs no action. Never start another transfer. Pause and
   notify the user if connector approval is needed. Stop on verification,
   expiry, cancellation, inactive status or an identity or integrity error.
4. Delete this exact cron task on termination and confirm removal. Report
   success only on `verified`, including the restored snapshot and SHA-256
   for each ciphertext. Remove the temporary log after recording the receipt.
   The desktop listener must stay running until verification.

If the download completed and the restore stopped reporting progress,
check the original worker first. Wait while it runs. If it finished and
the exact index-only snapshot is already registered on the approved
profile, run `python3 muse_transfer.py resume "$JOB" --verify-only`
before expiry. This checks the existing ciphertext, profile and Genomi
summary and returns the acknowledgement without another import.

## Manual file transfer in either direction

Explain that Muse stores the restored index on its cloud computer. Confirm
the receiving computer and profile. On that computer call
`active_genome_index.prepare_transfer`. Give the user only the public
`recipient` for the sender. On the sending computer confirm the recipient
against the receiving session, the approved snapshot and a local
`.agi.age` file. Call `active_genome_index.export_transfer`. Hand off only
the encrypted file by the user's chosen method. Have the receiver obtain
the sender's SHA-256 separately. Never ask for a private key. If the
export reports `journal_file_name`, that second encrypted file carries the
genome's journal. Offer to send it too, with its own `journal_sha256`.

On receipt confirm the selected file, sender's digest and profile before
`active_genome_index.restore_transfer`. Pass a received journal file as
`journal` with `journal_sha256`. Compare the returned snapshot ID
with the sender's receipt and call `active_genome_index.summarize` in the
same session. The source stays intact. To return a copy, switch the roles
and use the original owner's profile on the computer receiving it back.

Use a new file and keep both indexes by default. Ask separately before
replacing an existing file (`overwrite_file_confirmed_by_user`) and before
replacing the receiving profile's approved selection
(`overwrite_index_confirmed_by_user` and its exact `replace_agi_snapshot_id`).
Report the previous index ID for recovery. The replaced file is lost.
