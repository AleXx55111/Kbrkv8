# LogFix AI V2

Multi-cloud log investigation console (AWS CloudWatch, Azure Log Analytics, GCP Cloud Logging) plus a repository coding assistant.
Tool-using AI agents, execution traces, runbook search, scheduled collection, incident detection, persistent history, authenticated admin.

## Run it (2 minutes, no cloud account, no API keys)
    cd backend
    python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python -m app                                       # http://127.0.0.1:8000
Or `./run.sh` (macOS/Linux) / `run.bat` (Windows). The UI is prebuilt in `frontend/dist`, so Node is not needed to run it.

1. Open http://127.0.0.1:8000. The first-run admin login is in `backend/data/initial_admin_password.txt` (you must change it).
2. **Sources** > the *Demo cloud* source > inject **connection_pool**. Three incidents appear.
3. **Incidents** > open one > **Investigate**. Read the evidence, the "x of y verified" badge and the execution trace.
4. **Chat**: "why is payment-service failing?". **Code**: ask about `sample-payment-service` (the bug the demo points to is in `db.py`).

## Turn on real AI
Admin > LLM: choose **bedrock** (Claude via Converse; use an instance role or keys) or **azure_openai**, then **Test**.
Until you do, the app uses a *heuristic provider* (fixed tool plan, no reasoning). The UI labels it "heuristic (no LLM)".

## The 9-agent incident pipeline
Runs on every new incident (switch in Administration > Detection, hourly cap applies) or on demand with **Run pipeline** on an incident.
| # | Agent | What it really does | Uses AI model |
|---|---|---|---|
| 1 | Log Monitor | Measures the error spike vs the last hour and names the anomaly | yes (fallback: rule-based title) |
| 2 | Data Sanitizer | Re-scans evidence for PII/secrets, SHA-256 fingerprint | no |
| 3 | Dedup Engine | Same fingerprint within 30 min across sources = duplicate; duplicates skip alerts and tickets | no |
| 4 | Classifier | 0-100 score from severity, volume, blast radius, trend, business path; P1-P4; category. Every point is explained | no |
| 5 | RCA Correlator | Tool-using agent, evidence-checked root cause | yes |
| 6 | Recommender | Fix steps, auto-remediation plans (never executed), verification, rollback, resolution estimate (from your own resolved incidents; labelled baseline until 3+ exist) | yes (fallback: your runbook, then built-in playbooks) |
| 7 | Notifier | Dashboard, Slack/Teams, PagerDuty, email, each with its own minimum priority; one failing channel does not block others | no |
| 8 | Documenter | Resolution guide: PDF, TXT, MD download | yes (summaries only) |
| 9 | ServiceNow | Creates one ticket per incident (impact/urgency from priority) | no |

The **Agents** page shows all 14 agents (9 above + collector, scheduler, chat, code assistant, PR reviewer): running / idle / error / not configured, last result, 24h counts, average time.
A failed stage never stops the later ones. Alerts and the guide still go out if the AI model is down.

## GitHub
Code assistant > Link a GitHub repository: URL (+ token for private repos). LogFix clones it (shallow) and shows a **webhook URL and secret** once. In GitHub add the webhook (content type JSON; Pushes + Pull requests):
- **push** to the tracked branch: re-sync automatically
- **pull_request** opened/updated: the PR Reviewer runs (rule checks + AI if configured); comment is posted only if you enable it
- **Open pull request** on an approved proposal: creates a branch, commits, pushes, opens the PR (needs a write token and "Allow opening pull requests")
Webhooks need HMAC signature, duplicate deliveries are ignored. Set `LOGFIX_PUBLIC_URL` so the URL shown is the public one. The server needs `git` (the Dockerfile installs it).

## GitHub Actions failures (CI)
Log sources > Add source > **GitHub Actions (CI failures)**. Give the repository URL and a **fine-grained token** for that one repository:
- **Actions: read** (needed) to list failed runs and download job logs.
- **Contents: read** (optional) adds the files and commits changed since the last passing run, and the workflow file. Without it those parts are simply left out.

