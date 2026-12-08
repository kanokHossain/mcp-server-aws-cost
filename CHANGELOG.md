# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project follows
[Semantic Versioning](https://semver.org/).

## 0.1.0 - 2026-12-09

### Added

- Read-only MCP server built on the official MCP Python SDK (`MCPServer`), served over stdio.
- Tools: `get_cost_by_service`, `get_cost_by_account`, `get_cost_by_tag`,
  `compare_month_to_date`, `get_cost_forecast`, `get_top_cost_changes`,
  `get_cost_anomalies` and `get_budgets_status`.
- Input validation with inclusive `YYYY-MM-DD` dates and sensible defaults.
- In-memory TTL cache for AWS responses, and a per-answer count of billable
  Cost Explorer requests.
- Configuration through `AWS_PROFILE`, `AWS_REGION`, `AWS_COST_MCP_CACHE_TTL`,
  `AWS_COST_MCP_METRIC` and `AWS_COST_MCP_CURRENCY`.
- Least-privilege `iam-policy.json`.
- Test suite using botocore `Stubber` and the SDK's in-memory client; CI on Python 3.10 to 3.13.
