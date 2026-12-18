import { useState } from "react";
import { api } from "../api.js";
import { can, Card, CloudBadge, Empty, ErrorBox, Field, relTime, Spinner, useLoad } from "../ui.jsx";

const INTERVALS = [[0, "Manual only"], [30, "Every 30 seconds"], [60, "Every 1 minute"], [300, "Every 5 minutes"], [600, "Every 10 minutes"], [900, "Every 15 minutes"], [1800, "Every 30 minutes"]];

// Config + secret fields per cloud (mirrors backend connectors and SECRET_FIELDS).
const SCHEMA = {
  aws: {
    config: [
      { k: "region", l: "Region", ph: "us-east-1" },
      { k: "log_groups", l: "Log groups (one per line)", area: true, list: true, ph: "/logfix-ai/test-logs", full: true },
      { k: "filter_pattern", l: "CloudWatch filter pattern (optional)", ph: "ERROR" },
    ],
    secrets: [
      { k: "access_key_id", l: "Access key ID" },
      { k: "secret_access_key", l: "Secret access key" },
      { k: "session_token", l: "Session token (temporary credentials)" },
    ],
    note: "Leave the keys blank to use the server's IAM role or default AWS credentials (recommended on EC2). Grant logs:FilterLogEvents, logs:DescribeLogGroups and logs:DescribeLogStreams only. For the Metrics page also grant CloudWatch read (CloudWatchReadOnlyAccess) and ec2:DescribeInstances, and use keys, not a role, on Render.",
  },
  azure: {
    config: [
      { k: "workspace_id", l: "Log Analytics workspace ID" },
      { k: "tenant_id", l: "Tenant ID" },
      { k: "client_id", l: "App (client) ID" },
      { k: "subscription_id", l: "Subscription ID (optional, for Metrics)" },
      { k: "computer", l: "Computer / VM name (optional)", ph: "vm-logfix-demo" },
      { k: "kql", l: "Custom KQL (optional)", area: true, full: true, ph: "Use {since}, {until}, {limit}. Must return TimeGenerated, Computer, Message, Level, Proc." },
    ],
    secrets: [{ k: "client_secret", l: "Client secret" }],
    note: "The app registration needs the Log Analytics Reader role on the workspace. For the Metrics page also give it Monitoring Reader on the subscription.",
  },
  gcp: {
    config: [
      { k: "project_id", l: "Project ID" },
      { k: "filter", l: "Extra Cloud Logging filter (optional)", ph: 'resource.type="gce_instance"', full: true },
    ],
    secrets: [{ k: "service_account_json", l: "Service account JSON key", area: true }],
    note: "The service account needs the Logs Viewer role. For the Metrics page also give it Monitoring Viewer.",
  },
  demo: { config: [], secrets: [], note: "Simulated data. No cloud account is used." },
  github: {
    config: [
      { k: "repo_url", l: "Repository URL", ph: "https://github.com/owner/repo", full: true },
      { k: "branches", l: "Branches to watch (comma-separated, blank = all)", ph: "main, release" },
      { k: "workflows", l: "Workflows to watch (names or file names, blank = all)", ph: "CI, deploy.yml" },
      { k: "deploy_workflows", l: "Deploy workflows (blank = LogFix decides from job and step names)", ph: "deploy.yml, Release" },
      { k: "cancelled", l: "Report cancelled runs", options: [["off", "No"], ["deploy", "Deploy jobs only"], ["all", "All jobs"]] },
      { k: "approval_wait_minutes", l: "Alert when a deploy waits for approval longer than (minutes, 0 = never)", type: "number", ph: "0", min: 0, max: 10080 },
    ],
    secrets: [{ k: "token", l: "Access token (needed)", req: true, ph: "github_pat_..." }],
    note: "Covers build and deploy workflows. Deploy jobs (names like deploy or release, or steps like azure/webapps-deploy, kubectl or terraform apply) get deploy-specific causes and fixes. Use a fine-grained token for this one repository with \u201cActions: read\u201d (needed) and \u201cContents: read\u201d (optional: adds the files changed since the last passing run and the workflow file). LogFix only reads: it never re-runs jobs, approves deploys or pushes code. After saving, add the webhook shown on the card so failures arrive within seconds; the schedule below is the backup.",
  },
  azure_devops: {
    config: [
      { k: "org_url", l: "Organization URL", ph: "https://dev.azure.com/your-org", req: true },
      { k: "project", l: "Project", ph: "Shop", req: true },
      { k: "pipelines", l: "Pipelines to watch (names, blank = all)", ph: "shop-ci, shop-deploy" },
      { k: "branches", l: "Branches to watch (blank = all)", ph: "main, release/2026.1" },
      { k: "deploy_pipelines", l: "Deploy pipelines (blank = LogFix decides from stage, job and task names)", ph: "shop-deploy" },
      { k: "cancelled", l: "Report cancelled runs", options: [["off", "No"], ["deploy", "Deploy jobs only"], ["all", "All jobs"]] },
      { k: "partial", l: "Report runs that \u201cpartially succeeded\u201d", options: [["no", "No"], ["yes", "Yes"]] },
    ],
    secrets: [{ k: "pat", l: "Personal access token (needed)", req: true, ph: "Build (Read) scope only" }],
    note: "Reads YAML and classic build pipelines: failed jobs in build and deploy stages, and approvals that were rejected or timed out. Classic Release pipelines are not read. Create a personal access token with only the \u201cBuild (Read)\u201d scope, for this organization, and a short expiry. LogFix only reads: it never re-runs, approves or changes anything. After saving, add the service hook shown on the card so failures arrive within seconds.",
  },
};
const CLOUD_LABEL = { aws: "AWS CloudWatch Logs", azure: "Azure Log Analytics", gcp: "GCP Cloud Logging", github: "GitHub Actions (build and deploy failures)", azure_devops: "Azure DevOps Pipelines (build and deploy failures)", demo: "Demo (simulated)" };
const PIPELINE = new Set(["github", "azure_devops"]);

