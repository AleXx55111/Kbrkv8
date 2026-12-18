import { useEffect, useState } from "react";
import { api } from "../api.js";
import { can, Card, Empty, ErrorBox, Field, fmtTime, LlmBadge, relTime, Spinner, takeHandoff, useLoad } from "../ui.jsx";
import { IncidentSettings, Privacy, Security } from "./AdminGov.jsx";

const TABS = [["users", "Users"], ["llm", "AI model"], ["detection", "Detection"], ["incidents", "Incidents"], ["integrations", "Integrations"], ["privacy", "Privacy"], ["security", "Security"], ["audit", "Audit log"]];

export default function Admin({ user }) {
  const [tab, setTab] = useState(() => takeHandoff("adminTab") || "users");
  if (!can(user, "admin")) return <Empty>Admin access required.</Empty>;
  return (
    <>
      <div className="page-h"><h1>Administration</h1></div>
      <div className="tabs" role="tablist">
        {TABS.map(([id, l]) => <button key={id} role="tab" className="tab" aria-selected={tab === id} onClick={() => setTab(id)}>{l}</button>)}
      </div>
      {tab === "users" && <Users me={user} />}
      {tab === "llm" && <><Llm /><Tracing /></>}
      {tab === "detection" && <Detection />}
      {tab === "incidents" && <IncidentSettings />}
      {tab === "integrations" && <Integrations />}
      {tab === "privacy" && <Privacy />}
      {tab === "security" && <Security />}
      {tab === "audit" && <Audit />}
    </>
  );
}

