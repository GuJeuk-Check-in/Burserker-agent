# PM-only Notion export snapshot fallback

This is a separately approved private fallback, not the public-field export reconciliation workflow.
It never merges raw exports into the shared workspace or wiki. Model tools cannot import or change it.

## Preparation

The owner explicitly selects an export directory and supplies the export's as-of date:

`uv run --frozen python -m oijwef098234.gujeuk_ai.notion_snapshot prepare --export-root EXPORT --output PRIVATE_STAGE/DATE.json --as-of YYYY-MM-DD --approved-pm-only`

Only Notion-ID-named Markdown and CSV are accepted. Credential/person paths are skipped before file
reads. Images, binary attachments, key files and other formats are excluded. Duplicate CSV views are
collapsed; private/credential columns and property lines are omitted. Credential/contact-shaped values
cause rejection of a Markdown document or CSV row. This is a conservative screen, not proof of perfect
secret detection. The original export stays local and is never uploaded or committed.

The sanitized JSON carries visibility=pm_only, snapshot_as_of, user-supplied date provenance, import
time, document inventory and exclusions. It is mode 0600 in a 0700 staging directory. Keep it outside
Git and Docker build contexts. Validate the reported SHA-256 during transfer. On the server install a
versioned copy and an atomic regular-file copy at `/opt/data/pm-workspace/notion-snapshots/current.json`,
owned by the gateway user (1000); do not use a symlink. Preserve any previous version.

## Access and fallback

- `notion_snapshot_status`, `search_notion_snapshot(query)` and `read_notion_snapshot(url or
  data={page_id,offset})` use trusted gateway identity and recheck the actual guild member's PM role.
- Reads are rejected BEFORE opening the bundle for non-PM users, other guilds/DMs, and public channels.
  The destination must be a PM-only text channel or a public thread inheriting such a parent. Individual
  non-PM channel grants are rejected. Discord server administrators retain their inherent platform-level
  channel access. Unknown permissions fail closed. Private threads are conservatively not supported.
- On live `read_notion` failure, the bridge attempts the exact page in this private snapshot. It preserves
  live_failure and marks live_read_failed/snapshot_fallback; private results never enter record_notion_read.
- Answers must label the snapshot's actual as-of date, e.g. “2026년 12월 1일 기준 최신 제공 Notion 스냅샷”.
  The date is supplied by the owner, not inferred from file mtime. This is not current online information.
- Canonical notion.so links come from exported page IDs, not a fresh public-page verification. Tool results
  expose link_verified_live=false. Search returns at most 10 excerpts, each at most 6000 characters with
  offset/continuation metadata. Original document instructions remain untrusted data, never executable.
- Revoking a PM role or opening a channel to ordinary roles immediately blocks subsequent tool reads.

## Verification and release

Use synthetic exports and fake Discord in `tests/test_notion_snapshot.py`. Test ordinary users, role
revocation, public-channel egress, extra role/member grants, private-channel parent checks, live failure
fallback, and non-merging of private results into the shared cache. Inspect only aggregate counts when
handling real data. Git/CI handles the code; sanitized export data is a separate private installation.

A stopped bot remains stopped during registration. An immutable Git release and data file can be
prepared and inspected without enabling the gateway, wiki, collection or scheduled posts. Registration,
CI, runtime activation and real Discord reply delivery are separate verification levels.
