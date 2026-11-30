# Amendment 3 (2026-12-01)

At about 13:10 UTC on 2026-11-30, `https://api.anthropic.com/api/oauth/usage` began returning HTTP 429 with `Retry-After` around 1,800 seconds. Both lanes used the shared Claude Code login through `run_cell.claude_limits` in `Driver.ready()`. Each lane retried every 60 seconds while holding. Both held for about 3.5 hours.

Stopping both lanes for 20 minutes still yielded a 429. After 31 minutes with both stopped, one read by the lead's probe (`.devlyn-consult-harness-vs-bare-20261129/review-loop/usage_probe.py`) returned 200. After restart, the Claude lane dispatched one cell and the Codex lane's next usage read returned 429.

On a usage 429, the receiving lane atomically replaces `output/claude-usage-wait.json` with the UTC `not_before` timestamp and `retry_after_seconds`. Seconds count from receipt of the response. An HTTP date sets the deadline directly. An absent or unreadable value sets a 15-minute wait.

While the deadline is in the future, each lane records a hold naming that time before making a request. Both lanes recheck the file under their shared lock immediately before reading usage, so a lane that was already checking readiness sees a 429 recorded by its peer. At or after the deadline the next eligible lane reads usage under the usual readiness rules.
