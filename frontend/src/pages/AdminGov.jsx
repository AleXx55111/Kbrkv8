import { useEffect, useState } from "react";
import { api, download } from "../api.js";
import { Card, ErrorBox, Field, fmtTime, relTime, Spinner, useLoad } from "../ui.jsx";

const STATUS = { ok: ["ok", "OK"], warn: ["warn", "To do"], bad: ["bad", "Fix"], info: ["", "Note"] };
const fmtSize = (n) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);

// ---------------- Security: checklist, backups, retention, audit export ----------------
export function Security() {
  const sec = useLoad(() => api("/api/system/security"));
  const bk = useLoad(() => api("/api/system/backups"));
  const ret = useLoad(() => api("/api/settings/retention"));
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState("");
  const [r, setR] = useState(null);
  useEffect(() => { if (ret.data) setR(ret.data); }, [ret.data]);

  async function guard(name, fn, ok) {
    setBusy(name); setMsg(null);
    try { const out = await fn(); setMsg({ ok: typeof ok === "function" ? ok(out) : ok }); } catch (e) { setMsg({ error: e.message }); } finally { setBusy(""); }
  }
  const backupNow = () => guard("backup", () => api("/api/system/backups", { method: "POST" }), (o) => `Backup ${o.name} created (${fmtSize(o.size)}). Off-server copy: ${o.offsite}.`).then(() => { bk.reload(true); sec.reload(true); });
  const saveRet = (e) => { e.preventDefault(); guard("ret", () => api("/api/settings/retention", { method: "PUT", body: { chats_days: +r.chats_days, ci_failures_days: +r.ci_failures_days, audit_days: +r.audit_days, closed_incidents_days: +r.closed_incidents_days, llm_usage_days: +r.llm_usage_days } }), "Retention saved. It runs every hour."); };
  const runRet = () => guard("run", () => api("/api/settings/retention/run", { method: "POST" }), (o) => `Deleted: ${Object.entries(o).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(", ") || "nothing"}.`);

  return (
    <div className="stack">
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <Card title={`Security checklist${sec.data ? ` (${sec.data.score} of ${sec.data.total})` : ""}`} actions={<button className="btn sm" onClick={() => sec.reload()}>Re-check</button>}>
        <ErrorBox error={sec.error} onRetry={sec.reload} />
        {!sec.data ? <Spinner /> : (
          <table className="tbl"><tbody>
            {sec.data.items.map((i) => {
              const [cls, label] = STATUS[i.status] || ["", i.status];
              return (
                <tr key={i.key}>
                  <td style={{ width: 70 }}><span className={`badge ${cls}`}>{label}</span></td>
                  <td><div>{i.title}</div>{i.fix && <div className="muted small">{i.fix}</div>}</td>
                </tr>
              );
            })}
          </tbody></table>
        )}
      </Card>

      <Card title="Backups" actions={<button className="btn sm primary" disabled={!!busy} onClick={backupNow}>{busy === "backup" ? "Backing up..." : "Back up now"}</button>}>
        <ErrorBox error={bk.error} onRetry={bk.reload} />
        {bk.data && (
          <>
            <div className="muted small" style={{ marginBottom: 8 }}>
              {bk.data.every_hours ? `Automatic every ${bk.data.every_hours} hours` : "Automatic backups are off (LOGFIX_BACKUP_HOURS=0)"}, last {bk.data.keep} kept on the data disk.
              {" "}{bk.data.offsite ? "Each backup is also copied to Azure Blob Storage." : "No off-server copy: set LOGFIX_BACKUP_AZURE_SAS_URL."}
              {bk.data.last?.error && <span className="badge bad" style={{ marginLeft: 6 }}>last error: {bk.data.last.error}</span>}
            </div>
            {!bk.data.key_in_env && <div className="alert alert-warn">The encryption key is stored on the data disk, not in LOGFIX_SECRET_KEY. Keep a copy of data/secret.key with your backups, or saved tokens cannot be read after a restore.</div>}
            {bk.data.backups.length === 0 ? <div className="muted">No backups yet.</div> : (
              <table className="tbl"><thead><tr><th>File</th><th>Size</th><th>Made</th><th /></tr></thead><tbody>
                {bk.data.backups.map((b) => (
                  <tr key={b.name}><td><code>{b.name}</code></td><td>{fmtSize(b.size)}</td><td>{fmtTime(b.created_at)} ({relTime(b.created_at)})</td>
                    <td><button className="btn sm" onClick={() => download(`/api/system/backups/${b.name}`, b.name).catch((e) => setMsg({ error: e.message }))}>Download</button></td></tr>
                ))}
              </tbody></table>
            )}
            <div className="hint">To restore: stop LogFix, unzip the file and put it in place of <code>/data/logfix.db</code>, then start LogFix. The download contains all data (password hashes and encrypted secrets included): keep it safe.</div>
          </>
        )}
      </Card>

      <Card title="Data retention">
        {!r ? <Spinner /> : (
          <form className="stack" onSubmit={saveRet}>
            <div className="muted small">Older data is deleted automatically every hour. 0 = keep forever. Logs are kept {r.logs_days} days (LOGFIX_RETENTION_DAYS).</div>
            <div className="form-grid">
              {[["chats_days", "Chats (days)"], ["ci_failures_days", "GitHub Actions failure details (days)"], ["closed_incidents_days", "Resolved incidents (days)"],
                ["audit_days", "Audit log (days, at least 90)"], ["llm_usage_days", "AI usage records (days)"]].map(([k, l]) => (
                <Field key={k} label={l}><input type="number" min="0" max="3650" value={r[k]} onChange={(e) => setR({ ...r, [k]: e.target.value })} /></Field>
              ))}
            </div>
            <div className="row"><button className="btn primary" disabled={!!busy}>Save</button><button type="button" className="btn" disabled={!!busy} onClick={runRet}>Run now</button></div>
          </form>
        )}
      </Card>

      <Card title="Audit log export">
        <div className="row"><span className="muted">CSV of every sign-in, setting change, approval and deletion.</span>
          <button className="btn sm" onClick={() => download("/api/audit/export.csv?days=365", "logfix-audit.csv").catch((e) => setMsg({ error: e.message }))}>Download last 365 days</button></div>
      </Card>
    </div>
  );
}

