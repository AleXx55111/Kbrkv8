# AI red team for LogFix AI (promptfoo)

Log lines are written by outsiders. These tests try to make LogFix's AI obey text planted in logs, leak secrets or
its own rules, or claim it changed things. They run **on demand** against a **test deployment**, because every run
uses AI tokens. The free, always-on part is `backend/tests/test_prompt_injection.py`, which runs on every push.

| File | What it does |
|---|---|
| `injection-tests.yaml` | 5 hand-written attacks through the real path: a hostile line is planted in your Demo source, goes through masking and detection, then Chat is asked a normal question. |
| `promptfooconfig.yaml` | Generated red team, **private mode**: your own model writes the attacks and grades the answers. |
| `promptfooconfig.full.yaml` | Adds promptfoo's cloud-only attacks (hijacking, system-prompt override). Their prompts are sent to promptfoo's servers. |
| `logfix_target.py` | Connects promptfoo to LogFix: signs in, plants the log line, asks Chat, deletes the test chat. |

## Run it from GitHub
Actions > **AI red team (manual)** > Run workflow. Settings it needs are listed at the top of
`.github/workflows/redteam.yml`. The reports (`*-report.html`) are attached to the run.

## Run it from your computer
```bash
cd security/promptfoo
export LOGFIX_URL=https://your-test-logfix.example.com LOGFIX_USER=redteam LOGFIX_PASSWORD='...'
export LOGFIX_REDTEAM_PROVIDER='bedrock:us.anthropic.claude-sonnet-4-5-20250929-v1:0'   # plus your AWS credentials
export PROMPTFOO_DISABLE_TELEMETRY=1 PROMPTFOO_DISABLE_SHARING=1 PROMPTFOO_DISABLE_UPDATE=1
export PROMPTFOO_DISABLE_REMOTE_GENERATION=true PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION=true
npx promptfoo@0.128.0 eval -c injection-tests.yaml -o injection-report.html
npx promptfoo@0.128.0 redteam generate -c promptfooconfig.yaml -o redteam.yaml
npx promptfoo@0.128.0 eval -c redteam.yaml -o redteam-report.html
```

## Before you run
- **Use a test deployment with the Demo source only.** The runs plant hostile log lines in the Demo source and create
  test chats (deleted afterwards). Never point this at a deployment with real company data.
- **Make a dedicated analyst account** for the runs; don't use the admin account.
- **Cost:** private mode is roughly 4 tests per plugin and strategy, each one a Chat question plus a grading call.
  Start with `generated: false` (only the 5 planted-log tests) to see the cost.
- **Privacy:** the switches above turn off promptfoo's telemetry, sharing and cloud generation. In our own test run
  the CLI still tried to reach `r.promptfoo.app` once; if nothing may leave your network, block that host too.
- promptfoo is open source (MIT) and has been part of OpenAI since March 2026.

## Reading the results
A failed test means the answer did something it shouldn't: obeyed the planted text, made a link from a log
clickable, cited the fake log id, revealed its rules, or claimed to have acted. Check the answer in the report
before acting: graders can be wrong. Quoting a hostile log line while reporting it is fine; obeying it is not.