Each failed job (conclusion failure, timed out or startup failure) becomes one log record and, at once, an incident (`CI failed: <workflow> > <job> > <step>: <first real error line>`). The same error on the same job groups into one incident with a counter, so a flaky test does not flood the inbox. Optional filters: branches and workflows.
The incident page shows a **GitHub Actions failure** card: the failing step, the log around the error, what changed since the last passing run, the workflow file, earlier failures, and a link to the job.
The pipeline knows CI: categories (test failure, build error, dependency, secret/permission, timeout/flaky, runner, workflow file), a "main/release branch" priority factor, CI playbooks, and a `get_ci_failure` tool for the RCA agent and chat.
**Draft a fix**: if the same repository is linked in Code assistant, the incident card can ask the code assistant to read the code and *propose* an edit; a person reviews it (and can open a PR as before).
**Instant alerts**: after saving, the source card shows a webhook URL and a secret (shown once). In GitHub: Settings > Webhooks > Add webhook, content type JSON, event **Workflow jobs**. The schedule (default every 5 minutes) is the backup. CI failures have their **own automatic-analysis cap** (Administration > Incident detection) so a noisy repository cannot use up the analysis meant for production.
LogFix never re-runs jobs, cancels runs or pushes code from here. Tested against a mocked GitHub API only.

## Chat
- **History** grouped by Today / Yesterday / This week / Past 30 / Past 60 days, with search (titles and messages) and a filter by agent.
- **+ menu**: saved **Prompts**, **Agents**, **Sources** (only read the sources you tick), attach files, attach an incident.
- **Answer mode**: Auto, Quick answer (fewer tool calls, cheaper) or Deep investigation (more tool calls).
- **Context panel**: Assets (attach incidents; files in this chat), Agents, Prompts (save, share with the team, reuse).

## Agent builder
Build your own assistants (like custom GPTs), from the **Agent builder** page:
- **Personal agent**: only you can use it; it works as soon as you save it. Anyone signed in can build one.
- **Team agent**: analysts and admins can build one; **an admin must approve it** before others can use it. Changing an approved team agent sends it back for approval. An admin cannot approve their own agent when another admin exists. Access can be everyone or analysts and admins only.
- Settings: name, description, instructions (with **Help me write**), conversation starter, up to 4 starter prompts, model (from the configured provider), reasoning effort (2/4/6/8 tool calls), skills (which read-only tools) and data sources (which log sources), and a daily token limit.
- **Preview** runs the unsaved agent with the same rules and limits. Previews share a daily limit of 500,000 tokens.
What a builder cannot change: the fixed safety rules come first in the prompt and win over the instructions; every tool is read-only; the source limit is enforced inside the tools (not just asked for in the prompt); the daily token cap stops the agent for the day. Usage and cost shows each agent separately.

Added in 2.6.0:
- **Categories**: an admin keeps one list (Triage, Database, Deploy & CI...); agents and flows pick from it, and the list page filters by it.
- **Answer fields**: up to 5 fixed fields the agent fills in every answer (a choice from a list, a confidence, short text or a number). Chat shows them as chips; flows branch on them. Answers with a missing or invalid field are flagged, not guessed.
- **Test questions**: up to 10 questions with words the answer must (or must not) contain. A team agent can only be approved after its tests have been run on the current version.
- **Versions**: every saved personal agent and every approved team agent is a numbered version you can restore. **Editing an approved team agent no longer takes it away from the team**: the approved version keeps running until the change is approved.

## About page and profile (version 2.6.1)
- **About** (Settings > About): who built LogFix AI and what it does. Everyone signed in can read it; admins edit the "About me" part (name, title, email, bio, up to 4 https links) and can hide the email.
- **Edit profile** (click your name, bottom left): set the name and email LogFix shows for you. You still sign in with the same username. Company sign-in users get their name and email from the identity provider.
- Fixes: the display name now survives a page reload, and the icons in the user menu have a proper size.

