// Flows: connect agents into steps (agent → branch → approval → action), test them on a past incident,
// switch them on, and decide approval steps. Runs on the server with LangGraph; this file is only the screens.
import { useMemo, useState } from "react";
import { api } from "../api.js";
import { Markdown } from "../md.jsx";
import { can, Card, Empty, ErrorBox, Field, fmtTime, Spinner, useInterval, useLoad } from "../ui.jsx";

const STATUS = { active: ["ok", "Active"], draft: ["", "Draft"], pending: ["warn", "Waiting for approval"], approved: ["ok", "Approved"], rejected: ["bad", "Rejected"] };
const RUN = { running: "Running", waiting: "Waiting for approval", done: "Done", failed: "Failed", rejected: "Not approved", stopped: "Stopped" };
const RUN_CLS = { running: "", waiting: "warn", done: "ok", failed: "bad", rejected: "bad", stopped: "" };
const START = { manual: "Started by hand", incident: "New incident", ci_failure: "Failed build or deploy", schedule: "On a schedule" };
const KIND = {
  agent: ["Agent", "Runs one of your agents"],
  investigate: ["Investigate", "Full root cause investigation"],
  branch: ["Branch", "Go one way or another"],
  approval: ["Approval", "A person must say yes"],
  action: ["Action", "Comment, Teams or event"],
};
const ACTION = { comment: "Add a note to the incident", teams: "Post to Teams", event: "Send an event (automation hook)" };
const BOX_W = 176, BOX_H = 62, GAP_X = 26, GAP_Y = 46;

const outs = (s) => (s.type === "branch" ? [...(s.cases || []).map((c) => c.next), s.else] : [s.next]);
const startLine = (st) => {
  if (!st) return "";
  if (st.type === "incident") return `${START.incident}: ${(st.severities || []).join(", ")}${st.services?.length ? ` · ${st.services.join(", ")}` : ""}`;
  if (st.type === "schedule") return st.every === "hourly" ? "Every hour" : `Every day at ${st.at || "09:00"} UTC`;
  return START[st.type] || st.type;
};
const blankFlow = () => ({ name: "", description: "", category: "", scope: "personal", definition: { start: { type: "manual" }, steps: [], limits: { token_cap: 100000 } } });