function Users({ me }) {
  const { data, error, loading, reload } = useLoad(() => api("/api/users"));
  const [f, setF] = useState({ username: "", password: "", role: "viewer" });
  const [msg, setMsg] = useState({});
  const [err, setErr] = useState("");
  const guard = async (fn) => { setErr(""); try { await fn(); await reload(true); } catch (e) { setErr(e.message); } };
  const patch = (u, body) => guard(() => api(`/api/users/${u.id}`, { method: "PATCH", body }));
  const reset = (u) => { const pw = window.prompt(`New temporary password for ${u.username} (10+ chars, mixed case + digit). They must change it at next login.`); if (pw) patch(u, { password: pw }); };
  const create = (e) => { e.preventDefault(); guard(async () => { await api("/api/users", { method: "POST", body: f }); setF({ username: "", password: "", role: "viewer" }); setMsg({ ok: `Created. ${f.username} must change the password at first login.` }); }); };
  return (
    <div className="stack">
      <ErrorBox error={err || error} />
      <Card title="Users">
        {loading && !data ? <Spinner /> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Username</th><th>Role</th><th>Status</th><th /></tr></thead>
            <tbody>{(data || []).map((u) => (
              <tr key={u.id}>
                <td>{u.username}{u.id === me.id && <span className="muted"> (you)</span>}{u.auth_source === "sso" && <span className="badge" style={{ marginLeft: 6 }} title={u.last_login ? `Last sign-in ${u.last_login}` : ""}>SSO</span>}</td>
                <td><select aria-label={`Role for ${u.username}`} title={u.auth_source === "sso" ? "Set by the identity provider at each sign-in" : ""} value={u.role} onChange={(e) => patch(u, { role: e.target.value })}><option>viewer</option><option>analyst</option><option>admin</option></select></td>
                <td>{u.disabled ? <span className="badge bad">disabled</span> : <span className="badge ok">active</span>}{u.must_change && <span className="badge warn" style={{ marginLeft: 6 }}>must change password</span>}</td>
                <td className="row">
                  <button className="btn sm" onClick={() => patch(u, { disabled: !u.disabled })}>{u.disabled ? "Enable" : "Disable"}</button>
                  <button className="btn sm" onClick={() => reset(u)}>Reset password</button>
                </td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      <Card title="Create user">
        {msg.ok && <div className="alert alert-ok">{msg.ok}</div>}
        <form className="form-grid" onSubmit={create}>
          <Field label="Username"><input value={f.username} onChange={(e) => setF({ ...f, username: e.target.value })} required minLength={3} pattern="[A-Za-z0-9_.@\-]+" /></Field>
          <Field label="Temporary password" hint="10+ characters with upper case, lower case and a digit."><input type="password" value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required autoComplete="new-password" /></Field>
          <Field label="Role"><select value={f.role} onChange={(e) => setF({ ...f, role: e.target.value })}><option>viewer</option><option>analyst</option><option>admin</option></select></Field>
          <div style={{ alignSelf: "end" }}><button className="btn primary">Create user</button></div>
        </form>
      </Card>
    </div>
  );
}

// Dropdown of suggestions plus "Other" for a custom value (the list is only suggestions).
function Pick({ value, options, onChange, placeholder }) {
  const known = options.some((o) => o.value === value);
  const [custom, setCustom] = useState(!known && !!value);
  return (
    <>
      <select value={custom || !known ? "__custom" : value} onChange={(e) => { if (e.target.value === "__custom") { setCustom(true); } else { setCustom(false); onChange(e.target.value); } }}>
        {!value && <option value="" disabled>Choose...</option>}
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        <option value="__custom">Other (type your own)</option>
      </select>
      {(custom || !known) && <input style={{ marginTop: 6 }} value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder} />}
    </>
  );
}

function Llm() {
  const { data, error, loading, reload } = useLoad(() => api("/api/settings/llm"));
  const cat = useLoad(() => api("/api/settings/llm/catalog")).data;
  const [found, setFound] = useState(null);
  const [f, setF] = useState(null);
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState("");
  const [err, setErr] = useState("");
  useEffect(() => { if (data && !f) setF({ ...data, azure_api_key: "", access_key_id: "", secret_access_key: "" }); }, [data, f]);
  if (!f) return loading ? <Spinner /> : <ErrorBox error={error} onRetry={reload} />;
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value });
  async function save(e) {
    e.preventDefault(); setBusy("save"); setErr(""); setRes(null);
    const body = {};
    ["provider", "bedrock_model_id", "aws_region", "azure_openai_endpoint", "azure_openai_deployment", "azure_openai_api_version"].forEach((k) => { body[k] = f[k]; });
    ["azure_api_key", "access_key_id", "secret_access_key"].forEach((k) => { if (f[k]) body[k] = f[k]; });
    try { await api("/api/settings/llm", { method: "PUT", body }); setF(null); await reload(true); setRes({ ok: "Saved." }); } catch (e2) { setErr(e2.message); } finally { setBusy(""); }
  }
  async function discover() {
    setBusy("find"); setRes(null); setFound(null);
    try {
      const r = await api("/api/settings/llm/discover", { method: "POST" });
      if (r.ok) { setFound(r.deployments); setRes(r.deployments.length ? { ok: `Found ${r.deployments.length} deployment(s). Pick one in the Deployment name list.` } : { error: "Azure returned no deployments." }); }
      else setRes({ error: r.error });
    } catch (e2) { setRes({ error: e2.message }); } finally { setBusy(""); }
  }
  async function test() {
    setBusy("test"); setRes(null);
    try { const r = await api("/api/settings/llm/test", { method: "POST" }); setRes(r.ok ? { ok: `Model replied: "${r.reply}" (${r.provider} / ${r.model})` } : { error: r.error }); } catch (e2) { setRes({ error: e2.message }); } finally { setBusy(""); }
  }
  return (
    <Card title="AI model" actions={<LlmBadge llm={data.active} />}>
      <ErrorBox error={err} />
      {res && <div className={`alert ${res.error ? "alert-err" : "alert-ok"}`} role="status">{res.error || res.ok}</div>}
      <form className="stack" onSubmit={save}>
        <div className="form-grid">
          <Field label="Provider" hint="mock = fixed rules, no AI. Use bedrock or azure_openai for real reasoning.">
            <select value={f.provider} onChange={set("provider")}><option value="mock">mock (heuristic, no LLM)</option><option value="bedrock">AWS Bedrock</option><option value="azure_openai">Azure OpenAI</option></select>
          </Field>
        </div>
        {f.provider === "bedrock" && (
          <div className="form-grid">
            <Field label="Model" hint="Suggestions only. Your AWS account must have access to the model in this region."><Pick value={f.bedrock_model_id} options={cat?.bedrock_models || []} onChange={(v) => setF({ ...f, bedrock_model_id: v })} placeholder="model id or inference profile" /></Field>
            <Field label="Region"><Pick value={f.aws_region} options={(cat?.aws_regions || []).map((r) => ({ value: r, label: r }))} onChange={(v) => setF({ ...f, aws_region: v })} placeholder="us-east-1" /></Field>
            <Field label="Access key ID (write-only)" hint={data.has_aws_keys ? "Keys already set. Leave blank to keep." : "Leave blank to use the server's IAM role (recommended)."}><input type="password" value={f.access_key_id} onChange={set("access_key_id")} autoComplete="off" /></Field>
            <Field label="Secret access key (write-only)"><input type="password" value={f.secret_access_key} onChange={set("secret_access_key")} autoComplete="off" /></Field>
          </div>
        )}
        {f.provider === "azure_openai" && (
          <div className="form-grid">
            <Field label="Endpoint" hint="From the Azure portal: your Azure OpenAI / Foundry resource > Keys and Endpoint. A Foundry project URL or a full request URL also works: LogFix keeps only the resource address."><input value={f.azure_openai_endpoint} onChange={set("azure_openai_endpoint")} placeholder="https://myres.openai.azure.com" /></Field>
            <Field label="Deployment name" hint={cat?.notes?.azure || "Must match the deployment name in Azure exactly."}>
              <Pick value={f.azure_openai_deployment}
                options={[...(found || []).map((d) => ({ value: d.name, label: `${d.name} (found in your Azure${d.model ? `, model ${d.model}` : ""})` })), ...(cat?.azure_deployments || []).filter((o) => !(found || []).some((d) => d.name === o.value))]}
                onChange={(v) => setF({ ...f, azure_openai_deployment: v })} placeholder="your deployment name" />
              <button type="button" className="btn sm" style={{ marginTop: 6 }} disabled={!!busy} onClick={discover}>{busy === "find" ? "Looking..." : "Find my deployments (save first)"}</button>
            </Field>
            <Field label="API version" hint="Use v1 unless your company requires a dated version. If one format returns 'not found', LogFix tries the other automatically.">
              <Pick value={f.azure_openai_api_version} options={cat?.azure_api_versions || []} onChange={(v) => setF({ ...f, azure_openai_api_version: v })} placeholder="v1" />
            </Field>
            <Field label="API key (write-only)" hint={data.has_azure_api_key ? "Key already set. Leave blank to keep." : "Leave blank to use Managed Identity."}><input type="password" value={f.azure_api_key} onChange={set("azure_api_key")} autoComplete="off" /></Field>
          </div>
        )}
        <div className="row">
          <button className="btn primary" disabled={!!busy}>{busy === "save" ? "Saving..." : "Save"}</button>
          <button type="button" className="btn" disabled={!!busy} onClick={test}>{busy === "test" ? "Testing..." : "Test connection"}</button>
        </div>
      </form>
    </Card>
  );
}

function Tracing() {
  const { data, error, loading, reload } = useLoad(() => api("/api/settings/tracing"));
  const [f, setF] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  useEffect(() => { if (data && !f) setF({ ...data, api_key: "" }); }, [data, f]);
  if (!f) return loading ? <Spinner /> : <ErrorBox error={error} onRetry={reload} />;
  const set = (k) => (e) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  async function put(body, ok) {
    setMsg(null);
    try { const r = await api("/api/settings/tracing", { method: "PUT", body }); setF({ ...r, api_key: "" }); await reload(true); setMsg({ ok }); }
    catch (e2) { setMsg({ error: e2.message }); }
  }
  async function save(e) {
    e.preventDefault(); setBusy("save");
    const body = { enabled: f.enabled, region: f.region, endpoint: f.endpoint || "", project: f.project, sample_pct: Number(f.sample_pct) || 100, workspace_id: f.workspace_id || "" };
    if (f.api_key) body.api_key = f.api_key;
    await put(body, f.enabled ? "Saved. New agent runs, pipeline runs and flows are traced from now on." : "Saved. Tracing is off.");
    setBusy("");
  }
  async function removeKey() {
    setBusy("rm");
    await put({ enabled: false, region: f.region, endpoint: f.endpoint || "", project: f.project, sample_pct: Number(f.sample_pct) || 100, workspace_id: f.workspace_id || "", api_key: "" }, "Key removed and tracing switched off.");
    setBusy("");
  }
  async function test() {
    setBusy("test"); setMsg(null);
    try { const r = await api("/api/settings/tracing/test", { method: "POST" }); setMsg(r.ok ? { ok: `Test trace sent to project "${r.project}" in ${r.ms} ms.` } : { error: r.error }); }
    catch (e2) { setMsg({ error: e2.message }); } finally { setBusy(""); await reload(true); }
  }
  const pill = f.active ? <span className="pill ok">On</span> : <span className="pill">Off</span>;
  return (
    <Card title="Tracing with LangSmith" actions={pill}>
      <div className="alert alert-warn" role="note">
        <b>Off by default.</b> When on, every AI call, tool call, pipeline step and flow step is sent to LangSmith, outside this deployment
        (LangSmith Cloud keeps data in the US or the EU, or use your own self-hosted LangSmith). Secrets and personal data are masked first,
        with the same rules as the Privacy tab. Switch it on only if your security team agrees.
      </div>
      {!f.installed && <div className="alert alert-err" role="status">The LangSmith library is not installed in this deployment.</div>}
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <form className="stack" onSubmit={save}>
        <label className="check"><input type="checkbox" checked={!!f.enabled} onChange={set("enabled")} /> Send traces to LangSmith</label>
        <div className="form-grid">
          <Field label="Where your LangSmith account is">
            <select value={f.region} onChange={set("region")}>
              <option value="us">LangSmith Cloud, US</option><option value="eu">LangSmith Cloud, EU</option><option value="custom">Self-hosted LangSmith</option>
            </select>
          </Field>
          {f.region === "custom" && <Field label="Self-hosted API address" hint="Must start with https://"><input value={f.endpoint || ""} onChange={set("endpoint")} placeholder="https://langsmith.example.com/api/v1" /></Field>}
          <Field label="Project" hint="Traces are grouped under this project in LangSmith."><input value={f.project} onChange={set("project")} maxLength={100} /></Field>
          <Field label="Share of runs to trace (%)" hint="Lower it to keep LangSmith costs down. 100 = every run."><input type="number" min={1} max={100} value={f.sample_pct} onChange={set("sample_pct")} /></Field>
          <Field label="Workspace ID (optional)" hint="Only needed for organisation-wide API keys."><input value={f.workspace_id || ""} onChange={set("workspace_id")} autoComplete="off" /></Field>
          <Field label="API key (write-only)" hint={f.key_set ? "A key is saved. Leave blank to keep it." : "Create one in LangSmith under Settings > API keys."}><input type="password" value={f.api_key} onChange={set("api_key")} autoComplete="off" placeholder={f.key_set ? "saved" : "lsv2_..."} /></Field>
        </div>
        <p className="muted">
          {f.active ? `Tracing is on. ${data.sent} trace(s) sent since the server started.` : "Tracing is off: nothing is sent."}
          {data.last_error && <> Last problem ({relTime(data.last_error_at)}): {data.last_error}</>}
        </p>
        <div className="row">
          <button className="btn primary" disabled={!!busy}>{busy === "save" ? "Saving..." : "Save"}</button>
          <button type="button" className="btn" disabled={!!busy || !f.key_set} onClick={test}>{busy === "test" ? "Sending..." : "Send a test trace"}</button>
          {f.key_set && <button type="button" className="btn" disabled={!!busy} onClick={removeKey}>Remove key</button>}
          {f.active && f.web_url && <a className="btn" href={f.web_url} target="_blank" rel="noopener noreferrer">Open LangSmith</a>}
        </div>
      </form>
    </Card>
  );
}

function Detection() {
  const { data, error, loading, reload } = useLoad(() => api("/api/settings/detection"));
  const [f, setF] = useState(null);
  const [msg, setMsg] = useState(null);
  useEffect(() => { if (data && !f) setF(data); }, [data, f]);
  if (!f) return loading ? <Spinner /> : <ErrorBox error={error} onRetry={reload} />;
  const num = (k) => (e) => setF({ ...f, [k]: Number(e.target.value) });
  const thr = (k) => (e) => setF({ ...f, thresholds: { ...f.thresholds, [k]: Number(e.target.value) } });
  async function save(e) {
    e.preventDefault(); setMsg(null);
    try { setF(await api("/api/settings/detection", { method: "PUT", body: f })); setMsg({ ok: "Saved." }); } catch (e2) { setMsg({ error: e2.message }); }
  }
  return (
    <Card title="Incident detection">
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <form className="stack" onSubmit={save}>
        <div className="form-grid">
          <Field label="Lookback window (minutes)"><input type="number" min="5" max="1440" value={f.lookback_minutes} onChange={num("lookback_minutes")} /></Field>
          <div />
          {["CRITICAL", "HIGH", "MEDIUM"].map((s) => (
            <Field key={s} label={`Open an incident after N ${s} events`}><input type="number" min="1" value={f.thresholds[s]} onChange={thr(s)} /></Field>
          ))}
          <label className="check"><input type="checkbox" checked={f.auto_pipeline !== false} onChange={(e) => setF({ ...f, auto_pipeline: e.target.checked })} /> Run the agent pipeline automatically for every new incident (classify, root cause, remediation steps, alerts, guide, ticket)</label>
          <Field label="Automatic runs per hour (cap)"><input type="number" min="0" max="100" value={f.auto_per_hour} onChange={num("auto_per_hour")} /></Field>
          <Field label="Automatic runs per hour for GitHub Actions failures" hint="Separate cap, so a noisy repository cannot use up the analysis meant for production incidents."><input type="number" min="0" max="100" value={f.ci_auto_per_hour ?? 5} onChange={num("ci_auto_per_hour")} /></Field>
          <label className="check"><input type="checkbox" checked={f.auto_investigate} onChange={(e) => setF({ ...f, auto_investigate: e.target.checked })} /> Auto-investigate new HIGH and CRITICAL incidents (uses the AI model, costs tokens)</label>
          <Field label="Legacy Slack / Teams webhook (use Integrations instead)" hint="Kept for older setups."><input value={f.webhook_url} onChange={(e) => setF({ ...f, webhook_url: e.target.value })} placeholder="https://hooks.slack.com/services/..." autoComplete="off" /></Field>
        </div>
        <div><button className="btn primary">Save</button></div>
      </form>
    </Card>
  );
}

function Audit() {
  const { data, error, loading, reload } = useLoad(() => api("/api/audit?limit=300"));
  return (
    <Card title="Audit log" actions={<button className="btn sm" onClick={() => reload()}>Refresh</button>}>
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data ? <Spinner /> : !data || data.length === 0 ? <Empty>No entries.</Empty> : (
        <div className="tbl-wrap"><table className="tbl">
          <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Target</th><th>Detail</th></tr></thead>
          <tbody>{data.map((a) => (
            <tr key={a.id}><td className="nowrap">{fmtTime(a.ts)}</td><td>{a.actor}</td><td><code>{a.action}</code></td><td>{a.target}</td><td className="mono muted">{a.detail}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </Card>
  );
}

const PRIOS = ["P1", "P2", "P3", "P4"];
const PRIO_LABEL = { P1: "P1 only (most urgent)", P2: "P2 and above", P3: "P3 and above", P4: "All incidents" };

function Integrations() {
  const { data, error, loading, reload } = useLoad(() => api("/api/integrations"));
  if (loading && !data) return <Spinner />;
  if (!data) return <ErrorBox error={error} onRetry={reload} />;
  return (
    <div className="stack">
      <GrafanaCard />
      <div className="alert alert-warn">Alerts are sent by the Notifier agent only for incidents at or above each channel's priority. Secrets are stored encrypted and never shown again. Use &quot;Send test&quot; to check each one.</div>
      <IntCard name="slack" title="Slack / Microsoft Teams" data={data.slack} reload={reload} fields={[["url", "Incoming webhook URL", "password", "has_url", "https://hooks.slack.com/services/..."]]} />
      <IntCard name="pagerduty" title="PagerDuty (Events API v2)" data={data.pagerduty} reload={reload} fields={[["routing_key", "Integration / routing key", "password", "has_routing_key", ""]]} />
      <IntCard name="email" title="Email (SMTP)" data={data.email} reload={reload} fields={[["host", "SMTP host", "text"], ["port", "Port", "number"], ["username", "Username", "text"], ["password", "Password", "password", "has_password"], ["from_addr", "From address", "text"], ["to", "To (comma separated)", "text"]]} />
      <IntCard name="servicenow" title="ServiceNow (ITSM tickets)" data={data.servicenow} reload={reload} fields={[["instance_url", "Instance URL", "text", null, "https://dev12345.service-now.com"], ["username", "Integration user", "text"], ["password", "Password", "password", "has_password"]]} />
    </div>
  );
}

function GrafanaCard() {
  const { data, error, loading, reload } = useLoad(() => api("/api/grafana/status"));
  const dashes = useLoad(() => (data?.enabled ? api("/api/grafana/dashboards") : Promise.resolve({ items: [] })), [data?.enabled]);
  const [maps, setMaps] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  const [preview, setPreview] = useState(null);
  useEffect(() => { if (data?.mappings && maps === null) setMaps(data.mappings); }, [data, maps]);
  if (loading && !data) return <Spinner />;
  if (!data) return <ErrorBox error={error} onRetry={reload} />;
  if (!data.enabled) {
    return (
      <Card title="Grafana (metrics dashboards)" actions={<span className="badge">off</span>}>
        <p className="muted" style={{ margin: 0 }}>Switched off. To turn it on, add <code>LOGFIX_GRAFANA_MODE=bundled</code> in your hosting environment (Render &gt; Environment) and redeploy. The Metrics page explains the steps.</p>
      </Card>
    );
  }
  const run = async (key, fn, ok) => {
    setBusy(key); setMsg(null);
    try { const r = await fn(); if (ok) setMsg({ ok: typeof ok === "function" ? ok(r) : ok }); await reload(true); return r; }
    catch (e) { setMsg({ error: e.message }); return null; } finally { setBusy(""); }
  };
  const items = dashes.data?.items || [];
  const alerts = data.alerts;
  return (
    <Card title="Grafana (metrics dashboards)" actions={<span className={`badge ${data.reachable ? "ok" : "bad"}`}>{data.reachable ? `running ${data.version || ""}` : "not reachable"}</span>}>
      {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
      {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
      {!data.reachable && <div className="alert alert-warn">{data.error}</div>}
      {data.sync_error && <div className="alert alert-err">Last sync failed: {data.sync_error}</div>}
      <dl className="kv">
        <dt>Mode</dt><dd>{data.mode === "bundled" ? "Runs inside LogFix (private, sign-in through LogFix)" : "Separate private Grafana"}</dd>
        <dt>Last sync</dt><dd>{data.last_sync_at ? relTime(data.last_sync_at) : "never"}</dd>
        <dt>Alerts to LogFix</dt><dd>{alerts ? <><span className={`badge ${alerts.ok ? "ok" : "warn"}`}>{alerts.ok ? "linked" : "check"}</span> {alerts.message}</> : "Not set up yet: run a sync."}</dd>
        <dt>Alerts received</dt><dd>{data.alerts_received || 0}{data.last_alert_at ? `, last ${relTime(data.last_alert_at)}` : ""}</dd>
        <dt>Alert address</dt><dd style={{ wordBreak: "break-all" }}><code>{data.hook_url || "not set"}</code></dd>
      </dl>
      <h3>Clouds</h3>
      {data.clouds.length === 0 ? <p className="muted">No AWS, Azure or GCP log source yet. Each one you add becomes a Grafana data source with the same credentials.</p> : (
        <div className="tbl-wrap"><table className="tbl">
          <thead><tr><th>Source</th><th>Cloud</th><th>Metrics access</th><th>Detail</th></tr></thead>
          <tbody>{data.clouds.flatMap((c) => c.sources.map((s) => (
            <tr key={s.id}><td>{s.name}</td><td>{c.title}</td><td><span className={`badge ${s.ok ? "ok" : "bad"}`}>{s.ok ? "connected" : "not connected"}</span></td><td>{s.message || "-"}</td></tr>
          )))}</tbody>
        </table></div>
      )}
      <div className="row" style={{ margin: "12px 0" }}>
        <button className="btn primary" disabled={!!busy} onClick={() => run("sync", () => api("/api/grafana/sync", { method: "POST" }), (r) => (r.error ? `Sync could not run: ${r.error}` : "Synced."))}>{busy === "sync" ? "Syncing..." : "Sync now"}</button>
        <button className="btn" disabled={!!busy} onClick={() => run("test", async () => { const r = await api("/api/grafana/test-alert", { method: "POST" }); setPreview(r.preview); return r; }, "Sample alert checked. Nothing was saved.")}>Check a sample alert</button>
        <label className="check"><input type="checkbox" checked={data.import_dashboards} disabled={!!busy}
          onChange={(e) => run("imp", () => api("/api/grafana/settings", { method: "PUT", body: { import_dashboards: e.target.checked } }), "Saved.")} /> Add Grafana&apos;s ready-made dashboards for each new cloud</label>
      </div>
      {preview && preview.map((p, i) => (
        <div key={i} className="alert alert-ok" style={{ fontSize: 13 }}><span>A Grafana alert like this would open a <b>{p.severity}</b> incident for <b>{p.service}</b>: {p.message}</span></div>
      ))}
      <h3>Dashboards for services</h3>
      <p className="muted" style={{ marginTop: 0 }}>When someone clicks View metrics on an incident from a log, this dashboard opens at the incident&apos;s time. Alerts from Grafana already open their own panel.</p>
      {(maps || []).map((m, i) => (
        <div className="row" key={i} style={{ marginBottom: 6 }}>
          <input aria-label="Service" placeholder="payment-service" value={m.service} onChange={(e) => setMaps(maps.map((x, j) => (j === i ? { ...x, service: e.target.value } : x)))} />
          <select aria-label="Dashboard" value={m.dashboard_uid} onChange={(e) => setMaps(maps.map((x, j) => (j === i ? { ...x, dashboard_uid: e.target.value } : x)))}>
            <option value="">Choose a dashboard</option>
            {items.map((d) => <option key={d.uid} value={d.uid}>{d.title}{d.folder ? ` (${d.folder})` : ""}</option>)}
            {m.dashboard_uid && !items.some((d) => d.uid === m.dashboard_uid) && <option value={m.dashboard_uid}>{m.dashboard_uid}</option>}
          </select>
          <button className="btn sm danger" onClick={() => setMaps(maps.filter((_, j) => j !== i))}>Remove</button>
        </div>
      ))}
      <div className="row">
        <button className="btn sm" onClick={() => setMaps([...(maps || []), { service: "", dashboard_uid: "" }])}>Add a service</button>
        <button className="btn sm primary" disabled={!!busy || (maps || []).some((m) => !m.service.trim() || !m.dashboard_uid)}
          onClick={() => run("maps", () => api("/api/grafana/settings", { method: "PUT", body: { mappings: maps.map((m) => ({ service: m.service.trim(), dashboard_uid: m.dashboard_uid })) } }), "Saved.")}>Save</button>
      </div>
    </Card>
  );
}

function IntCard({ name, title, data, fields, reload }) {
  const [f, setF] = useState(() => {
    const o = { enabled: !!data.enabled, min_priority: data.min_priority };
    fields.forEach(([k, , t]) => { o[k] = t === "password" ? "" : Array.isArray(data[k]) ? data[k].join(", ") : (data[k] ?? ""); });
    return o;
  });
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  async function save(e) {
    e && e.preventDefault(); setMsg(null); setBusy(true);
    const body = { enabled: f.enabled, min_priority: f.min_priority };
    fields.forEach(([k, , t]) => { if (t === "password") { if (f[k]) body[k] = f[k]; } else body[k] = t === "number" ? Number(f[k]) : f[k]; });
    try { await api(`/api/integrations/${name}`, { method: "PUT", body }); setMsg({ ok: "Saved." }); setF((x) => { const y = { ...x }; fields.forEach(([k, , t]) => { if (t === "password") y[k] = ""; }); return y; }); reload(true); }
    catch (e2) { setMsg({ error: e2.message }); } finally { setBusy(false); }
  }
  async function test() {
    setMsg(null); setBusy(true);
    try { const r = await api(`/api/integrations/${name}/test`, { method: "POST" }); setMsg(r.ok ? { ok: `Test passed: ${r.detail}` } : { error: `Test failed: ${r.error}` }); }
    catch (e2) { setMsg({ error: e2.message }); } finally { setBusy(false); }
  }
  return (
    <Card title={title} actions={<span className={`badge ${data.enabled ? "ok" : ""}`}>{data.enabled ? "enabled" : "off"}</span>}>
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <form className="form-grid" onSubmit={save}>
        {fields.map(([k, label, type, has, ph]) => (
          <Field key={k} label={label} hint={has && data[has] ? "A value is saved. Leave blank to keep it." : ""}>
            <input type={type} autoComplete="off" value={f[k]} placeholder={ph || ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} />
          </Field>
        ))}
        <Field label="Send for priority at or above">
          <select value={f.min_priority} onChange={(e) => setF({ ...f, min_priority: e.target.value })}>{PRIOS.map((p) => <option key={p} value={p}>{PRIO_LABEL[p] || p}</option>)}</select>
        </Field>
        <label className="check"><input type="checkbox" checked={f.enabled} onChange={(e) => setF({ ...f, enabled: e.target.checked })} /> Enabled</label>
        <div className="row"><button className="btn primary" disabled={busy}>Save</button><button type="button" className="btn" disabled={busy} onClick={test}>Send test</button></div>
      </form>
    </Card>
  );
}
