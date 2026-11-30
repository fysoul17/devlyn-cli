# Amendment 3 (2026-12-01)

At about 13:10 UTC on 2026-11-30, `https://api.anthropic.com/api/oauth/usage` began returning HTTP 429 with `Retry-After` around 1,800 seconds. Both lanes used the shared Claude Code login through `run_cell.claude_limits` in `Driver.ready()`. Each lane retried every 60 seconds while holding. Both held for about 3.5 hours.

Stopping both lanes for 20 minutes still yielded a 429. After 31 minutes with both stopped, one read by the lead's probe (`.devlyn-consult-harness-vs-bare-20261129/review-loop/usage_probe.py`) returned 200. After restart, the Claude lane dispatched one cell and the Codex lane's next usage read returned 429.

On a usage 429, the receiving lane keeps its deadline in memory and atomically publishes the UTC `not_before` timestamp and `retry_after_seconds` in `output/claude-usage-wait.json`. The longest valid Retry-After value wins. Decimal seconds count from receipt. A complete HTTP date with an explicit timezone supplies an absolute deadline. If no value qualifies, the wait is 15 minutes. All waits are bounded to 60 seconds through 6 hours.

Each lane checks for the deadline before the profile request and again before the final quota checks. A future deadline holds the lane. A faulty file produces a diagnostic and the lane continues under its own deadline and normal readiness rules. If publication fails, the receiving lane records the failure and still waits. Reads can overlap before either lane publishes a 429 or once a wait expires.
