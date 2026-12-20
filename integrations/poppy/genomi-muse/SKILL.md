---
name: genomi-muse
description: Install or update Genomi on Muse, check for new versions, and transfer an encrypted Active Genome Index in either direction via Tailscale or a private file handoff.
---

# Genomi on Muse

Use this workflow when the user requests Genomi setup, an update or migration. Discovery
alone grants no permission to run code, transfer files or read an index.
Explain that the Muse computer runs in the cloud. An imported genome or
restored index is accessible there. The Genomi website serves instructions
only and accepts no genome uploads.

## Update an existing installation

For “Update Genomi” or “更新 Genomi”, open the installed `genomi/SKILL.md`
on Muse and follow its update section. The local updater checks the public
version, asks for confirmation and reuses the saved library choice, home,
Python environment and current explanation style. Keep the user's other
computer offline if desired. When the installed skill lacks `muse_update.py`,
follow “Existing Muse installations” in the
[installation guide](https://raw.githubusercontent.com/exon-research/genomi/master/INSTALL_FOR_AGENTS.md).
Skip the setup questionnaire.

## Install

Read https://raw.githubusercontent.com/exon-research/genomi/master/INSTALL_FOR_AGENTS.md
and follow the Muse instructions. Confirm permission to run the installer.
Ask the same three setup questions one at a time. Reuse choices already given.

1. Choose the reference libraries. Check free space first. Everything needs
   about 7 GB. For an index transfer alone, offer setup-only.
2. Choose a persistent Genomi home on the Muse computer. Use the guide's
   Linux default unless the user chooses another location.
3. Choose the explanation style. Use the guide's profile IDs.

Use HTTPS for the checkout. Use the selected home, library choice and
profile with the guide's virtual environment and `--muse` installer.
Use the custom skill directory Muse reports if it differs from the default.
Check that Muse can load the installed `genomi` skill and its local stdio
client. Report any missing runtime permissions or dependencies. Keep the
server private. Offer a new import or an encrypted transfer, or stop here.

## Automatic transfer with Tailscale

For a request to migrate to or from Muse, explain that automatic transfer
uses Tailscale. The desktop agent can download and install it with consent.
On Muse, follow the installed Genomi skill to check and enable the native
Tailscale connector, join the same network, and arrange recovery. Update
first if the installed skill lacks these steps. Reuse prior choices and
show the user only outstanding sign-in or approval steps. Confirm the
direction, devices, snapshot, receiving profile and optional journal.
The desktop listens in either direction. After verification offer to
remove migration access or uninstall the desktop app. Act only on the
selected scope. Keep existing access by default.

## Manual file transfer either way

Follow the installed Genomi skill and its Active Genome Index guidance.
Update both installations first if the transfer operations are missing.
Start on the receiving computer with `active_genome_index.prepare_transfer`.
Confirm its public recipient on the sending computer. Export only the
approved snapshot with `active_genome_index.export_transfer`. Copy the
resulting `.agi.age` through a channel the user selects and confirms.
Obtain the sender's SHA-256 separately. An export may also write a
`.journal.age` file holding that genome's journal. Send it the same way
if the user wants their investigations to continue. Confirm the receiver's
profile and file before `active_genome_index.restore_transfer`. Check the restored
snapshot against the export receipt and summarize it. Keep the original.
Reverse sender and receiver for the return trip. Each side keeps its own
private key. Never place a key, index, source file or observation in a
Poppy request.

Use a new file and keep both indexes by default. Get separate confirmation
for each overwrite. Name the exact encrypted file before replacing it
permanently. On restore, confirm the receiving profile and its approved
snapshot before replacing the selection. Give the user the previous index
ID for recovery. Follow the installed Active Genome Index skill for each
step and update first if the requested option is missing.
