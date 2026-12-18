// About: who built LogFix AI (admins can edit it) and what the tool does.
import { useState } from "react";
import { api } from "../api.js";
import { Icon } from "../shell.jsx";
import { can, Card, ErrorBox, Field, Spinner, useLoad } from "../ui.jsx";

const FEATURES = [
  ["sources", "Every cloud in one place", "Reads Azure Log Analytics, AWS CloudWatch and GCP Cloud Logging, plus GitHub Actions and Azure DevOps pipelines. Read-only, on a schedule or within seconds through webhooks."],
  ["incidents", "One alert per problem", "Repeated errors become one incident with a counter, duplicates from different sources are merged, and a fixed incident reopens if the error comes back."],
  ["report", "Root cause with evidence", "The AI searches the logs, past incidents and runbooks, and returns a root cause, a confidence level and the exact log lines behind it."],
  ["agents", "Nine-agent incident pipeline", "From spotting the spike to the ServiceNow ticket. Four agents use AI and five are plain rules, so it keeps working even when the AI is unavailable."],
  ["user", "Built for teamwork", "Priorities P1 to P4, owners, resolve-by clocks, comments that post to Teams, saved views, a service map and \u201cSeen before\u201d with past fixes."],
  ["spark", "Agent builder and Flows", "Build your own agents with no code, then connect them into flows that branch, ask a person to approve, and post to Teams."],
  ["chat", "Chat with your logs", "Ask questions in plain English, attach files or incidents, and choose a quick answer or a deep investigation."],
  ["code", "Code assistant", "Reads linked repositories and proposes fixes as diffs for review, and can open a pull request on GitHub."],
  ["graph", "Metrics with Grafana", "Dashboards for each cloud inside the app; Grafana alerts arrive as incidents."],
  ["key", "Secure by design", "Read-only access, passwords and personal data masked before storage and before the AI, encrypted credentials, company sign-in and an audit log."],
];
const STACK = ["Python 3.12 + FastAPI", "React 18 + Vite", "SQLite", "Amazon Bedrock or Azure OpenAI", "Own agent loop", "LangGraph (flows)", "LangSmith (optional tracing)", "Grafana", "Docker"];

const initials = (n) => (n || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("");

function Editor({ about, onSaved, onCancel }) {
  const [f, setF] = useState({ name: about.name, title: about.title || "", email: about.email_saved || "", show_email: about.show_email, bio: about.bio || "", links: about.links || [] });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const setLink = (i, patch) => setF({ ...f, links: f.links.map((l, j) => (j === i ? { ...l, ...patch } : l)) });
  async function save(e) {
    e.preventDefault(); setErr(""); setBusy(true);
    try { onSaved(await api("/api/about", { method: "PUT", body: { ...f, email: f.email || null, links: f.links.filter((l) => l.label || l.url) } })); }
    catch (e2) { setErr(e2.message); } finally { setBusy(false); }
  }
  return (
    <form className="stack" onSubmit={save}>
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      <div className="form-grid">
        <Field label="Name"><input value={f.name} maxLength={80} required onChange={(e) => setF({ ...f, name: e.target.value })} /></Field>
        <Field label="Title"><input value={f.title} maxLength={120} onChange={(e) => setF({ ...f, title: e.target.value })} placeholder="e.g. Creator of LogFix AI" /></Field>
        <Field label="Email"><input type="email" value={f.email} maxLength={254} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
        <Field label="Show the email to everyone signed in">
          <label className="row"><input type="checkbox" checked={f.show_email} onChange={(e) => setF({ ...f, show_email: e.target.checked })} /> Show it</label>
        </Field>
        <Field label="About me" full hint="Plain text. Leave an empty line between paragraphs.">
          <textarea className="about-bio-in" rows={7} maxLength={2000} value={f.bio} onChange={(e) => setF({ ...f, bio: e.target.value })} />
        </Field>
      </div>
      <div className="stack">
        <b>Links (https only, up to 4)</b>
        {f.links.map((l, i) => (
          <div key={i} className="about-link-row">
            <input aria-label="Link label" placeholder="Label, e.g. LinkedIn" maxLength={40} value={l.label} onChange={(e) => setLink(i, { label: e.target.value })} />
            <input aria-label="Link address" placeholder="https://" maxLength={300} value={l.url} onChange={(e) => setLink(i, { url: e.target.value })} />
            <button type="button" className="btn sm" aria-label="Remove link" onClick={() => setF({ ...f, links: f.links.filter((_, j) => j !== i) })}>&times;</button>
          </div>
        ))}
        {f.links.length < 4 && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => setF({ ...f, links: [...f.links, { label: "", url: "" }] })}>+ Add a link</button>}
      </div>
      <div className="row"><button className="btn primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button><button type="button" className="btn" onClick={onCancel}>Cancel</button></div>
    </form>
  );
}

export default function About({ user }) {
  const about = useLoad(() => api("/api/about"));
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState(false);
  const a = about.data;
  return (
    <>
      <div className="page-h"><h1>About</h1><span className="sub">who built LogFix AI, and what it does</span></div>
      <ErrorBox error={about.error} onRetry={about.reload} />
      {!a ? <Spinner /> : (
        <div className="stack">
          <Card title="About me" actions={can(user, "admin") && !editing && <button className="btn sm" onClick={() => { setEditing(true); setSaved(false); }}>Edit</button>}>
            {saved && <div className="alert alert-ok" role="status">Saved.</div>}
            {editing ? (
              <Editor about={a} onCancel={() => setEditing(false)} onSaved={() => { setEditing(false); setSaved(true); about.reload(true); }} />
            ) : (
              <div className="about-me">
                <div className="about-avatar" aria-hidden="true">{initials(a.name)}</div>
                <div className="about-body">
                  <h2>{a.name}</h2>
                  {a.title && <div className="about-title">{a.title}</div>}
                  <div className="about-contact">
                    {a.email && <a href={`mailto:${a.email}`}><Icon name="mail" />{a.email}</a>}
                    {(a.links || []).map((l) => <a key={l.url} href={l.url} target="_blank" rel="noopener noreferrer nofollow"><Icon name="link" />{l.label}</a>)}
                  </div>
                  {(a.bio || "").split(/\n\s*\n/).filter(Boolean).map((p, i) => <p key={i}>{p}</p>)}
                </div>
              </div>
            )}
          </Card>
          <Card title="About LogFix AI">
            <p className="about-lead">LogFix AI reads application and pipeline logs from Azure, AWS and GCP, spots incidents, explains the likely root cause with the log lines as evidence, and tells the right people. Your data stays in your own deployment; only masked text goes to the AI model.</p>
            <div className="about-feats">
              {FEATURES.map(([icon, title, text]) => (
                <div key={title} className="about-feat">
                  <span className="about-ico" aria-hidden="true"><Icon name={icon} /></span>
                  <div><b>{title}</b><p>{text}</p></div>
                </div>
              ))}
            </div>
            <h3 className="about-h3">Built with</h3>
            <div className="about-chips">{STACK.map((s) => <span key={s} className="chip">{s}</span>)}</div>
            <p className="muted about-ver">Version {a.version}</p>
          </Card>
        </div>
      )}
    </>
  );
}