function emptyForm(cloud = "demo") {
  return { id: null, name: "", cloud, config: {}, secrets: {}, interval_seconds: 0, enabled: true, secrets_set: [] };
}

export default function Sources({ user }) {
  const { data, error, loading, reload } = useLoad(() => api("/api/sources"));
  const scen = useLoad(() => api("/api/demo/scenarios"));
  const [form, setForm] = useState(null);
  const [res, setRes] = useState({});
  const [busy, setBusy] = useState({});
  const [hook, setHook] = useState(null);       // { id, secret } shown once after create / rotate
  const admin = can(user, "admin"), analyst = can(user, "analyst");

  const setR = (id, v) => setRes((r) => ({ ...r, [id]: v }));
  async function run(id, label, fn) {
    setBusy((b) => ({ ...b, [id]: label }));
    setR(id, null);
    try { setR(id, await fn()); } catch (e) { setR(id, { error: e.message }); } finally {
      setBusy((b) => ({ ...b, [id]: null }));
      reload(true);
    }
  }
  const test = (s) => run(s.id, "test", async () => { const r = await api(`/api/sources/${s.id}/test`, { method: "POST" }); if (!r.ok) return { error: `${r.kind || "error"}: ${r.error || "test failed"}` };
    if (s.cloud === "github") return { ok: `Connection works. Repository ${r.repo} (${r.private ? "private" : "public"}, default branch ${r.default_branch}). Of the last ${r.recent_runs} workflow runs, ${r.recent_failed} failed.` + (r.note ? ` ${r.note}` : "") };
    if (s.cloud === "azure_devops") return { ok: `Connection works. Project ${r.project} in ${r.organization}. Of the last ${r.recent_runs} pipeline runs, ${r.recent_failed} failed.` + (r.pipelines?.length ? ` Pipelines seen: ${r.pipelines.join(", ")}.` : "") };
    const tb = Object.entries(r.tables || {}).map(([k, v]) => `${k} (${v})`).join(", ");
    if (r.note) return { error: r.note };
    return { ok: "Connection works." + (tb ? ` Data in last 24h: ${tb}` : "") }; });
  const collect = (s) => run(s.id, "collect", async () => { const r = await api(`/api/sources/${s.id}/collect`, { method: "POST" }); if (r.error) return { error: r.error };
    if (PIPELINE.has(s.cloud)) return { ok: `Found ${r.fetched} new failed job(s), ${r.incidents.length} new incident(s).` + (r.fetched === 0 ? " No new failures in the last few hours (already-stored jobs are skipped)." : ""), link: r.incidents.length };
    return { ok: `Fetched ${r.fetched}, stored ${r.inserted} new logs, ${r.incidents.length} new incident(s).` + (r.fetched === 0 ? " Nothing came back: the query found no rows in this window. Click Test to see which tables have data." : ""), link: r.incidents.length }; });
  const rotate = (s) => { const where = s.cloud === "github" ? "GitHub" : "the Azure DevOps service hook"; if (window.confirm(`Create a new webhook secret? The old one stops working until you update it in ${where}.`)) run(s.id, "rotate", async () => { const r = await api(`/api/sources/${s.id}/webhook/rotate`, { method: "POST" }); setHook({ id: s.id, secret: r.webhook_secret }); return { ok: `New webhook secret created. Copy it into ${where} now.` }; }); };
  const inject = (s, sc) => run(s.id, "inject", async () => { const r = await api(`/api/sources/${s.id}/demo/inject`, { method: "POST", body: { scenario: sc } }); return r.error ? { error: r.error } : { ok: `Scenario "${sc}" started. Stored ${r.inserted} logs, ${r.incidents.length} incident(s) detected.`, link: r.incidents.length }; });
  const del = async (s) => {
    if (!window.confirm(`Delete source "${s.name}" and all of its stored logs?`)) return;
    run(s.id, "delete", async () => { await api(`/api/sources/${s.id}`, { method: "DELETE" }); return { ok: "Deleted." }; });
  };

  return (
    <>
      <div className="page-h">
        <h1>Sources</h1><span className="sub">read-only connections to cloud logs and CI/CD pipelines</span>
        <button className="btn primary right" disabled={!admin} title={admin ? "" : "Requires admin role"} onClick={() => setForm(emptyForm())}>Add source</button>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      {form && <SourceForm key={form.id || "new"} init={form} onClose={() => setForm(null)} onSaved={(r) => { setForm(null); if (r?.webhook_secret) setHook({ id: r.id, secret: r.webhook_secret }); reload(true); }} />}
      {loading && !data ? <Spinner /> : !data || data.length === 0 ? <Empty>No sources yet.</Empty> : (
        <div className="stack">{data.map((s) => (
          <Card key={s.id}>
            <div className="row">
              <h3 style={{ margin: 0 }}>{s.name}</h3><CloudBadge cloud={s.cloud} />
              {!s.enabled && <span className="badge warn">disabled</span>}
              {s.last_status && <span className={`badge ${s.last_status === "ok" ? "ok" : "bad"}`}>{s.last_status}</span>}
              {s.cloud !== "grafana" && <span className="muted">{INTERVALS.find(([v]) => v === s.interval_seconds)?.[1] || `${s.interval_seconds}s`}, last collected {relTime(s.last_collected_at)}</span>}
            </div>
            {s.last_error && <div className="alert alert-err" style={{ marginTop: 8 }}>{s.last_error}</div>}
            {s.cloud === "azure_devops" && !s.secrets_set.includes("pat") && (
              <div className="alert alert-warn" style={{ marginTop: 8 }}>No personal access token. Click <b>Edit</b> and add one with the <b>Build (Read)</b> scope.</div>
            )}
            {s.cloud === "github" && !s.secrets_set.includes("token") && (
              <div className="alert alert-warn" style={{ marginTop: 8 }}>No access token. Without one GitHub allows only 60 requests an hour per IP address, shared with every other app on the same server, so collection soon fails with a rate-limit error. Click <b>Edit</b> and add a fine-grained token with <b>Actions: read</b>.</div>
            )}
            {s.cloud === "grafana" ? (
              <div className="row" style={{ marginTop: 10 }}>
                <span className="muted">Receives Grafana alerts and turns them into incidents. Nothing to collect. Set up in Administration &gt; Integrations.</span>
                <button className="btn sm danger" disabled={!admin || !!busy[s.id]} onClick={() => del(s)}>Delete</button>
              </div>
            ) : (
            <div className="row" style={{ marginTop: 10 }}>
              {s.secrets_set.map((k) => <span key={k} className="chip set">{k}: set</span>)}
              <button className="btn sm" disabled={!analyst || !!busy[s.id]} onClick={() => test(s)}>{busy[s.id] === "test" ? "Testing..." : "Test"}</button>
              <button className="btn sm" disabled={!analyst || !!busy[s.id]} onClick={() => collect(s)}>{busy[s.id] === "collect" ? "Collecting..." : "Collect now"}</button>
              <button className="btn sm" disabled={!admin} onClick={() => setForm({ ...emptyForm(s.cloud), ...s, secrets: {} })}>Edit</button>
              <button className="btn sm danger" disabled={!admin || !!busy[s.id]} onClick={() => del(s)}>Delete</button>
            </div>
            )}
            {s.cloud === "github" && <GithubHook s={s} secret={hook?.id === s.id ? hook.secret : null} admin={admin} onRotate={() => rotate(s)} onHide={() => setHook(null)} />}
            {s.cloud === "azure_devops" && <AdoHook s={s} secret={hook?.id === s.id ? hook.secret : null} admin={admin} onRotate={() => rotate(s)} onHide={() => setHook(null)} />}
            {s.cloud === "demo" && (
              <div className="row" style={{ marginTop: 10 }}>
                <span className="muted">Demo scenario:</span>
                {Object.entries(scen.data || {}).map(([k, desc]) => (
                  <button key={k} className="btn sm" title={desc} disabled={!analyst || !!busy[s.id]} onClick={() => inject(s, k)}>{k}</button>
                ))}
                {s.config.scenario && <span className="muted">active: {s.config.scenario}</span>}
              </div>
            )}
            {res[s.id] && !(res[s.id].error && s.last_error && s.last_error.includes(res[s.id].error)) && (
              <div className={`alert ${res[s.id].error ? "alert-err" : "alert-ok"}`} style={{ marginTop: 10, marginBottom: 0 }} role="status">
                <span>{res[s.id].error || res[s.id].ok}</span>
                {res[s.id].link ? <a href="#/incidents">View incidents</a> : null}
              </div>
            )}
          </Card>
        ))}</div>
      )}
    </>
  );
}

