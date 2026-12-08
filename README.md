# mcp-server-aws-cost

[![CI](https://github.com/kanokHossain/mcp-server-aws-cost/actions/workflows/ci.yml/badge.svg)](https://github.com/kanokHossain/mcp-server-aws-cost/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A read-only [Model Context Protocol](https://modelcontextprotocol.io) server that lets an AI
assistant answer questions about your AWS spend. It wraps AWS Cost Explorer and AWS Budgets
behind eight focused tools: breakdowns by service, account or tag, month-to-date comparison,
month-end forecast, the biggest cost changes between two periods, cost anomalies and budget
status. Every tool is read-only, inputs are validated before any AWS call is made, results
are compact JSON with rounded amounts and a currency, and responses are cached in memory
because each Cost Explorer request is billed by AWS. It works with any MCP client that can
launch a local stdio server, such as Cursor or VS Code.

## Contents

- [Example questions](#example-questions)
- [Tools](#tools)
- [How it works](#how-it-works)
- [Install](#install)
- [Connect an MCP client](#connect-an-mcp-client)
- [IAM setup](#iam-setup)
- [What it costs to use](#what-it-costs-to-use)
- [Configuration](#configuration)
- [Security](#security)
- [Development](#development)
- [Roadmap](#roadmap)
- [License](#license)

## Example questions

The answers below are illustrative and based on sample data. The assistant phrases its own
answer from the tool output.

**"How does this month compare with last month so far?"**

> Month to date (1 to 9 December) you have spent 1,202.27 USD, compared with 986.26 USD for
> the same nine days of November: up 216.01 USD (21.9%). Almost all of the increase is
> Amazon EC2 compute (+211.35 USD, +33.5%); AWS Lambda rose 7.47 USD. RDS and CloudFront
> were slightly lower. November in full came to 3,324.50 USD.

**"What will we end up paying this month?"**

> AWS forecasts a December total of about 3,950 USD (80% interval 3,780 to 4,120 USD),
> roughly 19% above November. About 1,200 USD of that is already spent.

**"Which services grew the most last month?"**

> November was 3,324.50 USD against 2,870.10 USD in October (+454.40 USD). The largest
> increases were EC2 compute (+390.22 USD) and RDS (+41.50 USD). The top drivers overall
> were EC2 (64%), RDS (24%) and S3 (7%).

**Other questions that map to a single tool call:**

- "Break down last quarter's cost by linked account."
- "How much did each `Environment` tag value cost in November? How much is untagged?"
- "Were there any cost anomalies in the last 30 days over 50 dollars? What caused them?"
- "Are any of our budgets over or forecast to go over?"
- "Show daily cost by service for the last two weeks, using amortized cost."

Example tool output (`compare_month_to_date`, `top_n: 3`, shortened):

```json
{
  "metric": "UnblendedCost",
  "currency": "USD",
  "month_to_date": { "start": "2026-12-01", "end": "2026-12-09", "total": 1202.27 },
  "last_month_same_period": { "start": "2026-11-01", "end": "2026-11-09", "total": 986.26 },
  "last_month_full": { "start": "2026-11-01", "end": "2026-11-30", "total": 3324.5 },
  "change": { "amount": 216.01, "pct": 21.9 },
  "top_increases": [
    {
      "name": "Amazon Elastic Compute Cloud - Compute",
      "before": 631.2,
      "after": 842.55,
      "change": 211.35,
      "change_pct": 33.5
    }
  ],
  "top_decreases": [
    {
      "name": "Amazon Relational Database Service",
      "before": 243.7,
      "after": 241.18,
      "change": -2.52,
      "change_pct": -1.0
    }
  ],
  "note": "Cost data for the most recent day is usually incomplete.",
  "summary": "Month to date (2026-12-01 to 2026-12-09): 1,202.27 USD vs 986.26 USD for 2026-11-01 to 2026-11-09 (+216.01 USD). Last month in full: 3,324.50 USD.",
  "cost_explorer_requests": 2
}
```

`cost_explorer_requests` is the number of billable Cost Explorer requests the answer needed.
It is `0` when the answer came from the cache.

## Tools

All dates are inclusive and in `YYYY-MM-DD` (UTC). Future end dates are clamped to today.
Every tool is annotated `readOnlyHint: true` and `destructiveHint: false`.

| Tool | What it answers | Main inputs (all optional unless noted) | Default period | Cost Explorer requests |
| --- | --- | --- | --- | --- |
| `get_cost_by_service` | Cost per AWS service, ranked, with share of total | `start_date`, `end_date`, `granularity` (`MONTHLY`/`DAILY`), `metric`, `top_n` | Month to date | 1 |
| `get_cost_by_account` | Cost per linked account, with account names | same as above | Month to date | 1 |
| `get_cost_by_tag` | Cost per value of one cost allocation tag, including `(untagged)` | `tag_key` (required), plus the inputs above | Month to date | 1 |
| `compare_month_to_date` | This month so far vs the same days last month, last month in full, services that moved most | `metric`, `top_n` | Current and previous month | 2 |
| `get_cost_forecast` | Projected month-end total: actual to date plus AWS forecast, with a prediction interval | `metric`, `prediction_interval_level` (51 to 99) | Current month | 2 |
| `get_top_cost_changes` | Biggest increases, decreases and top drivers between two periods | `base_start`, `base_end`, `compare_start`, `compare_end`, `group_by` (`SERVICE`, `LINKED_ACCOUNT`, `REGION`, `USAGE_TYPE`, `INSTANCE_TYPE`), `metric`, `top_n` | Last full month vs the month before | 2 |
| `get_cost_anomalies` | Anomalies from AWS Cost Anomaly Detection, with impact and root causes | `start_date`, `end_date`, `min_impact`, `max_results` | Last 30 days | 1 |
| `get_budgets_status` | Every budget's limit, actual, forecast and status (`OVER_BUDGET`, `FORECAST_OVER`, `OK`) | none | Budget's own period | 0 |

Request counts assume a single page of results. Cost Explorer paginates large results, and
each extra page is another request. `DAILY` granularity is limited to 93 days per query to
keep answers small. When only `compare_start` and `compare_end` are given to
`get_top_cost_changes`, the base period is the same number of days immediately before.

`metric` is one of `UnblendedCost`, `AmortizedCost`, `BlendedCost`, `NetUnblendedCost` or
`NetAmortizedCost`. If omitted, the server default is used (see [Configuration](#configuration)).

## How it works

```mermaid
flowchart LR
    A["AI assistant<br/>(any MCP client)"] -- "MCP over stdio" --> B["mcp-server-aws-cost<br/>(local process)"]
    B --> C{"In-memory<br/>TTL cache"}
    C -- "hit" --> B
    C -- "miss" --> D["boto3<br/>(local credentials)"]
    D -- "HTTPS, read-only calls" --> E["AWS Cost Explorer<br/>GetCostAndUsage, GetCostForecast, GetAnomalies"]
    D -- "HTTPS, read-only calls" --> F["AWS Budgets<br/>DescribeBudgets"]
```

The MCP client starts the server as a child process and talks to it over stdin and stdout.
The server resolves AWS credentials locally with boto3, calls the read-only APIs, follows
pagination, and turns AWS responses into short JSON with a one-line `summary`. AWS errors
such as missing permissions or unavailable data become clear tool errors the assistant can
explain, instead of stack traces.

## Install

Requirements: Python 3.10 or later and AWS credentials that boto3 can find (a named profile,
IAM Identity Center/SSO, environment variables or an instance role).

The package is not yet published to PyPI, so install it from GitHub.

With [uv](https://docs.astral.sh/uv/) (no permanent install needed; `uvx` runs it in an
isolated environment):

```bash
uvx --from git+https://github.com/kanokHossain/mcp-server-aws-cost mcp-server-aws-cost
```

With pip:

```bash
pip install git+https://github.com/kanokHossain/mcp-server-aws-cost
mcp-server-aws-cost
```

Either command starts the server on stdio and waits for an MCP client, so on its own it
prints nothing. You normally let your MCP client start it, as shown below. Once the package
is on PyPI, the shorter `uvx mcp-server-aws-cost` and `pip install mcp-server-aws-cost`
will work too.

## Connect an MCP client

Replace `billing-readonly` with the AWS profile that has the [IAM policy](#iam-setup)
attached. If your client cannot find `uvx`, use its absolute path (run `which uvx`).

### Any MCP client (standard `mcpServers` format)

Most MCP clients read a JSON file with an `mcpServers` object. Add this entry:

```json
{
  "mcpServers": {
    "aws-cost": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/kanokHossain/mcp-server-aws-cost",
        "mcp-server-aws-cost"
      ],
      "env": {
        "AWS_PROFILE": "billing-readonly",
        "AWS_COST_MCP_CACHE_TTL": "3600"
      }
    }
  }
}
```

If you installed with pip into a virtual environment, use the script directly:
`"command": "/path/to/venv/bin/mcp-server-aws-cost"` with `"args": []`.

### Cursor

Add the server to `~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` in a project:

```json
{
  "mcpServers": {
    "aws-cost": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/kanokHossain/mcp-server-aws-cost",
        "mcp-server-aws-cost"
      ],
      "env": {
        "AWS_PROFILE": "billing-readonly"
      }
    }
  }
}
```

### VS Code

Add the server to `.mcp.json` in the root of your workspace:

```json
{
  "mcpServers": {
    "aws-cost": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/kanokHossain/mcp-server-aws-cost",
        "mcp-server-aws-cost"
      ],
      "env": {
        "AWS_PROFILE": "billing-readonly"
      },
      "tools": ["*"]
    }
  }
}
```

To add it to your VS Code user profile instead, run:

```bash
code --add-mcp '{"name":"aws-cost","type":"stdio","command":"uvx","args":["--from","git+https://github.com/kanokHossain/mcp-server-aws-cost","mcp-server-aws-cost"],"env":{"AWS_PROFILE":"billing-readonly"}}'
```

Client configuration formats change over time; if something does not load, check your
client's MCP documentation for the current file location.

## IAM setup

The server needs only the read actions in [`iam-policy.json`](iam-policy.json):

| Action | Used by |
| --- | --- |
| `ce:GetCostAndUsage` | All cost breakdowns, comparisons and the actual-to-date part of the forecast |
| `ce:GetCostForecast` | `get_cost_forecast` |
| `ce:GetAnomalies` | `get_cost_anomalies` |
| `budgets:ViewBudget` | `get_budgets_status` (`DescribeBudgets`) |

`sts:GetCallerIdentity`, used to find the account ID for Budgets, needs no permission.

1. Create a dedicated IAM role or user for this server (or an IAM Identity Center permission
   set) and attach the policy:

   ```bash
   aws iam create-policy \
     --policy-name McpServerAwsCostReadOnly \
     --policy-document file://iam-policy.json
   ```

2. Configure a local profile for it (for example `billing-readonly`) and set `AWS_PROFILE`.
3. Cost Explorer must be enabled for the account. Run it from the management (payer)
   account to see all linked accounts.
4. To use `get_cost_by_tag`, activate the tag as a cost allocation tag in the Billing
   console. To use `get_cost_anomalies`, create at least one anomaly monitor.

Leave out the actions for tools you do not want to use. The affected tool then returns a
clear "Access denied" message naming the missing action; the other tools keep working.

## What it costs to use

The Cost Explorer API is not free. According to the
[AWS Cost Explorer pricing page](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/),
each API request on your primary billing view costs **$0.01**. The
[Cost Explorer API best practices](https://docs.aws.amazon.com/cost-management/latest/userguide/ce-api-best-practices.html)
note that you are charged per paginated request and recommend a caching layer, because
AWS billing information is updated up to three times a day.

This server keeps costs low and visible:

- **Caching.** Every AWS response is cached in memory for `AWS_COST_MCP_CACHE_TTL` seconds
  (default 3600). Asking the same question again within the hour costs nothing. The cache
  lives only in the server process and is cleared when the client restarts it.
- **Few requests per question.** Each tool needs one or two requests (see the
  [tools table](#tools)), for example `compare_month_to_date` gets two months of data by
  service in a single request.
- **Validation first.** Bad dates or arguments are rejected before any AWS call.
- **Transparency.** Every result reports `cost_explorer_requests`.
- **Bounded pagination.** At most 20 pages are fetched per query.

As a rough guide, a working session of 20 questions that average 1.5 uncached requests each
costs about $0.30. Budgets reads are not Cost Explorer requests; the
[AWS Budgets pricing page](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/)
lists charges for action-enabled budgets beyond the first two and for budget reports, not
for viewing budgets. Prices can change, so check the pricing pages for current figures.

## Configuration

All settings are environment variables, usually set in the `env` block of your MCP client
configuration.

| Variable | Default | Description |
| --- | --- | --- |
| `AWS_PROFILE` | (boto3 default chain) | Named AWS profile to use. If unset, boto3 uses environment credentials, SSO cache, or an instance role. |
| `AWS_REGION` | `us-east-1` | Region for the boto3 clients (falls back to `AWS_DEFAULT_REGION`). Cost Explorer and Budgets use a single global endpoint in the commercial partition, so this rarely needs changing. |
| `AWS_COST_MCP_CACHE_TTL` | `3600` | Cache lifetime in seconds. `0` disables caching. |
| `AWS_COST_MCP_METRIC` | `UnblendedCost` | Default cost metric: `UnblendedCost`, `AmortizedCost`, `BlendedCost`, `NetUnblendedCost` or `NetAmortizedCost` (case-insensitive; `AMORTIZED_COST` also works). |
| `AWS_COST_MCP_CURRENCY` | `USD` | Currency label used when AWS does not return a unit (for example in anomaly results). Amounts are never converted; Cost Explorer reports in your billing currency. |

Use `AmortizedCost` if you have Savings Plans or Reserved Instances and want upfront fees
spread across the period. An invalid value stops the server at startup with a clear message.

## Security

- **Read-only by design.** The code calls only `GetCostAndUsage`, `GetCostForecast`,
  `GetAnomalies`, `DescribeBudgets` and `GetCallerIdentity`. There is no code path that
  creates, changes or deletes anything, and the IAM policy grants nothing else.
- **No credentials leave your machine.** boto3 resolves credentials locally and signs
  requests to AWS. The server never reads credential values into tool output or logs.
- **Local transport only.** The server speaks MCP over stdio to the client that launched it
  and opens no network port.
- **Your cost data goes to your MCP client.** Tool results are passed to the assistant and
  model you use. Treat them like any billing report.
- **Least privilege.** Use a dedicated profile with [`iam-policy.json`](iam-policy.json)
  rather than billing-admin or administrator credentials.

See [SECURITY.md](SECURITY.md) to report a vulnerability.

## Development

```bash
git clone https://github.com/kanokHossain/mcp-server-aws-cost.git
cd mcp-server-aws-cost
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

ruff check .
ruff format --check .
pytest
```

The tests make no AWS calls. They use botocore's `Stubber` to return canned Cost Explorer,
Budgets and STS responses and check the exact request parameters, including the conversion
from inclusive dates to Cost Explorer's exclusive end date. They cover every tool, date
defaults and validation, caching, pagination and error handling (access denied, data
unavailable, throttling, expired credentials). Server tests use the MCP SDK's in-memory
`Client` to list and call tools, and start the real server over stdio to check that it
lists its tools without AWS credentials.

Project layout:

```text
src/mcp_server_aws_cost/
  server.py   MCP server and tool registration
  tools.py    Cost analysis behind each tool
  aws.py      boto3 wrapper: pagination, caching, error translation
  cache.py    Thread-safe in-memory TTL cache
  dates.py    Date parsing, defaults and validation
  config.py   Environment configuration
tests/        pytest suite (botocore Stubber, in-memory MCP client)
```

CI runs ruff and pytest on Python 3.10, 3.11, 3.12 and 3.13 for every push and pull request.

## Roadmap

- Publish to PyPI so `uvx mcp-server-aws-cost` works without the `--from` argument.
- Optional filters (service, account, region) on the breakdown tools.
- Savings Plans and Reserved Instance coverage and utilization tools.
- Support for custom billing views (`BillingViewArn`).
- Optional on-disk cache shared between client restarts.

## License

MIT © Kanok Hossain. See [LICENSE](LICENSE).