// ---------------- Privacy: PII masking ----------------
export function Privacy() {
  const { data, error, reload } = useLoad(() => api("/api/settings/privacy"));
  const [f, setF] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [sample, setSample] = useState("ERROR orders: db connect failed postgres://app_user:S3cretPass@10.0.3.12:5432/orders user=asha@contoso.com client=2401:4900:1c2a:8e1::17 Authorization: Basic YWRtaW46cGFzc3dvcmQ= Cookie: sessionid=9f8e7d6c5b4a3f2e card 4111 1111 1111 1111");
  const [pv, setPv] = useState(null);
  useEffect(() => { if (data) setF(data.settings); }, [data]);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data || !f) return <Spinner />;
  const secrets = data.catalog.filter((c) => c.kind === "secret"), pii = data.catalog.filter((c) => c.kind === "pii");
  const on = (k) => f.categories[k] ?? pii.find((c) => c.key === k)?.default;
  const setCat = (k, v) => setF({ ...f, categories: { ...f.categories, [k]: v } });
  const setAi = (k, v) => setF({ ...f, ai_extra: v ? [...f.ai_extra, k] : f.ai_extra.filter((x) => x !== k) });

  async function save(e) {
    e.preventDefault(); setBusy(true); setMsg(null);
    try { const r = await api("/api/settings/privacy", { method: "PUT", body: f }); setF(r.settings); setMsg({ ok: "Saved. New data is masked with these rules; data already stored is not changed." }); }
    catch (e2) { setMsg({ error: e2.message }); } finally { setBusy(false); }
  }
  async function test() {
    setPv(null);
    try { setPv(await api("/api/settings/privacy/preview", { method: "POST", body: { text: sample, settings: f } })); } catch (e) { setMsg({ error: e.message }); }
  }

  return (
    <form className="stack" onSubmit={save}>
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
      <Card title="How masking works">
        <ul className="small" style={{ margin: 0, paddingLeft: 18 }}>
          <li><b>When data comes in</b>: logs, CI logs, documents and tool output are masked before they are stored or shown.</li>
          <li><b>Before anything reaches the AI model</b>: every request is masked again, with the extra “AI only” categories below.</li>
          <li><b>Limits</b>: pattern matching finds structured data (numbers, emails, keys). It does not find people's names, street addresses or free text, and it cannot read images.</li>
        </ul>
      </Card>
      <Card title="Always masked (secrets)">
        <div className="ab-chips">{secrets.map((c) => <span key={c.key} className="chip set">{c.label}</span>)}</div>
      </Card>
      <Card title="Personal data">
        <table className="tbl"><thead><tr><th>Category</th><th>Mask everywhere</th><th>Mask for AI only</th></tr></thead><tbody>
          {pii.map((c) => (
            <tr key={c.key}>
              <td>{c.label}{c.desc && <div className="muted small">{c.desc}</div>}</td>
              <td><input type="checkbox" className="switch" role="switch" aria-label={`Mask ${c.label} everywhere`} checked={!!on(c.key)} onChange={(e) => setCat(c.key, e.target.checked)} /></td>
              <td><input type="checkbox" className="switch" role="switch" aria-label={`Mask ${c.label} for AI`} disabled={!!on(c.key)} checked={!!on(c.key) || f.ai_extra.includes(c.key)} onChange={(e) => setAi(c.key, e.target.checked)} /></td>
            </tr>
          ))}
        </tbody></table>
        <label className="check" style={{ marginTop: 10 }}><input type="checkbox" checked={f.ai_images} onChange={(e) => setF({ ...f, ai_images: e.target.checked })} /> Allow images (screenshots attached in chat) to be sent to the AI model</label>
      </Card>
      <Card title="Your own patterns" actions={<button type="button" className="btn sm" disabled={f.custom.length >= 30} onClick={() => setF({ ...f, custom: [...f.custom, { name: "", pattern: "" }] })}>+ Add pattern</button>}>
        <div className="muted small" style={{ marginBottom: 8 }}>For your company's own identifiers, for example employee or customer IDs. Python regular expression syntax, for example <code>{"EMP-\\d{6}"}</code>.</div>
        {f.custom.length === 0 && <div className="muted">None.</div>}
        {f.custom.map((c, i) => (
          <div className="row" key={i} style={{ marginBottom: 6 }}>
            <input style={{ width: 160 }} placeholder="Name" aria-label="Pattern name" maxLength={30} value={c.name} onChange={(e) => setF({ ...f, custom: f.custom.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)) })} required />
            <input style={{ flex: 1, fontFamily: "var(--mono)" }} placeholder="Regular expression" aria-label="Pattern" maxLength={300} value={c.pattern} onChange={(e) => setF({ ...f, custom: f.custom.map((x, j) => (j === i ? { ...x, pattern: e.target.value } : x)) })} required />
            <button type="button" className="btn sm" aria-label="Remove pattern" onClick={() => setF({ ...f, custom: f.custom.filter((_, j) => j !== i) })}>&times;</button>
          </div>
        ))}
      </Card>
      <Card title="Try it">
        <textarea rows={3} value={sample} onChange={(e) => setSample(e.target.value)} aria-label="Sample text" maxLength={5000} />
        <div className="row" style={{ marginTop: 8 }}><button type="button" className="btn" onClick={test}>Show what is stored and what the AI sees</button></div>
        {pv && (
          <dl className="kv" style={{ marginTop: 10 }}>
            <dt>Stored and shown</dt><dd><code style={{ whiteSpace: "pre-wrap" }}>{pv.stored}</code></dd>
            <dt>Sent to the AI</dt><dd><code style={{ whiteSpace: "pre-wrap" }}>{pv.ai}</code></dd>
          </dl>
        )}
      </Card>
      <div className="row"><button className="btn primary" disabled={busy}>{busy ? "Saving..." : "Save privacy settings"}</button></div>
    </form>
  );
}

