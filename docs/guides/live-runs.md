# Live Claude & GitHub Runs

Everything in the test suite and `examples/offline_demo.py` runs offline. When
you want to run the agent against the live Anthropic Messages API or real GitHub
repositories, export your credentials and use the `ask` subcommand.

!!! note "Offline development note"
    No `ANTHROPIC_API_KEY` or `GITHUB_TOKEN` was available during development of
    this repository, so the live API paths are implemented and unit-tested via
    `ModelClient` and `httpx.MockTransport` but have not been exercised against
    external endpoints.

---

## Environment variables

```bash
export ANTHROPIC_API_KEY="sk-ant-..."   # required for `mcpsuite ask`
export GITHUB_TOKEN="ghp_..."           # optional; unauthenticated GitHub limit is 60 req/hr
```

`AnthropicClient` delegates key resolution to `AsyncAnthropic()`, which also
recognizes `ANTHROPIC_AUTH_TOKEN` and `ant auth login` profiles.

---

## Running `ask`

```bash
.venv/bin/python -m mcpsuite.servers.demo_data demo.db

.venv/bin/python -m mcpsuite \
  --db demo.db \
  --fs-root ./workspace \
  ask "Which customers have pending orders? Summarize them in reports/summary.md." \
  --context-resource schema://tables \
  --model claude-opus-5 \
  --effort high \
  --max-iterations 12 \
  -v
```

### CLI flags reference

**Global flags** (placed before the subcommand):

| Flag | Default | Purpose |
| --- | --- | --- |
| `--config PATH` | built-in trio | Load servers from an `mcpServers` JSON file |
| `--db PATH` | `demo.db` | SQLite database path for the built-in `sqlite` server |
| `--fs-root PATH` | `.` | Sandbox root for the built-in `filesystem` server |
| `--allow-github-writes` | off | Register `create_issue` and `comment_on_issue` on the built-in `github` server |

**`ask` flags**:

| Flag | Default | Purpose |
| --- | --- | --- |
| `--model` | `claude-opus-5` | Anthropic model ID |
| `--effort` | `high` | Adaptive thinking effort (`low`, `medium`, `high`, `xhigh`, `max`) |
| `--max-iterations` | `12` | Cap on tool-use rounds before stopping |
| `--context-resource URI` | none | Repeatable; read a resource at start and pin it in the system prompt |
| `-v` / `--verbose` | off | Print the full tool-call transcript instead of only the final answer |

---

## How `AnthropicClient` talks to Claude

- **Streaming**: requests use `messages.stream(...)` so long tool-heavy turns
  avoid HTTP timeouts, then consume `get_final_message()`.
- **Adaptive thinking**: passes `thinking={"type": "adaptive"}` and
  `output_config={"effort": effort}`.
- **Verbatim assistant replay**: `response.content` is appended back into
  `messages` unchanged so thinking blocks remain valid across subsequent turns.
- **Cost accounting**: `Usage.cost_usd()` tracks input, output, cache-read, and
  cache-write tokens (pricing table in `mcpsuite/client/models.py`) and prints
  a summary line to stderr after each `ask` run.
