# Genomi on Muse

Use the Muse app on your phone to ask for an installation on your
[Muse cloud computer](https://muse.ai/security-and-privacy).

> Install Genomi on my Muse computer. Look up https://www.genomiagent.com/.well-known/poppy.json and follow the genomi-muse skill.

If Muse skips skill discovery, give it the [agent installation guide](../INSTALL_FOR_AGENTS.md#muse-setup).
Choose the public libraries, the storage location and how technical answers
should be. Setup only is enough to restore an index. Some later questions
need additional libraries. Muse needs permission to run Python and Git,
a persistent writable directory and enough space for your choices.

## Update Genomi on Muse

Say **“Update Genomi”** or **“更新 Genomi”** in Muse. It checks GitHub
immediately, shows you the proposed version and asks before installing.
Your library selection, storage location, Python environment and current
answer style carry over. The update runs on the Muse computer. You can
leave your other computer off.

During ordinary use, Muse checks the public Genomi branch at most once
every 24 hours. Reminders appear in the chat when you use Genomi. You
can decline and ask again later. No genome or index is needed for a check.

For installations made before update reminders, tell Muse once to
“Update Genomi using https://www.genomiagent.com/.well-known/poppy.json”.
The [upgrade instructions](../INSTALL_FOR_AGENTS.md#existing-muse-installations)
cover that first update.

## Copy an existing Active Genome Index

A copy includes private observations and any retained read evidence. The
source computer keeps its index, original files and archives. The copy
excludes archived originals, session and project journals, other profiles,
reference libraries, private keys and session approvals. It does not sync
later changes.

If that genome's own journal has entries, the export writes it as a second
encrypted file beside the index, such as `outbound.journal.age`, with its
own SHA-256. It holds what you reported about yourself and the notes of
your investigations. Restore it with the index to continue them on the
receiving computer, or leave it behind to copy the index alone.
 The restored index resides on the receiving computer, which is
a cloud VM for Muse. Its operator's storage and backup policies apply.
If you want all copies to remain on your own hardware, skip the transfer.

1. **Start at the destination.** Ask Muse, “Prepare to receive my Genomi
   index and show me the public recipient.” Copy the `age1…` value.
2. **Export on your computer.** Tell your desktop agent, “Export my
   selected index for this Muse recipient to a new encrypted file.”
   Compare the full recipient with the value displayed by Muse before
   confirming the index and path. Use a filename such as `outbound.agi.age`.
3. **Copy the encrypted file.** Choose a file transfer method available
   on both computers, such as a private drive you already use. If the
   file fits, you can use an attachment where supported. Confirm that
   destination before sending. Only the encrypted files need to travel.
   Keep the sender's SHA-256 receipts separately from those files.
4. **Restore in Muse.** Supply the downloaded file path and the sender's
   checksum through a trusted channel. Confirm the profile nickname and
   ask Muse to restore and summarize the copy. Supply the journal file
   and its checksum as well to bring the investigation along. Compare
   the snapshot ID with the export receipt. No reparse or connection to the sender is
   needed. Later sessions require fresh approval.
5. **Copy back.** Prepare a recipient on the desktop, export from Muse
   to a new file such as `return.agi.age`, and repeat the checks. Select
   the original desktop owner's nickname. By default, Genomi selects
   the incoming copy and keeps the existing index alongside it.

### Replace a file or an index

Either direction supports two independent choices. Confirm each one separately.

- **On export**, you can replace an existing `.agi.age` file. Check the exact
  path. Once replaced, the previous encrypted file is gone. Keep a separate
  copy if you need it.
- **On restore**, you can replace the receiving profile's selected index.
  Approve that index in the receiving session and confirm its snapshot ID
  and profile. Genomi keeps the previous index and any archived originals
  under the same owner. Keep the previous index ID from the receipt. To
  recover it, ask the agent to select that ID for the same profile and
  approve access before reading it.

Neither choice deletes the sending index or merges observations.

If the checksum fails, compare against the original sender's receipt and
recopy the file. Computing a replacement digest from the download cannot
identify the sender. If the receiving home or its key was lost, prepare a
recipient in the new home and export again from the source. Keep the
source until the restored evidence has been checked.

## Agent operations

Use the [focused skill](../skills/active-genome-index/SKILL.md) and
`genomi.invoke` on the respective computers. Both installations need the
transfer operations. Refresh older installs first. Poll any background
job in the same session. These tools only handle local files.

| Computer | Operation | Required parameters |
| --- | --- | --- |
| Receiver | `active_genome_index.prepare_transfer` | `{}` |
| Sender | `active_genome_index.export_transfer` | `agi_snapshot_id`, `destination`, `recipient`, `confirmed_by_user` |
| Receiver | `active_genome_index.restore_transfer` | `backup`, `sha256`, `user_nickname`, `confirmed_by_user` |

Export reports `journal_entry_count`. With entries it also reports
`journal_file_name` and `journal_sha256`. Pass that file and digest to
restore as `journal` and `journal_sha256`. Restore accepts a journal only
with the index it was sealed with, adds the entries the receiving journal
lacks and never changes an entry it already holds. When the restore
replaces an index, entries written in the replaced index's journal are
kept in the incoming one.

The file is a standard age-encrypted portable AGI. Each Genomi home
stores an X25519 identity in `transfer/identity.agekey` with owner-only
permissions. Keep that file private. The public recipient can receive
files from anyone. Verify both recipient and sender's digest. Encryption
covers the file during handoff. Genomi uses private temporary storage
for plaintext staging and removes it on normal completion or failure.
Allow room for two plaintext copies during processing plus the encrypted
file and working space. Use protected storage on both computers.

## Publishing discovery

The website serves identical public files to all visitors. It uses
[Poppy 1.0 discovery and skill metadata](https://personalagentprotocol.org/docs/1.0/spec)
without accessing session claims. The local MCP server is private.
Publish the runtime and installation guide before the landing assets.
From the Genomi checkout, regenerate and check the site after editing
`integrations/poppy/genomi-muse/SKILL.md`.

```sh
python3 scripts/build_poppy.py ../genomi-landing-nextjs/public
python3 scripts/build_poppy.py ../genomi-landing-nextjs/public --check
```

The landing project serves the canonical manifest on `www.genomiagent.com`.
The apex redirects to the same well-known path. The tasks endpoint lists
the installer skill and its SHA-256. Verify the chain over HTTPS after
publishing, including a fresh Muse session and a synthetic transfer.
