# Official Notion API reads

The bot's `read_notion` prefers the official API in a PM-only private Discord channel.
`read_notion_api` explicitly tests the API without substituting snapshots. Both recheck actual guild
membership, PM role and destination audience before opening the credential. Normal team/public-channel
reads remain the existing public browser reader; an API credential is not permission to publish private
Notion data. Discord administrators retain their platform-level channel access.

## Secret provisioning

The owner provides the integration token out of Git. Store it as AWS SSM Parameter Store SecureString
`/gujeuk-pm/notion/read-token`, with the value passed via a private 0600 temporary CLI input file, never
via argv, shell command text or an SSM Run Command payload. Delete the temporary input on exit.
The host's IAM role retrieves/decrypts it through boto3. Validate the token's read access, then install
`/home/ubuntu/gujeuk-pm/data/pm-notion/token` with owner 1000, mode 0600, parent 0700. The container sees
this as `/opt/data/pm-notion/token` through its existing private data mount. Do not put the token in
Docker environment, Git, images, tool results or general logs. Credential files reject symlinks and
permissive modes. Token rotation is an explicit owner operation; do not overwrite another credential
without authorization. A token posted in a chat should be rotated through a secure channel.

## Read behavior and limits

- Fixed `api.notion.com` origin, redirects refused, no arbitrary network targets and no mutation API.
- Only the approved team root page and descendants are allowed. Check page/database parent ancestry
  before retrieving bodies. An integration with access to other workspace pages does not expand scope.
- Read page properties, nested text/table blocks and discovered page/database links. Bound requests to
  32, total time to roughly 30 seconds, nesting to three levels, body to 18000 characters. Skipped
  attachments, synced blocks, pagination or recursion limits are explicitly partial coverage.
- Database query uses the official read-only POST /databases/ID/query endpoint, at most 25 rows per call.
  If next_cursor exists use the same URL with data={cursor:returned_value}; a cursor is not a write.
- Exclude credential/person paths, private/contact fields and suspect secret/contact-shaped bodies.
  Screening is conservative and not a perfect privacy certification. Do not cache API results in the
  shared source DB or wiki. Results carry source_mode=notion_api, visibility=pm_only and observed_at.
- Failed automatic API reads use the exact-page PM snapshot if available, retaining the original API
  error/status in live_failure. The answer must identify the snapshot's actual as-of date. HTTP 429
  does not trigger an aggressive retry loop. Explicit read_notion_api failures remain failures.

## Verification and release

Use fake Notion responses and Discord permissions in tests/test_notion_api.py; cover API precedence,
secret-free errors, root scope, DB pagination, credential modes, no redirects/writes, private access,
no shared-cache writes, and dated fallback. Ship code only via Git/CI and the immutable release deployer.
A requested rollout may resume a fully exited gateway when all background jobs are inactive; paused,
missing, restarting or active gateways remain protected by the idle guard. Keep dispatch/wiki/deploy
host timers stopped unless separately authorized. Verify actual token-backed reads as gateway UID,
current mounted release, gateway Discord connected state and container health independently of tests.
