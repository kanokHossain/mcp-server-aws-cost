# Security Policy

## Supported versions

Only the latest released version receives security fixes.

| Version | Supported |
| ------- | --------- |
| 0.1.x   | Yes       |

## Reporting a vulnerability

Please do not open a public issue for security problems.

Report privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability** (https://github.com/kanokHossain/mcp-server-aws-cost/security/advisories/new).

Include a description, steps to reproduce, and the impact you expect. You can expect an
initial response within seven days. Once a fix is available, the advisory will be published
with credit to the reporter unless you prefer to stay anonymous.

## Design notes relevant to security

- The server only calls read APIs: `ce:GetCostAndUsage`, `ce:GetCostForecast`,
  `ce:GetAnomalies`, `budgets:ViewBudget` (through `DescribeBudgets`) and
  `sts:GetCallerIdentity`. It has no code path that creates, changes or deletes AWS resources.
- Credentials are resolved by boto3 on the local machine (profile, SSO, environment or
  instance role). The server never reads, logs or returns credential values.
- The server talks to the MCP client over stdio only; it opens no network listener.
- Cost data is sent to whichever MCP client and model you connect. Treat it with the same
  care as any billing report.
- Use the least-privilege policy in [`iam-policy.json`](iam-policy.json) instead of broad
  billing or administrator permissions.