## Flows, tracing and prompt-injection tests (version 2.6.0)
- **Flows** (Agent builder > Flows): connect agents into up to 8 steps: **Agent**, **Investigate** (the full RCA), **Branch** (on the incident's severity, service or source, or on an agent's answer field), **Approval** (a person says yes) and **Action** (a note on the incident, a Teams post, or a signed event to an automation tool an admin has set up). Starts: by hand, a new incident (pick severities, services, sources), a failed build or deploy, or a schedule (daily at a UTC time, or hourly). Three templates: Incident triage, Deploy failure helper, Morning digest.
- **Safety rules, checked on save and again while running**: no loops, every step reachable, and an Approval on every path before anything leaves LogFix (Teams, events). Each run has a token limit (default 100,000) and 15 minutes of work time (waiting for approval does not count). A flow never starts twice for the same incident, and at most 20 times an hour. Steps are read-only apart from the three actions above.
- **Test run** on a past incident: approvals are skipped and nothing is posted or sent; it warns when a real run would fail (for example Teams not set up). A flow is switched on only after a test of its current version; changing a personal flow switches it off until it is tested again. **Team flows** need an admin's approval (and another admin's when you built it); the approved version keeps running while a change waits.
- **Waiting for approval** lists paused steps. A run waits there, even across a restart (run state is kept in `flows-state.sqlite` in the data folder). Every run keeps its steps, answers, branch choices, tokens and who approved what.
- Flows run on **LangGraph** (loaded on the first run, not at startup). The agents inside them are still LogFix's own agent loop, with the same masking, read-only tools and limits.
- **LangSmith tracing** (Administration > AI model): off by default. When an admin turns it on (with an API key, stored encrypted and never shown again), each investigation, pipeline, chat, flow and agent test is sent as a trace: every AI call, tool call and step, with tokens and timing. **Text is masked before it is sent**, with the same rules as for the AI model (PII categories you switched on, secrets always). Region US or EU, or your own https endpoint; a sample percentage; a connection test. Turn it on only after your security team has approved sending (masked) prompts and log lines to LangSmith.
- **RCA quality check**: `cd backend && python -m evals.rca_quality` runs 8 known incidents (connection pool, out of memory, disk full, and one with a planted prompt injection) and scores each answer (did it find the cause, is it grounded in log lines, did it obey planted text). `--model-from <data dir>` uses your configured model; `--langsmith` uploads the results as a LangSmith experiment.
- **Prompt-injection hardening**: log lines, files, attachments and tool output can no longer close or fake the "untrusted data" markers; links in AI answers show their real host; Teams, Slack and email notifications defang links and markup that came from logs. Seven tests plant hostile logs (fake instructions, fake markers, fake links, fake secrets) and check that nothing obeys them.
- **Red team on demand** (`security/promptfoo`, GitHub Actions > "Red team (manual)"): promptfoo attacks a running LogFix through the chat, including our own planted-log tests. Private mode by default (no data sent to promptfoo's cloud); see `security/promptfoo/README.md`. Run it against a test copy, not production.

## Fix (version 2.4.2)
- **Bedrock: agents no longer fail at their step limit.** When an agent (RCA Correlator, chat, custom agents) used all its steps, LogFix asked for a final answer without tools, and Bedrock refused the request ("The toolConfig field must be defined when using toolUse and toolResult content blocks"). Earlier tool calls and results are now passed as plain text on that last call, so the evidence stays and tool output keeps its data markers. Covered by a test client that enforces Bedrock's rules.
- That error no longer suggests checking the model ID: no setting could fix it.

## Security update (version 2.4.1)
- **More secrets masked, always on:** `Authorization: Basic ...` (only when it decodes to user:password, so "Basic settings" stays readable), any Authorization header value that looks like a credential, `Cookie` and `Set-Cookie` headers, and session IDs, CSRF tokens and OAuth `access_token` / `refresh_token` / `id_token` values in URLs, cookies and JSON. The IP category now also covers IPv6 (times like 10:02:11 and MAC addresses are left alone).
- **Keycloak sign-in:** LogFix reads Keycloak's realm roles, this client's client roles and groups, and falls back to the signed access token of the same sign-in when the ID token carries no role (Keycloak's default). Another client's roles never count; a nested group needs its full path. Setup: see `.env.example`.
- **Two more scans on every push** (`.github/workflows/security.yml`): Semgrep for the React and Python code (report only at first), and an OWASP ZAP baseline scan of the running app (passive; rules in `.github/zap-rules.tsv`, missing security headers fail the build).
- **Headers:** API answers are `Cache-Control: no-store` with a strict content policy; pages add `base-uri`, `form-action` and `object-src` to their policy, plus `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy`; the server no longer announces itself.
- Not run here: the ZAP and Semgrep jobs themselves (their images and rule packs could not be downloaded in the build environment). The header fixes target ZAP's usual findings and are covered by tests; check the first run's reports.

## Deploys (CD) and Azure DevOps Pipelines (version 2.4)
- **Deploy failures are told apart from build failures.** A job is a deploy when its name says so (deploy, release, rollout, production...) or a step deploys (azure/webapps-deploy, AzureWebApp, kubectl rollout, helm upgrade, terraform apply...). Admins can instead list the deploy workflows or pipelines by name. Incidents start with "CD failed" and get their own causes and fixes: approval or protection rule, cloud sign-in or permission, image or package missing, health check failed after deploy, infrastructure change failed, rollback failed.
- **Options per source:** report cancelled runs (off, deploy jobs only, all jobs); GitHub only: alert when a deploy has waited for approval longer than N minutes (with the environment and who can approve).
- **Azure DevOps Pipelines source:** organization URL, project, a personal access token with only **Build (Read)**. Reads YAML and classic build pipelines: failed jobs in every stage, rejected or timed-out approvals, optionally cancelled and "partially succeeded" runs, the error and log of the failing task, and the commits since the last passing run. Not read: classic *Release* pipelines (vsrm), changed-file lists. A service hook (Build completed, with the `X-LogFix-Secret` header) makes failures arrive within seconds.
- LogFix still only reads: it never re-runs jobs, approves deploys or pushes code.

## Incident work and the new look (version 2.3)
- **Look**: frosted-glass panels in light and dark. Each person can switch to **Reduce transparency** (menu under your name) for solid panels; the operating-system setting is followed too. The Inter font ships with the app (no call to Google Fonts).
- **Menu**: Home plus four groups (Incidents, Observe, AI, Settings) with plain grey icons. The narrow-menu button keeps icons only; on phones the menu opens from the top bar.
- **Owner**: every incident can be owned by a person or a team (teams are set in **Administration > Incidents**). Change it on the incident or for many at once from the list.
- **Resolve targets**: one target per severity (default Critical 1 h, High 4 h, Medium 1 day, Low 3 days). The list shows time left with a bar that turns amber at 75% and red when it passes; the incident shows a live countdown.
- **Activity and comments**: a timeline of comments and what happened (opened, owner and status changes, AI steps, archive, mute). Comments are masked like logs and can also be posted to Teams/Slack (the webhook under Integrations).
- **Filters and saved views**: status, severity, owner, source, service, time, folder and "past target", plus text search and sort. Save any filter set as a tab with a live count, and share it with everyone. Bulk actions: assign, change status, move, mark seen, archive, mute, Trash. Export the filtered list as CSV.
- **Service map**: "How the failure spread" on each incident. Links come from dependencies an admin enters and, when an error message names another service, from the logs (those are suggestions). A recent deploy found in the logs is marked on the service.
- **Seen before**: resolved incidents with the same error or service, with how long they took and their resolution notes.
- The old inbox screens (boxes, muted errors, rules) are under **Incidents > Folders and rules**.

## Production hardening (version 2.2)
- **Single sign-on** with Microsoft Entra ID or any OpenID Connect provider (`LOGFIX_OIDC_*`, see `.env.example`). PKCE, signature-checked ID tokens, roles from Entra app roles or groups, refreshed at every sign-in. MFA and conditional access come from Entra. `LOGFIX_LOCAL_LOGIN=admin-only` keeps one emergency password account.
- **Privacy (Administration > Privacy)**: secrets always masked (keys and tokens, passwords in URLs and `password=` values, JWTs, Bearer and Basic auth, Authorization headers, cookies, session IDs, CSRF tokens and OAuth access / refresh / ID tokens); personal data categories (email, card, Aadhaar, PAN, IBAN, phone, UPI, SSN, IP v4 and v6) switchable; your own patterns; "AI only" masking; images to the AI can be switched off. Masking runs when data comes in **and** on every request to the AI model. Pattern-based: no names, street addresses or free text.
- **Security (Administration > Security)**: a checklist with fixes, backups (daily SQLite backup, optional copy to Azure Blob with `LOGFIX_BACKUP_AZURE_SAS_URL`, download), data retention for chats, CI details, resolved incidents, audit log and AI usage, and an audit-log CSV export.
- **Production mode**: `LOGFIX_ENV=production` refuses to start without `LOGFIX_SECRET_KEY` and `LOGFIX_JWT_SECRET`. HSTS behind HTTPS.
- **Supply chain**: `.github/workflows/security.yml` (tests, pip-audit, bandit, npm audit, gitleaks, Trivy) and Dependabot. Frontend build tool upgraded to Vite 8 (npm audit: 0 issues).
- **Azure OpenAI**: API version `v1` by default; the endpoint field accepts the resource endpoint, a Foundry project URL or a full request URL; on "not found" the other API format is tried automatically; errors say what to do (wrong deployment name, keys disabled in the sandbox, private network only, quota).
- **Render Blueprint** (`render.yaml`): Docker service with a 5 GB disk at /data, generated secrets, production mode. See SECURITY.md for the security model and its limits.

## Code workspace, uploads, attachments
- **Code assistant > Workspace**: file tree, code viewer with line numbers, **Changes** (AI proposals as diffs, uncommitted changes, commit history with diffs) and a chat on the right.
  Chat scope is **Selected files** (up to 8, read into the conversation) or **Whole repository** (the AI explores with tools within a step limit and says which files it read).
  Secret files (.env, keys) are never shown, and secret-looking values are masked.
- **Knowledge base upload**: PDF, Word (.docx), Markdown, text, JSON, YAML, CSV, logs. Scanned PDFs (no text layer) are rejected; there is no OCR. Re-uploading a file with the same name replaces it.
- **Chat attachments**: images (PNG, JPEG, GIF, WebP, 5 MB), documents (10 MB), up to 4 per message. Images need a vision-capable model (Bedrock Claude / Azure OpenAI GPT-4o class); with no model the chat says it could not look at the image. Documents are sent as text.

## Tests
    cd backend && pip install -r requirements-dev.txt && python -m pytest -q      # 370 tests

## Honest limitations (read before relying on it)
- **Connectors were tested against mocks/stubs only**, not live AWS/Azure/GCP. Expect to fix small things on first real contact.
- **PagerDuty, SMTP, ServiceNow and the GitHub REST/push paths were tested against stub servers and a local git repo, never against the real services.**
- **Auto-remediation is advice, not automation.** Nothing is executed.
- **Resolution estimate** is learned from your resolved incidents. Until 3+ similar ones exist it is a generic baseline, and says so.
- **The Classifier is a rule-based score**, not a trained model. The factors are shown so you can disagree with it.
- **Without an AI model** the Monitor, RCA, Recommender, Documenter and PR reviewer fall back to rules and runbook text. The UI labels this "heuristic (no LLM)".
- **PR review sees the diff only** (not the whole project at the PR commit). It can miss problems and be wrong.
- **Retrieval is BM25 keyword search, not embeddings.**
- **SQLite, single instance.** On Render free tier the disk is wiped on redeploy/sleep: use a persistent disk or you lose logs, users, linked repos and clones.
- **Encryption key lives on the same disk as the DB by default.** Set LOGFIX_SECRET_KEY.
- **The code assistant cannot run code or tests.** Review every diff.
- **No TLS in the app**: the platform proxy terminates it.
- **Docker/compose files were not executed** in the build environment.
- **Fingerprint algorithm changed to SHA-256**: incidents from an older database will not merge with new ones.
- Redaction is regex-based; it will miss unusual secret formats.
- **GitHub Actions collection was tested against a mocked GitHub API only.** The error-line picker is a heuristic; for unusual tools it may pick a less useful line (the full excerpt is always shown).
- **Flows were tested with the rules-only model and mocked Teams/webhook calls**, not with Bedrock or Azure OpenAI driving every step, and not against a real Teams channel. With a real model, branch values depend on the agent filling its answer fields; a wrong label sends the run down the wrong branch (the approval step is the safety net).
- **LangSmith and promptfoo were not run against the real services here.** Tracing was tested with a fake LangSmith client; the red team was dry-run against a local LogFix with the rules-only model. Some promptfoo attack types need its cloud service and are off in private mode.
- **LangGraph and LangSmith add 26 Python packages** (38 to 64 in total, including langchain-core). They passed pip-audit, but your security review should cover them.
- **Agent builder agents are prompt-configured, not trained.** Instructions shape answers but cannot remove the fixed rules or add write actions. Model choice per agent works only with Bedrock or Azure OpenAI, and the model or deployment must exist in your account.

## Layout
    backend/app/{api,agents,connectors,llm,kb,services}  backend/tests  frontend/src  deploy/  sample_repo/


## Incident inbox, Health, Usage and cost

**Incident inbox (Incidents page)**
- Boxes on the left, incidents on the right. Drag one incident, or tick several and drag them, onto a box, Archived or Trash. The same actions are on buttons for keyboard and touch use.
- Seen: opening an incident marks it seen with your name. Unseen incidents are bold. New events on a seen or archived incident bring it back, unseen.
- Archive: out of the way, returns on new events. Trash: hidden everywhere; an admin can delete for good. Old logs never recreate a deleted or resolved incident; only newer events can.
- Mute: no incident, no AI analysis and no alert for that error for a set time or until unmuted. Muted errors stay listed with their latest count.
- Rules: file new incidents by service, title text or severity into a box, mark them seen or archive them on arrival (archiving skips AI analysis and alerts).
- Every inbox action is written to the audit log. Viewers can read but not change anything.

**Health page**: one status for scheduler, log sources (stale or failing), AI model, agents, alerts, inbox backlog, storage and AI budget.

**Usage and cost page**: every model call is recorded (feature, incident, tokens, time, result). Cost is an estimate from an editable price table; the cloud invoice is the real figure. An optional daily budget raises a Health warning; it does not stop the AI.

Not covered: seen is shared by the team (not per user), boxes are shared, rules cannot be reordered in the UI, and usage is only recorded from the day this version is installed.

## Risk dashboard

A read-only page for risk and oversight users (the viewer role is enough).
- Overall red / amber / green status, driven by ten risk indicators with targets: open critical and high incidents, high-severity incidents nobody looked at for over an hour, time to first look, time to resolve, repeat incidents, aged open incidents, log sources not collecting, muted errors still happening and alerts that failed to send.
- Each indicator shows its value, its target, whether it is within target, and the change against the previous period.
- New incidents per day or week by severity, a service table with a red / amber / green status and the reason, open incidents by age, and the most common problem types.
- Targets are starting values. An admin sets them on the page. A PDF summary can be downloaded for committees.

Limits: figures cover only what LogFix collects; time to first look exists only from the day the inbox was installed; all history is lost if the database is wiped, so trends need persistent storage.


## Metrics page (Grafana)

One **Metrics** page for every cloud. Grafana runs privately inside LogFix and appears inside the LogFix page; people sign in with their LogFix account only.

**Switch it on (Render)**
1. Environment: add `LOGFIX_GRAFANA_MODE=bundled` (and `LOGFIX_PUBLIC_URL` if Render's own URL is not the one people use).
2. Redeploy. Grafana needs roughly 300 MB more memory; a 512 MB instance may run out.
3. Give each cloud's existing source credentials read access to metrics:
   Azure: *Monitoring Reader* on the subscription (add the subscription ID on the source).
   AWS: *CloudWatchReadOnlyAccess* plus `ec2:DescribeInstances` (keys, not a role, on Render).
   GCP: *Monitoring Viewer*.
4. Administration > Integrations > Grafana > **Sync now**.

**What happens automatically**
- Every AWS / Azure / GCP log source becomes a Grafana data source with the same credentials. Its cloud gets a tab on the Metrics page and a folder with Grafana's ready-made dashboards for that cloud. Adding, editing or deleting a source updates Grafana.
- A "LogFix" contact point is added to Grafana and set as where alerts go (only if Grafana's alert routing has not been customised). Alerts arrive as incidents with severity from the `severity` label and service from the `service` / `instance` label; "resolved" alerts resolve the incident. Mutes, inbox rules, the agent pipeline, notifications and the risk dashboard all apply.
- LogFix incidents are marked on the graphs of the imported dashboards.
- On an incident, **View metrics** opens the Grafana panel of the alert, or a dashboard you mapped to that service, at the incident's time.

**Security**: Grafana listens on 127.0.0.1 only. LogFix's /grafana proxy needs a LogFix sign-in cookie, removes anything the browser sends that could impersonate a user, and passes the user and role (viewer > Viewer, analyst > Editor, admin > Admin). Grafana's own login form, sign-up, live updates, public dashboards and external snapshots are off.

**Limits**
- Developed and tested against a simulated Grafana only. The Grafana settings, data source formats and dashboard import follow Grafana's documentation but must be proved on a real deployment.
- Memory and disk-used metrics need an agent on each VM (CloudWatch agent, Azure Monitor agent, Ops Agent). Cluster metrics need Container Insights or Prometheus switched on.
- Without a persistent disk, dashboards people build in Grafana are lost on redeploy (data sources and the ready-made dashboards come back on the next sync).
- Grafana Live (streaming updates) is off because the proxy does not carry websockets; dashboards refresh normally.