export default function FlowsPanel({ user, header, setMsg }) {
  const admin = can(user, "admin");
  const [view, setView] = useState("available");
  const [edit, setEdit] = useState(null);
  const [runFor, setRunFor] = useState(null);      // {flow, test}
  const [showRun, setShowRun] = useState(null);    // run id
  const [history, setHistory] = useState(null);    // flow
  const list = useLoad(() => api(`/api/flows?view=${view}`), [view]);
  const opts = useLoad(() => api("/api/flows/options"));
  const refresh = () => list.reload(true);

  async function act(fn, ok) {
    setMsg(null);
    try { await fn(); setMsg({ ok }); refresh(); } catch (e) { setMsg({ error: e.message }); }
  }
  const fromTemplate = (t) => act(() => api(`/api/flows/templates/${t.key}`, { method: "POST" }),
    `Added "${t.name}" as your own flow, with the agents it needs. Test it on a past incident before switching it on.`);
  const toggle = (f) => act(() => api(`/api/flows/${f.id}/enable`, { method: "POST", body: { enabled: !f.enabled } }), f.enabled ? `"${f.name}" is off.` : `"${f.name}" is on: it starts by itself now.`);
  const submit = (f) => act(() => api(`/api/flows/${f.id}/submit`, { method: "POST" }), `Sent "${f.name}" for approval.`);
  const approve = (f) => act(() => api(`/api/flows/${f.id}/approve`, { method: "POST", body: {} }), `Approved "${f.name}".`);
  const reject = (f) => { const note = window.prompt(`Why is "${f.name}" rejected? The owner sees this.`); if (note && note.trim()) act(() => api(`/api/flows/${f.id}/reject`, { method: "POST", body: { note } }), `Rejected "${f.name}".`); };
  const del = (f) => { if (window.confirm(`Delete the flow "${f.name}"? Its run history goes too.`)) act(() => api(`/api/flows/${f.id}`, { method: "DELETE" }), `Deleted "${f.name}".`); };

  if (edit) return <FlowEditor init={edit} user={user} opts={opts.data} onClose={(m) => { setEdit(null); if (m) setMsg({ ok: m }); refresh(); }} onRun={(id) => setShowRun(id)} showRun={showRun} closeRun={() => setShowRun(null)} />;

  const tabs = [["available", "Available to me"], ["mine", "Built by me"], ...(admin ? [["review", "Waiting for approval"], ["all", "All flows"]] : [])];
  return (
    <>
      {header}
      <div className="row fl-top">
        <div className="tabs" role="tablist" style={{ marginBottom: 0 }}>{tabs.map(([k, l]) => <button key={k} role="tab" className="tab" aria-selected={view === k} onClick={() => setView(k)}>{l}</button>)}</div>
        <button className="btn primary right" onClick={() => setEdit(blankFlow())}>+ Create flow</button>
      </div>
      <div className="fl-tpls" aria-label="Start from a template">
        {(opts.data?.templates || []).map((t) => (
          <button key={t.key} className="fl-tpl" onClick={() => fromTemplate(t)}>
            <b>{t.name}</b><span>{t.description}</span>
            <em>{START[t.start]} · {t.steps} steps · use this template</em>
          </button>
        ))}
      </div>
      <ErrorBox error={list.error || opts.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : (list.data || []).length === 0 ? (
        <Empty>{view === "review" ? "No flows are waiting for approval." : "No flows yet. Start from a template above, or click “Create flow”."}</Empty>
      ) : (
        <div className="stack">{list.data.map((f) => {
          const [cls, label] = STATUS[f.status] || ["", f.status];
          const auto = f.start_type !== "manual";
          return (
            <Card key={f.id} className="ab-card">
              <div className="ab-row">
                <div className="ab-main">
                  <div className="row">
                    <h3 style={{ margin: 0 }}>{f.name}</h3>
                    <span className="badge">{f.scope === "team" ? "Team" : "Personal"}</span>
                    {f.category && <span className="badge ab-catb">{f.category}</span>}
                    {auto && !!f.has_version_in_use && <span className={`badge ${f.enabled ? "ok" : ""}`}>{f.enabled ? "On" : "Off"}</span>}
                  </div>
                  <div className="ab-desc">{f.description || <span className="muted">No description</span>}</div>
                  <div className="ab-meta">
                    <span className={`badge ${cls}`}>{label}</span>
                    <span>{startLine(f.definition.start)}</span>
                    <span>{f.definition.steps.length} step{f.definition.steps.length === 1 ? "" : "s"}</span>
                    <span>{f.owner_name}</span>
                    {!!f.in_use_version && <span>version {f.in_use_version} in use</span>}
                    {f.can_edit && !f.tested && <span className="warn-t">not tested since the last change</span>}
                    {f.can_edit && f.scope === "team" && f.changed_since_approval && <span className="warn-t">a change is waiting for approval</span>}
                    {f.waiting > 0 && <span className="warn-t">{f.waiting} waiting for approval</span>}
                    {f.last_run && <span>last run {fmtTime(f.last_run.started_at)}: {RUN[f.last_run.status] || f.last_run.status}{f.last_run.test ? " (test)" : ""}</span>}
                  </div>
                  {f.status === "rejected" && f.review_note && <div className="alert alert-err ab-note">Reviewer: {f.review_note}</div>}
                </div>
                <div className="ab-acts">
                  {f.can_run && <button className="btn sm primary" onClick={() => setRunFor({ flow: f, test: false })}>Run</button>}
                  {f.can_edit && <button className="btn sm" onClick={() => setRunFor({ flow: f, test: true })}>Test run</button>}
                  <button className="btn sm" onClick={() => setEdit(f)}>{f.can_edit ? "Edit" : "View"}</button>
                  <button className="btn sm" onClick={() => setHistory(f)}>Runs</button>
                  {f.can_edit && auto && f.has_version_in_use && (f.enabled || f.tested) && <button className="btn sm" onClick={() => toggle(f)}>{f.enabled ? "Switch off" : "Switch on"}</button>}
                  {f.can_edit && f.scope === "team" && ["draft", "rejected"].includes(f.status) && <button className="btn sm" onClick={() => submit(f)}>Submit</button>}
                  {f.can_review && <><button className="btn sm ok" onClick={() => approve(f)}>&#10003; Approve</button><button className="btn sm danger" onClick={() => reject(f)}>Reject</button></>}
                  {f.can_edit && <button className="btn sm danger" onClick={() => del(f)}>Delete</button>}
                </div>
              </div>
            </Card>
          );
        })}</div>
      )}
      {admin && view !== "review" && <div style={{ marginTop: 16 }}><HooksCard /></div>}
      {runFor && <RunDialog flow={runFor.flow} test={runFor.test} incidents={opts.data?.incidents || []} onClose={(rid) => { setRunFor(null); if (rid) { setShowRun(rid); refresh(); } }} />}
      {history && <RunsDialog flow={history} onOpen={(rid) => { setHistory(null); setShowRun(rid); }} onClose={() => setHistory(null)} />}
      {showRun && <RunView runId={showRun} user={user} onClose={() => { setShowRun(null); refresh(); }} />}
    </>
  );
}

// ---------- run a flow ----------
function needsIncident(d) {
  return ["incident", "ci_failure"].includes(d.start.type) || d.steps.some((s) => s.type === "investigate" || (s.type === "action" && s.action === "comment") || (s.type === "branch" && (s.on || "").startsWith("incident.")));
}

function RunDialog({ flow, test, incidents, onClose }) {
  const need = needsIncident(flow.definition);
  const [iid, setIid] = useState(need && incidents[0] ? String(incidents[0].id) : "");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function go(e) {
    e.preventDefault(); setErr(""); setBusy(true);
    try { const r = await api(`/api/flows/${flow.id}/run`, { method: "POST", body: { test, incident_id: iid ? Number(iid) : null } }); onClose(r.run_id); }
    catch (e2) { setErr(e2.message); setBusy(false); }
  }
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" role="dialog" aria-modal="true" aria-labelledby="run-t" onSubmit={go} onKeyDown={(e) => e.key === "Escape" && onClose()}>
        <h2 id="run-t">{test ? "Test run" : "Run"}: {flow.name}</h2>
        <p className="sub muted">{test
          ? "Runs the version you are editing on a past incident. Approvals are skipped and nothing is posted or sent: you see what would happen."
          : "Runs the version in use. Approval steps wait for a person; then comments, Teams posts and events really go out."}</p>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        <Field label={need ? "Incident to work on" : "Incident (optional)"}>
          <select value={iid} onChange={(e) => setIid(e.target.value)}>
            {!need && <option value="">No incident</option>}
            {incidents.map((i) => <option key={i.id} value={i.id}>#{i.id} {i.severity} · {i.title.slice(0, 80)}</option>)}
          </select>
        </Field>
        {need && !incidents.length && <div className="alert">There are no incidents yet. Collect some logs first (or use a demo source).</div>}
        <div className="modal-foot"><button type="button" className="btn" onClick={() => onClose()}>Cancel</button><button className="btn primary" disabled={busy || (need && !iid)}>{busy ? "Starting…" : test ? "Start test run" : "Start run"}</button></div>
      </form>
    </div>
  );
}

function RunsDialog({ flow, onOpen, onClose }) {
  const runs = useLoad(() => api(`/api/flows/${flow.id}/runs`), [flow.id]);
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal fl-runs" role="dialog" aria-modal="true" aria-labelledby="runs-t" onKeyDown={(e) => e.key === "Escape" && onClose()}>
        <h2 id="runs-t">Runs: {flow.name}</h2>
        <ErrorBox error={runs.error} onRetry={runs.reload} />
        {runs.loading && !runs.data ? <Spinner /> : (runs.data || []).length === 0 ? <Empty>No runs yet.</Empty> : (
          <div className="fl-runlist">{runs.data.map((r) => (
            <button key={r.id} className="fl-runrow" onClick={() => onOpen(r.id)}>
              <span className={`badge ${RUN_CLS[r.status] || ""}`}>{RUN[r.status] || r.status}</span>
              <span>{fmtTime(r.started_at)}</span>
              <span className="muted">{r.test ? "test" : r.trigger}{r.incident_id ? ` · incident #${r.incident_id}` : ""} · {r.tokens.toLocaleString()} tokens</span>
              {r.error && <span className="fl-err">{r.error}</span>}
            </button>
          ))}</div>
        )}
        <div className="modal-foot"><button className="btn" onClick={onClose}>Close</button></div>
      </div>
    </div>
  );
}

function StepOutput({ s }) {
  const o = s.output || {};
  if (s.status === "waiting") return <div className="muted">Waiting for a person to approve.</div>;
  if (s.kind === "branch") return <div>Value <b>{String(o.value ?? "none")}</b>: {o.matched === "else" ? "no case matched, took the “otherwise” path" : <>matched <b>{o.matched}</b></>} → {o.went_to === "__end__" ? "end" : o.went_to}</div>;
  if (s.kind === "approval") return o.dry_run ? <div className="muted">{o.note}</div> : <div>{o.approved ? "Approved" : "Not approved"} by {o.by}{o.note ? `: ${o.note}` : ""}</div>;
  if (s.kind === "action") return (
    <div>
      {o.warning ? <div className="warn-t">Warning: a real run would fail here. {o.warning}.</div> : null}
      {o.dry_run ? <span className="muted">Test run: nothing was sent. It would have done: {ACTION[o.action]}</span> : <>Done: {ACTION[o.action]}</>}
      {o.text && <pre className="fl-pre">{o.text}</pre>}
    </div>
  );
  return (
    <>
      {o.agent && <div className="muted">{o.agent}{o.agent_version ? ` (version ${o.agent_version})` : ""}</div>}
      {o.fields && Object.keys(o.fields).length > 0 && <div className="ab-fields">{Object.entries(o.fields).map(([k, v]) => <span key={k} className="chip">{k}: {String(v)}</span>)}</div>}
      {(o.field_problems || []).length > 0 && <div className="warn-t">{o.field_problems.join("; ")}</div>}
      {o.answer && <div className="fl-answer"><Markdown text={o.answer} /></div>}
      {!!o.investigation_id && <a href={`#/rca/${o.investigation_id}`}>Open the root cause report</a>}
    </>
  );
}

export function RunView({ runId, user, onClose }) {
  const run = useLoad(() => api(`/api/flow-runs/${runId}`), [runId]);
  const live = ["running", "waiting"].includes(run.data?.status);
  useInterval(() => run.reload(true), 1500, live);
  const [err, setErr] = useState("");
  async function decide(a, approve) {
    setErr("");
    const note = approve ? "" : window.prompt("Why not? The flow's owner sees this.");
    if (!approve && !(note && note.trim())) return;
    try { await api(`/api/flow-approvals/${a.id}/decide`, { method: "POST", body: { approve, note: note || "" } }); run.reload(true); } catch (e) { setErr(e.message); }
  }
  async function stop() {
    if (!window.confirm("Stop this run? Steps already done stay done.")) return;
    try { await api(`/api/flow-runs/${runId}/stop`, { method: "POST" }); run.reload(true); } catch (e) { setErr(e.message); }
  }
  const r = run.data;
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal fl-run" role="dialog" aria-modal="true" aria-labelledby="rv-t" onKeyDown={(e) => e.key === "Escape" && onClose()}>
        <div className="row"><h2 id="rv-t">{r ? `${r.flow.name}: run #${r.id}` : "Run"}</h2>{r && <span className={`badge ${RUN_CLS[r.status] || ""}`}>{RUN[r.status] || r.status}{r.test ? " (test)" : ""}</span>}{live && <span className="spin" aria-hidden="true" />}</div>
        <ErrorBox error={run.error || err} onRetry={run.reload} />
        {!r ? <Spinner /> : (
          <>
            <div className="ab-meta">
              <span>{fmtTime(r.started_at)}</span><span>{r.test ? "test run" : r.trigger}{r.started_by ? ` by ${r.started_by}` : ""}</span>
              {!!r.incident_id && <a href={`#/incidents/${r.incident_id}`}>incident #{r.incident_id}</a>}
              <span>{(r.tokens || 0).toLocaleString()} tokens</span>
            </div>
            {r.error && <div className="alert alert-err">{r.error}</div>}
            {!!r.test && r.status === "done" && (() => {
              const warns = r.steps.filter((s) => s.output?.warning).length;
              return warns ? <div className="alert">Test finished with {warns} warning{warns === 1 ? "" : "s"} (see below). Nothing was posted or sent.</div>
                : <div className="alert alert-ok">Test passed. Nothing was posted or sent{r.definition.start.type !== "manual" ? "; you can switch this version on" : ""}.</div>;
            })()}
            {(r.approvals || []).filter((a) => a.status === "waiting").map((a) => (
              <div key={a.id} className="fl-ask">
                <b>{a.title}</b>
                <div className="fl-answer"><Markdown text={a.message || "Carry on?"} /></div>
                {can(user, a.role) ? (
                  <div className="row"><button className="btn sm ok" onClick={() => decide(a, true)}>&#10003; Approve</button><button className="btn sm danger" onClick={() => decide(a, false)}>Reject</button></div>
                ) : <div className="muted">Needs someone with the {a.role} role.</div>}
              </div>
            ))}
            <ol className="fl-steps">{r.steps.map((s) => (
              <li key={s.step_id} className={`fl-step st-${s.status}`}>
                <div className="row"><span className="fl-kind">{KIND[s.kind]?.[0] || s.kind}</span><b>{s.name}</b>
                  <span className={`badge ${s.status === "ok" ? "ok" : s.status === "failed" || s.status === "rejected" ? "bad" : s.status === "waiting" ? "warn" : ""}`}>{s.status === "skipped" ? "dry run" : s.status}</span>
                  <span className="muted right">{s.ms != null ? `${(s.ms / 1000).toFixed(1)}s` : ""}{s.tokens ? ` · ${s.tokens.toLocaleString()} tokens` : ""}</span></div>
                {s.error ? <div className="fl-err">{s.error}</div> : <StepOutput s={s} />}
              </li>
            ))}</ol>
          </>
        )}
        <div className="modal-foot">{r && live && r.can_stop !== false && <button className="btn danger" onClick={stop}>Stop run</button>}<button className="btn" onClick={onClose}>Close</button></div>
      </div>
    </div>
  );
}

// ---------- approvals inbox ----------
export function FlowApprovals({ user, list }) {
  const [open, setOpen] = useState(null);
  return (
    <>
      <p className="muted" style={{ marginTop: 0 }}>Flow steps that are paused until a person says yes. Nothing leaves LogFix (Teams posts, events) until then.</p>
      <ErrorBox error={list.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : (list.data || []).length === 0 ? <Empty>Nothing is waiting for approval.</Empty> : (
        <div className="stack">{list.data.map((a) => (
          <Card key={a.id}>
            <div className="ab-row">
              <div className="ab-main">
                <h3 style={{ margin: 0 }}>{a.title}</h3>
                <div className="ab-meta"><span>asked {fmtTime(a.requested_at)}</span>{!!a.incident_id && <a href={`#/incidents/${a.incident_id}`}>incident #{a.incident_id}</a>}<span>needs: {a.role}</span></div>
                <div className="fl-answer fl-clip"><Markdown text={a.message || "Carry on?"} /></div>
              </div>
              <div className="ab-acts"><button className="btn sm primary" onClick={() => setOpen(a.run_id)}>{a.can_decide ? "Review and decide" : "View"}</button></div>
            </div>
          </Card>
        ))}</div>
      )}
      {open && <RunView runId={open} user={user} onClose={() => { setOpen(null); list.reload(true); }} />}
    </>
  );
}

// ---------- editor ----------
function layout(steps) {
  // depth = longest path from the first step (flows have no loops), columns spread within a row
  const by = Object.fromEntries(steps.map((s) => [s.id, s]));
  const depth = {};
  const visit = (id, d, seen) => {
    if (!by[id] || seen.has(id)) return;
    depth[id] = Math.max(depth[id] ?? -1, d);
    const next = new Set(seen).add(id);
    outs(by[id]).forEach((n) => n && visit(n, d + 1, next));
  };
  if (steps[0]) visit(steps[0].id, 1, new Set());
  steps.forEach((s) => { if (depth[s.id] == null) depth[s.id] = 1; });     // not connected yet
  const rows = {};
  steps.forEach((s) => { (rows[depth[s.id]] ||= []).push(s.id); });
  const maxDepth = Math.max(1, ...Object.values(depth));
  const widest = Math.max(1, ...Object.values(rows).map((r) => r.length));
  const W = widest * (BOX_W + GAP_X) + GAP_X;
  const pos = { __start__: { x: W / 2 - BOX_W / 2, y: 12 } };
  Object.entries(rows).forEach(([d, ids]) => {
    const rowW = ids.length * (BOX_W + GAP_X) - GAP_X;
    ids.forEach((id, i) => { pos[id] = { x: (W - rowW) / 2 + i * (BOX_W + GAP_X), y: 12 + Number(d) * (BOX_H + GAP_Y) }; });
  });
  pos.__end__ = { x: W / 2 - BOX_W / 2, y: 12 + (maxDepth + 1) * (BOX_H + GAP_Y) };
  return { pos, W, H: pos.__end__.y + BOX_H / 1.5 + 16 };
}

function Canvas({ def, sel, setSel, names }) {
  const { pos, W, H } = useMemo(() => layout(def.steps), [def.steps]);
  const edges = [];
  if (def.steps[0]) edges.push({ from: "__start__", to: def.steps[0].id });
  def.steps.forEach((s) => {
    if (s.type === "branch") {
      (s.cases || []).forEach((c) => edges.push({ from: s.id, to: c.next || "__end__", label: c.equals || "?" }));
      edges.push({ from: s.id, to: s.else || "__end__", label: "otherwise" });
    } else edges.push({ from: s.id, to: s.next || "__end__" });
  });
  const box = (id, label, sub, kind) => (
    <button key={id} type="button" className={`fl-box k-${kind} ${sel === id ? "on" : ""}`} style={{ left: pos[id].x, top: pos[id].y, width: BOX_W, height: kind === "end" ? BOX_H / 1.5 : BOX_H }}
      onClick={() => setSel(id)} aria-pressed={sel === id} aria-label={`${label}: ${sub}`}>
      <span className="fl-kind">{kind === "start" ? "Start" : kind === "end" ? "End" : KIND[kind]?.[0]}</span>
      {kind !== "end" && kind !== "start" && <b>{label}</b>}
      {kind === "start" ? <b>{sub}</b> : kind !== "end" && <small>{sub}</small>}
    </button>
  );
  return (
    <div className="fl-canvas" style={{ height: H }}>
      <div className="fl-inner" style={{ width: W, height: H }}>
        <svg width={W} height={H} aria-hidden="true">
          <defs><marker id="fl-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="currentColor" /></marker></defs>
          {edges.map((e, i) => {
            const a = pos[e.from], b = pos[e.to];
            if (!a || !b) return null;
            const x1 = a.x + BOX_W / 2, y1 = a.y + BOX_H, x2 = b.x + BOX_W / 2, y2 = b.y - 2;
            const back = y2 <= y1;
            const d = back ? `M${x1},${y1} C${x1 + 90},${y1 + 60} ${x2 + 90},${y2 - 60} ${x2},${y2}` : `M${x1},${y1} C${x1},${(y1 + y2) / 2} ${x2},${(y1 + y2) / 2} ${x2},${y2}`;
            return (
              <g key={i} className="fl-edge">
                <path d={d} fill="none" stroke="currentColor" strokeWidth="1.5" markerEnd="url(#fl-arrow)" />
                {e.label && <text x={(x1 + x2) / 2} y={(y1 + y2) / 2 - 2} textAnchor="middle" className="fl-elabel">{e.label.length > 16 ? `${e.label.slice(0, 15)}…` : e.label}</text>}
              </g>
            );
          })}
        </svg>
        {box("__start__", "Start", startLine(def.start), "start")}
        {def.steps.map((s) => box(s.id, s.name || s.id, s.type === "agent" ? names[s.agent_id] || "choose an agent" : s.type === "action" ? ({ comment: "note on the incident", teams: "Teams post", event: `event to ${s.hook || "?"}` }[s.action] || "choose an action") : s.type === "branch" ? `on ${s.on || "?"}` : s.type === "approval" ? `${s.role || "analyst"} approves` : "root cause report", s.type))}
        {box("__end__", "End", "", "end")}
      </div>
    </div>
  );
}

function newId(steps, type) {
  const base = { agent: "agent", investigate: "rca", branch: "route", approval: "ok", action: "act" }[type];
  for (let i = 1; ; i++) { const id = i === 1 ? base : `${base}${i}`; if (!steps.some((s) => s.id === id)) return id; }
}

function FlowEditor({ init, user, opts, onClose, onRun, showRun, closeRun }) {
  const [f, setF] = useState(() => ({ ...init, definition: JSON.parse(JSON.stringify(init.definition)) }));
  const [saved, setSaved] = useState(init.id ? init : null);
  const [sel, setSel] = useState("__start__");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [testing, setTesting] = useState(false);
  const readOnly = Boolean(init.id && !init.can_edit);
  const def = f.definition;
  const agents = opts?.agents || [];
  const names = Object.fromEntries(agents.map((a) => [a.id, a.name]));
  const dirty = !saved || JSON.stringify({ n: saved.name, d: saved.description, c: saved.category, x: saved.definition }) !== JSON.stringify({ n: f.name, d: f.description, c: f.category, x: def });
  const setDef = (fn) => setF((o) => ({ ...o, definition: fn(JSON.parse(JSON.stringify(o.definition))) }));
  const step = def.steps.find((s) => s.id === sel);

  function add(type) {
    const id = newId(def.steps, type);
    setDef((d) => {
      const s = { id, type, name: KIND[type][0], next: null };
      if (type === "agent") Object.assign(s, { agent_id: agents[0]?.id ?? null, prompt: "{incident}" });
      if (type === "branch") Object.assign(s, { on: "incident.severity", cases: [{ equals: "CRITICAL", next: null }], else: null });
      if (type === "approval") Object.assign(s, { role: "analyst", message: "Carry on?\n\n{last.answer}" });
      if (type === "action") Object.assign(s, { action: "teams", text: "{incident.title}\n\n{last.answer}" });
      const cur = d.steps.find((x) => x.id === sel);
      if (cur && cur.type !== "branch" && !cur.next) cur.next = id;          // connect to the selected step
      d.steps.push(s);
      return d;
    });
    setSel(id);
  }
  function remove(id) {
    setDef((d) => {
      d.steps = d.steps.filter((s) => s.id !== id);
      d.steps.forEach((s) => {
        if (s.next === id) s.next = null;
        if (s.else === id) s.else = null;
        (s.cases || []).forEach((c) => { if (c.next === id) c.next = null; });
      });
      return d;
    });
    setSel("__start__");
  }
  const upd = (patch) => setDef((d) => { Object.assign(d.steps.find((s) => s.id === sel), patch); return d; });

  async function save(e) {
    e?.preventDefault(); setErr(""); setBusy(true);
    try {
      const body = { name: f.name, description: f.description, category: f.category || "", scope: f.scope, definition: def };
      const r = await api(saved ? `/api/flows/${saved.id}` : "/api/flows", { method: saved ? "PUT" : "POST", body });
      setSaved(r); setF((o) => ({ ...o, definition: r.definition }));
      return r;
    } catch (e2) { setErr(e2.message); return null; } finally { setBusy(false); }
  }

  const branchOn = [["incident.severity", "Incident severity"], ["incident.service", "Incident service"], ["incident.source", "Incident source"],
    ...def.steps.filter((s) => s.type === "agent").flatMap((s) => (agents.find((a) => a.id === s.agent_id)?.choice_fields || []).map((cf) => [`${s.id}.${cf.name}`, `${s.name}: ${cf.name}`]))];
  const choicesFor = (on) => {
    if (on === "incident.severity") return opts?.severities || [];
    const [sid, field] = (on || "").split(".");
    const st = def.steps.find((s) => s.id === sid);
    return (agents.find((a) => a.id === st?.agent_id)?.choice_fields || []).find((c) => c.name === field)?.choices || null;
  };
  const nextSel = (value, onChange, label = "Then go to") => (
    <Field label={label}>
      <select value={value || ""} onChange={(e) => onChange(e.target.value || null)} disabled={readOnly}>
        <option value="">End the flow</option>
        {def.steps.filter((s) => s.id !== sel).map((s) => <option key={s.id} value={s.id}>{s.name} ({s.id})</option>)}
      </select>
    </Field>
  );
  const st = def.start;
  const setStart = (patch) => setDef((d) => { d.start = { ...d.start, ...patch }; return d; });

  return (
    <>
      <div className="page-h">
        <button className="btn sm" onClick={() => (!dirty || readOnly || window.confirm("Leave without saving?")) && onClose(null)}>&larr; Flows</button>
        <h1>{saved ? (readOnly ? f.name : `Edit: ${saved.name}`) : "New flow"}</h1>
        {!readOnly && <div className="row right">
          {saved && <button className="btn" disabled={busy || dirty} title={dirty ? "Save first" : ""} onClick={() => setTesting(true)}>Test run</button>}
          <button className="btn primary" disabled={busy || !dirty} onClick={save}>{busy ? "Saving…" : saved ? "Save changes" : "Save flow"}</button>
        </div>}
      </div>
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      {saved && !dirty && !readOnly && <div className={`alert ${saved.tested ? "alert-ok" : ""}`}>{saved.tested
        ? (saved.scope === "team" && saved.status !== "approved" ? "Tested. You can submit it for approval from the list."
          : def.start.type === "manual" ? "Tested. Run it from the list whenever you need it." : "Tested. This version can be switched on from the list.")
        : `Saved. Next: a test run on a past incident${saved.scope === "team" ? ", then submit it for approval" : def.start.type === "manual" ? "" : ", then switch it on"}.`}</div>}
      <div className="fl-edit">
        <div className="stack">
          <Card>
            <div className="form-grid">
              <Field label="Name"><input value={f.name} maxLength={80} disabled={readOnly} onChange={(e) => setF({ ...f, name: e.target.value })} placeholder="e.g. Payment incident triage" /></Field>
              <Field label="Category">
                <select value={f.category || ""} disabled={readOnly} onChange={(e) => setF({ ...f, category: e.target.value })}>
                  <option value="">No category</option>{(opts?.categories || []).map((c) => <option key={c}>{c}</option>)}
                </select>
              </Field>
              <Field label="Description" full><input value={f.description} maxLength={300} disabled={readOnly} onChange={(e) => setF({ ...f, description: e.target.value })} placeholder="What it does and who it is for" /></Field>
              {!init.id && <Field label="Who can use it" full hint={f.scope === "team" ? "Team flows can only use approved team agents, and an admin approves the flow before it runs." : "Only you. It can use your own agents and team agents."}>
                <select value={f.scope} onChange={(e) => setF({ ...f, scope: e.target.value })}>
                  <option value="personal">Personal: just me</option>{can(user, "analyst") && <option value="team">Team: everyone, after admin approval</option>}
                </select>
              </Field>}
            </div>
          </Card>
          <Card title={`Steps (${def.steps.length} of ${opts?.max_steps || 8})`} actions={!readOnly && (
            <div className="row fl-add">{Object.entries(KIND).map(([k, [l, hint]]) => <button key={k} type="button" className="btn sm" title={hint} disabled={def.steps.length >= (opts?.max_steps || 8) || (k === "agent" && !agents.length)} onClick={() => add(k)}>+ {l}</button>)}</div>
          )}>
            {!def.steps.length ? <Empty>Add a first step. Tip: start with an Agent, then a Branch on its answer, then an Approval before anything is posted.</Empty>
              : <Canvas def={def} sel={sel} setSel={setSel} names={names} />}
            {!agents.length && !readOnly && <p className="muted">You have no agents in use yet. Build one in the Agents tab first (a test run of an agent is not needed, but it must be saved).</p>}
          </Card>
        </div>
        <aside className="card fl-side" aria-label="Edit the selected step">
          {sel === "__start__" || sel === "__end__" || !step ? (
            <>
              <h3>How the flow starts</h3>
              <Field label="Start">
                <select value={st.type} disabled={readOnly} onChange={(e) => setStart({ type: e.target.value, ...(e.target.value === "incident" ? { severities: st.severities || ["CRITICAL", "HIGH"] } : {}), ...(e.target.value === "schedule" ? { every: "daily", at: "09:00" } : {}) })}>
                  {Object.entries(START).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </select>
              </Field>
              {st.type === "incident" && <>
                <fieldset className="fl-checks" disabled={readOnly}><legend>Severities that start it</legend>
                  {(opts?.severities || []).map((s) => <label key={s}><input type="checkbox" checked={(st.severities || []).includes(s)} onChange={(e) => setStart({ severities: e.target.checked ? [...(st.severities || []), s] : (st.severities || []).filter((x) => x !== s) })} /> {s}</label>)}
                </fieldset>
                <Field label="Only these services (optional)" hint="Comma-separated. Empty means every service."><input disabled={readOnly} value={(st.services || []).join(", ")} onChange={(e) => setStart({ services: e.target.value.split(",").map((x) => x.trim()).filter(Boolean) })} /></Field>
              </>}
              {["incident", "ci_failure"].includes(st.type) && (opts?.sources || []).length > 0 && (
                <fieldset className="fl-checks" disabled={readOnly}><legend>Only from these sources (none ticked = all)</legend>
                  {opts.sources.map((s) => <label key={s.id}><input type="checkbox" checked={(st.sources || []).includes(s.id)} onChange={(e) => setStart({ sources: e.target.checked ? [...(st.sources || []), s.id] : (st.sources || []).filter((x) => x !== s.id) })} /> {s.name}</label>)}
                </fieldset>
              )}
              {st.type === "schedule" && <div className="form-grid">
                <Field label="Every"><select disabled={readOnly} value={st.every || "daily"} onChange={(e) => setStart({ every: e.target.value })}><option value="daily">Day</option><option value="hourly">Hour</option></select></Field>
                {(st.every || "daily") === "daily" && <Field label="At (UTC)"><input type="time" disabled={readOnly} value={st.at || "09:00"} onChange={(e) => setStart({ at: e.target.value })} /></Field>}
              </div>}
              <p className="muted fl-note">{st.type === "manual" ? "Someone presses Run." : "After a test run, switch it on from the list. It never starts twice for the same incident, and at most 20 times an hour."}</p>
              <h3>Limits</h3>
              <Field label="Token limit per run" hint="The run stops before a step once this many AI tokens are used. Runs also stop after 15 minutes of work (time waiting for approval doesn't count).">
                <input type="number" min={10000} max={1000000} step={10000} disabled={readOnly} value={def.limits?.token_cap || 100000} onChange={(e) => setDef((d) => { d.limits = { token_cap: Number(e.target.value) }; return d; })} />
              </Field>
              <h3>What you can put in text</h3>
              <ul className="fl-help">
                <li><code>{"{incident}"}</code> the incident (title, severity, service, sample logs)</li>
                <li><code>{"{incident.title}"}</code>, <code>{"{incident.service}"}</code>, <code>{"{incident.severity}"}</code></li>
                <li><code>{"{last.answer}"}</code> the latest agent or investigation answer</li>
                <li><code>{"{step_id.answer}"}</code> or <code>{"{step_id.field}"}</code> a step's answer or answer field</li>
                <li><code>{"{digest}"}</code> today's open incidents and targets (for schedules)</li>
              </ul>
            </>
          ) : (
            <>
              <div className="row"><span className="fl-kind">{KIND[step.type][0]}</span><h3 style={{ margin: 0 }}>{step.name}</h3>{!readOnly && <button className="btn sm danger right" onClick={() => remove(step.id)}>Remove</button>}</div>
              <p className="muted fl-note">Step id <code>{step.id}</code>: use <code>{`{${step.id}.answer}`}</code> in later steps.</p>
              <Field label="Name"><input maxLength={60} disabled={readOnly} value={step.name} onChange={(e) => upd({ name: e.target.value })} /></Field>
              {step.type === "agent" && <>
                <Field label="Agent" hint={f.scope === "team" ? "Team flows can use approved team agents only." : "Your agents and team agents you can use."}>
                  <select disabled={readOnly} value={step.agent_id ?? ""} onChange={(e) => upd({ agent_id: Number(e.target.value) })}>
                    {step.agent_id == null && <option value="">Choose…</option>}
                    {agents.filter((a) => f.scope !== "team" || a.scope === "team").map((a) => <option key={a.id} value={a.id}>{a.name} ({a.scope === "team" ? "team" : "mine"}{a.choice_fields.length ? `, fields: ${a.choice_fields.map((c) => c.name).join(", ")}` : ""})</option>)}
                  </select>
                </Field>
                <Field label="What to ask it"><textarea rows={4} disabled={readOnly} value={step.prompt} onChange={(e) => upd({ prompt: e.target.value })} /></Field>
                {nextSel(step.next, (v) => upd({ next: v }))}
              </>}
              {step.type === "investigate" && <>
                <p className="muted">Runs the full root cause investigation on the incident (the same as “Investigate” on an incident page) and saves the report.</p>
                {nextSel(step.next, (v) => upd({ next: v }))}
              </>}
              {step.type === "approval" && <>
                <Field label="Who can approve"><select disabled={readOnly} value={step.role} onChange={(e) => upd({ role: e.target.value })}><option value="analyst">Any analyst or admin</option><option value="admin">Admins only</option></select></Field>
                <Field label="What they see" hint="They approve or reject in Waiting for approval. The run pauses until then (it survives restarts)."><textarea rows={4} disabled={readOnly} value={step.message} onChange={(e) => upd({ message: e.target.value })} /></Field>
                {nextSel(step.next, (v) => upd({ next: v }), "If approved, go to")}
              </>}
              {step.type === "action" && <>
                <Field label="Action" hint={step.action === "comment" ? "Stays inside LogFix." : "Leaves LogFix: an Approval step must come before it."}>
                  <select disabled={readOnly} value={step.action} onChange={(e) => upd({ action: e.target.value, ...(e.target.value === "event" ? { hook: opts?.hooks?.[0] || "" } : {}) })}>
                    {Object.entries(ACTION).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                  </select>
                </Field>
                {step.action === "event" && <Field label="Automation hook" hint={opts?.hooks?.length ? "Set up by an admin. Events are signed (X-LogFix-Signature)." : "No hooks yet: an admin adds them at the bottom of the Flows tab."}>
                  <select disabled={readOnly} value={step.hook || ""} onChange={(e) => upd({ hook: e.target.value })}>{(opts?.hooks || []).map((h) => <option key={h}>{h}</option>)}</select>
                </Field>}
                <Field label="Text"><textarea rows={4} disabled={readOnly} value={step.text} onChange={(e) => upd({ text: e.target.value })} /></Field>
                {nextSel(step.next, (v) => upd({ next: v }))}
              </>}
              {step.type === "branch" && <>
                <Field label="Decide on">
                  <select disabled={readOnly} value={step.on} onChange={(e) => upd({ on: e.target.value, cases: [{ equals: (choicesFor(e.target.value) || [""])[0] || "", next: null }] })}>
                    {!branchOn.some(([v]) => v === step.on) && <option value={step.on}>{step.on}</option>}
                    {branchOn.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </Field>
                {branchOn.length <= 3 && <p className="muted fl-note">To branch on an agent's answer, give that agent a “Choice from a list” answer field (Agents → Edit → Answers and tests).</p>}
                {(step.cases || []).map((c, i) => {
                  const ch = choicesFor(step.on);
                  const setCase = (patch) => upd({ cases: step.cases.map((x, j) => (j === i ? { ...x, ...patch } : x)) });
                  return (
                    <div key={i} className="fl-case">
                      <Field label={`If it is`}>
                        {ch ? <select disabled={readOnly} value={c.equals} onChange={(e) => setCase({ equals: e.target.value })}>{!ch.includes(c.equals) && <option value={c.equals}>{c.equals || "Choose…"}</option>}{ch.map((v) => <option key={v}>{v}</option>)}</select>
                          : <input disabled={readOnly} value={c.equals} maxLength={40} onChange={(e) => setCase({ equals: e.target.value })} />}
                      </Field>
                      {nextSel(c.next, (v) => setCase({ next: v }), "go to")}
                      {!readOnly && step.cases.length > 1 && <button type="button" className="btn sm" aria-label="Remove this case" onClick={() => upd({ cases: step.cases.filter((_, j) => j !== i) })}>&times;</button>}
                    </div>
                  );
                })}
                {!readOnly && step.cases.length < 6 && <button type="button" className="btn sm" onClick={() => upd({ cases: [...step.cases, { equals: "", next: null }] })}>+ Add a case</button>}
                {nextSel(step.else, (v) => upd({ else: v }), "Otherwise go to")}
              </>}
            </>
          )}
        </aside>
      </div>
      {testing && saved && <RunDialog flow={{ ...saved, definition: def }} test incidents={opts?.incidents || []} onClose={(rid) => { setTesting(false); if (rid) onRun(rid); }} />}
      {showRun && <RunView runId={showRun} user={user} onClose={async () => { closeRun(); try { setSaved(await api(`/api/flows/${saved.id}`)); } catch { /* keep */ } }} />}
    </>
  );
}

// ---------- admin: automation hooks ----------
export function HooksCard() {
  const hooks = useLoad(() => api("/api/flow-hooks"));
  const [rows, setRows] = useState(null);
  const [msg, setMsg] = useState(null);
  const cur = rows ?? (hooks.data || []).map((h) => ({ ...h, secret: "" }));
  const set = (i, patch) => setRows(cur.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  async function save() {
    setMsg(null);
    try { await api("/api/flow-hooks", { method: "PUT", body: { hooks: cur.map(({ name, url, secret }) => ({ name, url, secret: secret || null })) } }); setRows(null); hooks.reload(true); setMsg({ ok: "Saved." }); }
    catch (e) { setMsg({ error: e.message }); }
  }
  return (
    <Card title="Automation hooks (admins)" actions={<><button className="btn sm" onClick={() => setRows([...cur, { name: "", url: "", secret: "" }])} disabled={cur.length >= 20}>+ Add hook</button><button className="btn sm primary" onClick={save} disabled={!rows}>Save</button></>}>
      <p className="muted" style={{ marginTop: 0 }}>Flows can send an event to these https addresses (for example an n8n, Logic Apps or Power Automate webhook) after a person approves. Each event is signed with the secret: <code>X-LogFix-Signature: sha256=…</code>. Private and internal addresses are refused. Secrets can't be read back.</p>
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`}>{msg.error || msg.ok}</div>}
      <ErrorBox error={hooks.error} onRetry={hooks.reload} />
      {cur.length === 0 ? <Empty>No hooks.</Empty> : cur.map((h, i) => (
        <div key={i} className="fl-hook">
          <Field label="Name"><input value={h.name} maxLength={40} onChange={(e) => set(i, { name: e.target.value })} /></Field>
          <Field label="https address"><input value={h.url} maxLength={500} onChange={(e) => set(i, { url: e.target.value })} placeholder="https://…" /></Field>
          <Field label="Signing secret"><input type="password" autoComplete="new-password" value={h.secret} onChange={(e) => set(i, { secret: e.target.value })} placeholder={h.has_secret ? "saved: leave empty to keep" : "optional"} /></Field>
          <button type="button" className="btn sm danger" aria-label={`Remove ${h.name || "hook"}`} onClick={() => setRows(cur.filter((_, j) => j !== i))}>&times;</button>
        </div>
      ))}
    </Card>
  );
}