function SourceForm({ init, onClose, onSaved }) {
  const editing = !!init.id;
  const [f, setF] = useState(() => {
    const cfg = { ...init.config };
    // list fields are edited as text
    Object.entries(SCHEMA[init.cloud].config).forEach(([, fd]) => { if (fd.list && Array.isArray(cfg[fd.k])) cfg[fd.k] = cfg[fd.k].join("\n"); });
    return { ...init, config: cfg };
  });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const schema = SCHEMA[f.cloud];
  const setCfg = (k, v) => setF({ ...f, config: { ...f.config, [k]: v } });
  const setSec = (k, v) => setF({ ...f, secrets: { ...f.secrets, [k]: v } });

  async function save(e) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    const config = { ...f.config };
    schema.config.forEach((fd) => {
      if (fd.list) config[fd.k] = String(config[fd.k] || "").split("\n").map((x) => x.trim()).filter(Boolean);
      else if (config[fd.k] === "") delete config[fd.k];
    });
    const secrets = Object.fromEntries(Object.entries(f.secrets).filter(([, v]) => v));
    try {
      let r;
      if (editing) r = await api(`/api/sources/${f.id}`, { method: "PATCH", body: { name: f.name, config, secrets, interval_seconds: Number(f.interval_seconds), enabled: f.enabled } });
      else r = await api("/api/sources", { method: "POST", body: { name: f.name, cloud: f.cloud, config, secrets, interval_seconds: Number(f.interval_seconds), enabled: f.enabled } });
      onSaved(r);
    } catch (e2) {
      setErr(e2.message);
    } finally {
      setBusy(false);
    }
  }

  const input = (fd, val, onChange, type = "text") => fd.options
    ? <select value={val || fd.options[0][0]} onChange={(e) => onChange(e.target.value)}>{fd.options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
    : fd.area
      ? <textarea value={val} onChange={(e) => onChange(e.target.value)} placeholder={fd.ph} rows={fd.list ? 3 : 4} />
      : <input type={fd.type || type} min={fd.min} max={fd.max} value={val} onChange={(e) => onChange(fd.type === "number" ? (e.target.value === "" ? "" : Number(e.target.value)) : e.target.value)} placeholder={fd.ph} autoComplete="off" required={!!fd.req && !init.secrets_set?.includes(fd.k)} />;

  return (
    <form className="card stack" onSubmit={save} style={{ marginBottom: 14 }}>
      <h2>{editing ? `Edit ${init.name}` : "Add source"}</h2>
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      <div className="form-grid">
        <Field label="Name"><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required /></Field>
        <Field label="Cloud">
          <select value={f.cloud} disabled={editing} onChange={(e) => setF({ ...f, cloud: e.target.value, config: {}, secrets: {}, interval_seconds: PIPELINE.has(e.target.value) && !Number(f.interval_seconds) ? 300 : f.interval_seconds })}>
            {["aws", "azure", "gcp", "github", "azure_devops", "demo"].map((c) => <option key={c} value={c}>{CLOUD_LABEL[c]}</option>)}
          </select>
        </Field>
        <Field label="Collection schedule">
          <select value={f.interval_seconds} onChange={(e) => setF({ ...f, interval_seconds: e.target.value })}>{INTERVALS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        </Field>
        <label className="check"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /> Enabled</label>
        {schema.config.map((fd) => (
          <Field key={fd.k} label={fd.l} full={fd.full}>{input(fd, f.config[fd.k] ?? "", (v) => setCfg(fd.k, v))}</Field>
        ))}
        {schema.secrets.map((fd) => (
          <Field key={fd.k} label={`${fd.l} (write-only)`} hint={init.secrets_set?.includes(fd.k) ? "Already set. Leave blank to keep it." : "Stored encrypted. Never shown again."}>
            {input(fd, f.secrets[fd.k] ?? "", (v) => setSec(fd.k, v), "password")}
          </Field>
        ))}
      </div>
      {schema.note && <div className="hint">{schema.note}</div>}
      <div className="row">
        <button className="btn primary" disabled={busy}>{busy ? "Saving..." : "Save"}</button>
        <button type="button" className="btn" onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}

function Copyable({ value, label }) {
  const [done, setDone] = useState(false);
  return (
    <span className="copyable">
      <code>{value}</code>
      <button type="button" className="btn sm" aria-label={`Copy ${label}`} onClick={() => navigator.clipboard?.writeText(value).then(() => { setDone(true); setTimeout(() => setDone(false), 1200); }).catch(() => {})}>{done ? "Copied" : "Copy"}</button>
    </span>
  );
}

// Webhook set-up for a GitHub Actions source: failures arrive within seconds instead of at the next scheduled collection.
function GithubHook({ s, secret, admin, onRotate, onHide }) {
  const url = `${window.location.origin}${s.webhook_path}`;
  return (
    <div className="gh-hook">
      <div className="row"><b>Instant alerts (webhook)</b><span className="muted">{s.ci_failures} failed job(s) stored</span></div>
      <ol className="small">
        <li>In GitHub open the repository, then <b>Settings &rsaquo; Webhooks &rsaquo; Add webhook</b>.</li>
        <li>Payload URL: <Copyable value={url} label="webhook URL" /></li>
        <li>Content type: <code>application/json</code>. Events: choose <b>Let me select individual events</b>, tick <b>Workflow jobs</b> only.</li>
        <li>Secret: {secret
          ? <><Copyable value={secret} label="webhook secret" /> <span className="badge warn">shown once</span> <button type="button" className="btn sm" onClick={onHide}>I saved it</button></>
          : <>shown only when the source is created or the secret is renewed. {admin && <button type="button" className="btn sm" onClick={onRotate}>New secret</button>}</>}</li>
      </ol>
      {window.location.hostname === "localhost" && <div className="hint">GitHub cannot reach localhost. The webhook works once LogFix runs on a public address (for example Render); until then the schedule collects failures.</div>}
    </div>
  );
}

// Service hook set-up for an Azure DevOps source. Azure DevOps cannot sign the body, so it sends the secret in a header.
function AdoHook({ s, secret, admin, onRotate, onHide }) {
  const url = `${window.location.origin}${s.webhook_path}`;
  return (
    <div className="gh-hook">
      <div className="row"><b>Instant alerts (service hook)</b><span className="muted">{s.ci_failures} failed job(s) stored</span></div>
      <ol className="small">
        <li>In Azure DevOps open the project, then <b>Project settings &rsaquo; Service hooks &rsaquo; Create subscription &rsaquo; Web Hooks</b>.</li>
        <li>Trigger: <b>Build completed</b>, Build status: <b>Failed</b> (add a second subscription for <b>Canceled</b> if you report cancelled runs). For deploy stages and approvals you can also add <b>Run state changed</b>.</li>
        <li>URL: <Copyable value={url} label="service hook URL" /></li>
        <li>HTTP headers: <code>X-LogFix-Secret: </code>{secret
          ? <><Copyable value={secret} label="secret" /> <span className="badge warn">shown once</span> <button type="button" className="btn sm" onClick={onHide}>I saved it</button></>
          : <>the secret, shown only when the source is created or the secret is renewed. {admin && <button type="button" className="btn sm" onClick={onRotate}>New secret</button>}</>}</li>
        <li>Resource details to send: <b>Minimal</b>. LogFix only uses the hook as a signal and reads the details itself with your token.</li>
      </ol>
      {window.location.hostname === "localhost" && <div className="hint">Azure DevOps cannot reach localhost. The hook works once LogFix runs on a public address; until then the schedule collects failures.</div>}
    </div>
  );
}
