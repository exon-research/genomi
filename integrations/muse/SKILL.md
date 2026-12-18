---
name: genomi
description: Use Genomi on this Muse computer for DNA questions, genetics research, and encrypted Active Genome Index transfers to or from another computer.
---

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

## Copy an index in either direction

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
