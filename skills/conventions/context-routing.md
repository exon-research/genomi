# Genomi Context Convention

Keep the selected genome, the evidence store and the public sources for a
question separate. Public questions need no personal context check.

## Personal research

1. Use `genomi.describe_context` to identify the selected user, genome,
   snapshot, current access and readiness. A default profile or a named
   index identifies a selection only.
2. A source path supplied in this chat approves that source for this session.
   Reuse its approved complete index or call `genomi.parse_source` on the
   supplied path. Use an uncapped, single-sample source for personal review.
3. For imported genomes get explicit approval in this chat before searching
   or reading them. Read `skills/active-genome-index/SKILL.md` for selection.
   Select a named profile with `active_genome_index.select_user` and record
   approval for the intended index with `active_genome_index.approve_access`.
   Ask which person or genome to use if the selection is ambiguous.
4. Let tools resolve paths, build and evidence storage from the approved
   selection. Keep observations tied to that snapshot. On a change of user,
   genome or session, check context again before using personal evidence.

## Multiple users

Use a separate host thread and unique `GENOMI_SESSION_ID` per session.
Several profiles can share a `GENOMI_HOME`. A profile nickname can identify
a user across sessions. Access must be approved in each session.

Keep sample evidence and personal interpretation local. Use shared evidence
for reusable public findings and `research.list_sources` for public source
selection. External queries can contain selected public targets only.