// ---------------- Incidents: resolve targets, teams, service dependencies ----------------
const TARGET_SEVS = [["CRITICAL", "Critical"], ["HIGH", "High"], ["MEDIUM", "Medium"], ["LOW", "Low"], ["INFO", "Info"]];

export function IncidentSettings() {
  const { data, error, reload } = useLoad(() => api("/api/settings/incidents"));
  const [targets, setTargets] = useState(null);
  const [teams, setTeams] = useState(null);
  const [deps, setDeps] = useState(null);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data && targets === null) {
      setTargets(Object.fromEntries(Object.entries(data.targets).map(([k, v]) => [k, String(v)])));
      setTeams(data.teams.join("\n"));
      setDeps(data.deps_text);
    }
  }, [data, targets]);
  if (error) return <ErrorBox error={error} onRetry={reload} />;
  if (!data || targets === null) return <Spinner />;
  async function save() {
    setBusy(true);
    setMsg(null);
    try {
      const t = {};
      for (const [k] of TARGET_SEVS) {
        const n = Number(targets[k]);
        if (!Number.isInteger(n) || n < 1) throw new Error(`The ${k.toLowerCase()} target must be a whole number of minutes`);
        t[k] = n;
      }
      await api("/api/settings/incidents", { method: "PUT", body: { targets: t, teams: teams.split("\n").map((x) => x.trim()).filter(Boolean), deps_text: deps } });
      setMsg({ ok: true, text: "Saved" });
      await reload(true);
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  }
  const human = (m) => { const n = Number(m); if (!n) return ""; if (n < 60) return `${n} min`; if (n < 2880) return `${+(n / 60).toFixed(1)} h`; return `${+(n / 1440).toFixed(1)} days`; };
  return (
    <div className="stack">
      {msg && <div className={`alert ${msg.ok ? "alert-ok" : "alert-err"}`} role={msg.ok ? "status" : "alert"}>{msg.text}</div>}
      <Card title="Resolve targets">
        <p className="muted" style={{ marginTop: 0 }}>Time from when an incident opens until it should be resolved. The list and each incident show a timer that turns amber at 75% and red when the target passes.</p>
        <div className="form-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))" }}>
          {TARGET_SEVS.map(([k, l]) => (
            <Field key={k} label={`${l} (minutes)`} hint={human(targets[k])}>
              <input type="number" min="1" max={129600} value={targets[k]} onChange={(e) => setTargets({ ...targets, [k]: e.target.value })} />
            </Field>
          ))}
        </div>
      </Card>
      <Card title="Teams">
        <p className="muted" style={{ marginTop: 0 }}>Teams can own incidents, like people can. One per line, for example “Payments on-call”.</p>
        <textarea aria-label="Teams, one per line" rows={5} value={teams} onChange={(e) => setTeams(e.target.value)} placeholder={"Payments on-call\nPlatform team"} style={{ fontFamily: "var(--sans)", fontSize: 14 }} />
      </Card>
      <Card title="Service dependencies">
        <p className="muted" style={{ marginTop: 0 }}>Used by the map on each incident. LogFix also suggests links on its own when an error names another service. One per line: the caller, an arrow, then the service it calls.</p>
        <textarea aria-label="Service dependencies" rows={7} value={deps} onChange={(e) => setDeps(e.target.value)} placeholder={"web-checkout -> api-gateway\napi-gateway -> payment-service\npayment-service -> payments-db"} />
      </Card>
      <div className="row"><button className="btn primary" disabled={busy} onClick={save}>Save</button></div>
    </div>
  );
}
