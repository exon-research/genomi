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
To migrate after confirmation, start only one of these commands.

```bash
python3 muse_transfer.py muse --desktop "$DESKTOP" --proxy-port "$PORT" --receive-profile "$PROFILE" --confirmed-by-user
python3 muse_transfer.py muse --desktop "$DESKTOP" --proxy-port "$PORT" --send-snapshot "$SNAPSHOT" --confirmed-by-user
```

Use `--with-journal` on both computers only when approved. Pin a previously
confirmed receiver with `--recipient "$RECIPIENT"` when sending. Keep the
process alive during retries. Report success only on `verified`, including
the snapshot and separate SHA-256 for each ciphertext. If interrupted by
a process exit, check the receiver's state before starting a new copy.

### Automatic recovery after a Muse restart

When the user requests auto-resume, use an updated desktop listener and add
`--auto-resume` on Muse. Run in the background and keep the private output
log under the persistent home. On `resume_ready`, use Muse's native cron
tool to check this single job every ten minutes until its printed expiry
or the desktop deadline, whichever comes first. Scheduled agent runs may
consume Muse usage. Keep this task scoped to the approved transfer.

At each wake check the log first. If interrupted, run
`python3 muse_transfer.py resume "$JOB"` in the background with the exact
printed job ID, appending to the same log. A busy result means a transfer
already holds the lock. Leave it running. Never schedule the original
send or receive command. Stop the schedule on verified, inactive, expiry,
or cancellation. Report success only with the verified receipt. If the
connector asks for approval, pause and alert the user. If the receipt,
identity, export or restore cannot be verified, stop and report the
problem. The desktop listener must remain running.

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
