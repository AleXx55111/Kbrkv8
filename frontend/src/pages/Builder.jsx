import { useEffect, useRef, useState } from "react";
import { api } from "../api.js";
import { Markdown } from "../md.jsx";
import { can, Card, CloudBadge, Empty, ErrorBox, Field, fmtTime, handoff, nav, Spinner, Trace, useInterval, useLoad } from "../ui.jsx";
import FlowsPanel, { FlowApprovals } from "./FlowsPanel.jsx";
import { Icon } from "../shell.jsx";

const STATUS = {
  active: ["ok", "Personal, ready"], draft: ["", "Draft (not submitted)"], pending: ["warn", "Waiting for approval"],
  approved: ["ok", "Approved"], rejected: ["bad", "Rejected"],
};
const EFFORT_HINT = {
  minimal: "Up to 2 tool calls. Fastest and cheapest; fine for simple look-ups.",
  low: "Up to 4 tool calls. Good default for most agents.",
  medium: "Up to 6 tool calls. For questions that need a few checks.",
  high: "Up to 8 tool calls. Slowest and most expensive; for real investigations.",
};
const blank = (scope) => ({
  id: null, scope, name: "", description: "", instructions: "", conversation_starter: "", starter_prompts: [],
  model: "", effort: "low", tools: null, sources: [], access_role: "viewer", daily_token_cap: 200000,
  category: "", answer_fields: [], tests: [],
});
const KIND_LABEL = { choice: "Choice from a list", confidence: "Confidence (low / medium / high)", text: "Short text", number: "Number" };
const csv = (s) => String(s || "").split(",").map((x) => x.trim()).filter(Boolean);

export function chatWith(agent) {
  handoff.chatAgent = agent;
  nav("chat");
}

export default function Builder({ user }) {
  const admin = can(user, "admin");
  const analyst = can(user, "analyst");
  const [section, setSection] = useState("agents");
  const [view, setView] = useState("available");
  const [cat, setCat] = useState("");
  const [edit, setEdit] = useState(null);          // agent being created / edited
  const [creating, setCreating] = useState(false);
  const [cats, setCats] = useState(false);
  const [msg, setMsg] = useState(null);
  const list = useLoad(() => api(`/api/builder/agents?view=${view}${cat ? `&category=${encodeURIComponent(cat)}` : ""}`), [view, cat]);
  const review = useLoad(() => (admin ? api("/api/builder/agents?view=review") : Promise.resolve([])));
  const opts = useLoad(() => api("/api/builder/options"));
  const waiting = useLoad(() => (analyst ? api("/api/flow-approvals") : Promise.resolve([])));
  useInterval(() => waiting.reload(true), 15000, analyst);

  const refresh = () => { list.reload(true); review.reload(true); };
  async function act(fn, ok) {
    setMsg(null);
    try { await fn(); setMsg({ ok }); refresh(); } catch (e) { setMsg({ error: e.message }); }
  }
  const approve = (a) => act(() => api(`/api/builder/agents/${a.id}/approve`, { method: "POST", body: {} }), `Approved "${a.name}". Everyone with access can use it now.`);
  const reject = (a) => { const note = window.prompt(`Why is "${a.name}" rejected? The owner sees this.`); if (note && note.trim()) act(() => api(`/api/builder/agents/${a.id}/reject`, { method: "POST", body: { note } }), `Rejected "${a.name}".`); };
  const submit = (a) => act(() => api(`/api/builder/agents/${a.id}/submit`, { method: "POST" }), `Sent "${a.name}" for approval.`);
  const del = (a) => { if (window.confirm(`Delete the agent "${a.name}"? Chats that use it stop working.`)) act(() => api(`/api/builder/agents/${a.id}`, { method: "DELETE" }), `Deleted "${a.name}".`); };

  if (edit) return <Editor init={edit} user={user} opts={opts.data} onClose={(m) => { setEdit(null); if (m) setMsg({ ok: m }); refresh(); }} />;

  const tabs = [["available", "Available to me"], ["mine", "Built by me"], ...(admin ? [["review", `Waiting for approval${review.data?.length ? ` (${review.data.length})` : ""}`], ["all", "All agents"]] : [])];
  const catList = opts.data?.categories || [];
  const nWait = waiting.data?.length || 0;
  const header = (
    <>
      <div className="page-h">
        <h1>Agent builder</h1><span className="sub">{section === "agents" ? "build assistants for your own work or for the whole team" : section === "flows" ? "connect agents into steps, with approvals before anything leaves LogFix" : "flow steps paused until a person says yes"}</span>
        {section === "agents" && <button className="btn primary right" onClick={() => setCreating(true)}>+ Create agent</button>}
      </div>
      {analyst && (
        <div className="fl-sections" role="tablist" aria-label="Agent builder sections">
          {[["agents", "Agents"], ["flows", "Flows"], ["approvals", `Waiting for approval${nWait ? ` (${nWait})` : ""}`]].map(([k, l]) => (
            <button key={k} role="tab" aria-selected={section === k} className={`fl-sec ${k === "approvals" && nWait ? "has" : ""}`} onClick={() => { setSection(k); setMsg(null); }}>{l}</button>
          ))}
        </div>
      )}
      {msg && <div className={`alert ${msg.error ? "alert-err" : "alert-ok"}`} role="status">{msg.error || msg.ok}</div>}
    </>
  );
  if (section === "flows") return <FlowsPanel user={user} header={header} setMsg={setMsg} />;
  if (section === "approvals") return <>{header}<FlowApprovals user={user} list={{ ...waiting, reload: (q) => waiting.reload(q) }} /></>;
  return (
    <>
      {header}
      <div className="tabs" role="tablist">{tabs.map(([k, l]) => <button key={k} role="tab" className="tab" aria-selected={view === k} onClick={() => setView(k)}>{l}</button>)}</div>
      <div className="ab-cats" role="group" aria-label="Filter by category">
        {[["", "All categories"], ...catList.map((c) => [c, c]), ["none", "No category"]].map(([v, l]) => (
          <button key={v || "all"} className={`ab-cat ${cat === v ? "on" : ""}`} aria-pressed={cat === v} onClick={() => setCat(v)}>{l}</button>
        ))}
        {admin && <button className="btn sm right" onClick={() => setCats(true)}>Manage categories</button>}
      </div>
      <ErrorBox error={list.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : (list.data || []).length === 0 ? (
        <Empty>{view === "review" ? "Nothing is waiting for approval." : view === "mine" ? "You have not built an agent yet. Click “Create agent”." : "No agents yet. Build one with “Create agent”, or ask an analyst to share a team agent."}</Empty>
      ) : (
        <div className="stack">{list.data.map((a) => {
          const [cls, label] = STATUS[a.status] || ["", a.status];
          return (
            <Card key={a.id} className="ab-card">
              <div className="ab-row">
                <div className="ab-main">
                  <div className="row">
                    {a.status === "pending" && <span className="ab-dot" aria-hidden="true" />}
                    <h3 style={{ margin: 0 }}>{a.name}</h3>
                    <span className="badge">{a.scope === "team" ? "Team" : "Personal"}</span>
                    {a.category && <span className="badge ab-catb">{a.category}</span>}
                  </div>
                  <div className="ab-desc">{a.description || <span className="muted">No description</span>}</div>
                  <div className="ab-meta">
                    <span className={`badge ${cls}`}>{label}</span>
                    <span>{fmtTime(a.updated_at)}</span>
                    <span>{a.owner_name}</span>
                    <span>{a.tools.length} skill{a.tools.length === 1 ? "" : "s"}{a.sources.length ? `, ${a.sources.length} source(s)` : ", all sources"}</span>
                    <span>{a.chats} chat{a.chats === 1 ? "" : "s"}</span>
                    {!!a.in_use_version && <span>version {a.in_use_version} in use</span>}
                    {a.can_edit && a.waiting_change && <span className="warn-t">a change is waiting for approval</span>}
                    {a.can_edit && (a.tests || []).length > 0 && <span className={a.tests_stale ? "warn-t" : ""}>{a.tests_stale ? "tests not run since the last change" : `tests ${a.test_result?.passed}/${a.test_result?.total} passed`}</span>}
                    {a.reviewed_by && <span>reviewed by {a.reviewed_by}</span>}
                  </div>
                  {a.status === "rejected" && a.review_note && <div className="alert alert-err ab-note">Reviewer: {a.review_note}</div>}
                </div>
                <div className="ab-acts">
                  {a.can_use && <button className="btn sm primary" onClick={() => chatWith(a)}>Chat</button>}
                  <button className="btn sm" onClick={() => setEdit(a)}>{a.can_edit ? "Edit" : "View"}</button>
                  {a.can_edit && a.scope === "team" && ["draft", "rejected"].includes(a.status) && <button className="btn sm" onClick={() => submit(a)}>Submit</button>}
                  {a.can_review && <><button className="btn sm ok" onClick={() => approve(a)}>&#10003; Approve</button><button className="btn sm danger" onClick={() => reject(a)}>Reject</button></>}
                  {a.can_edit && <button className="btn sm danger" onClick={() => del(a)}>Delete</button>}
                </div>
              </div>
            </Card>
          );
        })}</div>
      )}
      {creating && <CreateDialog canTeam={opts.data?.can_team} onCancel={() => setCreating(false)} onNext={(scope) => { setCreating(false); setEdit(blank(scope)); }} />}
      {cats && <CategoriesDialog current={catList} onClose={(m) => { setCats(false); if (m) { setMsg({ ok: m }); opts.reload(true); } }} />}
    </>
  );
}

function CategoriesDialog({ current, onClose }) {
  const [text, setText] = useState(current.join("\n"));
  const [err, setErr] = useState("");
  async function save(e) {
    e.preventDefault(); setErr("");
    try { const r = await api("/api/builder/categories", { method: "PUT", body: { categories: text.split("\n") } }); onClose(`Saved ${r.categories.length} categories.`); }
    catch (e2) { setErr(e2.message); }
  }
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" role="dialog" aria-modal="true" aria-labelledby="cat-t" onSubmit={save} onKeyDown={(e) => e.key === "Escape" && onClose()}>
        <h2 id="cat-t">Agent and flow categories</h2>
        <p className="sub">One per line. People pick from this list, so names stay consistent. A category still in use can't be removed.</p>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        <textarea rows={8} value={text} onChange={(e) => setText(e.target.value)} aria-label="Categories, one per line" />
        <div className="modal-foot"><button type="button" className="btn" onClick={() => onClose()}>Cancel</button><button className="btn primary">Save</button></div>
      </form>
    </div>
  );
}

function CreateDialog({ canTeam, onCancel, onNext }) {
  const [scope, setScope] = useState("personal");
  const first = useRef(null);
  useEffect(() => { first.current?.focus(); }, []);
  // a plain function, not a component, so React keeps the same inputs (and focus) between renders
  const choice = ({ value, icon, title, text, tag, tone, disabled, inputRef }) => (
    <label className={`ab-choice ${scope === value ? "on" : ""} ${disabled ? "disabled" : ""}`}>
      <input ref={inputRef} type="radio" name="scope" value={value} checked={scope === value} disabled={disabled} onChange={() => setScope(value)} />
      <span className="ico" aria-hidden="true"><Icon name={icon} /></span>
      <span className="txt"><b>{title}</b><span>{text}</span></span>
      <span className={`tag ${tone}`}>{tag}</span>
    </label>
  );
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <form className="modal ab-create" role="dialog" aria-modal="true" aria-labelledby="ab-create-t" onKeyDown={(e) => e.key === "Escape" && onCancel()}
        onSubmit={(e) => { e.preventDefault(); onNext(scope); }}>
        <h2 id="ab-create-t">Create an agent</h2>
        <p className="sub">Who should be able to use it? You add the name, instructions and skills on the next screen.</p>
        <fieldset className="ab-choices">
          <legend className="sr-only">Who can use the agent</legend>
          {choice({ value: "personal", icon: "user", title: "Just me", inputRef: first, tone: "ok", tag: "Ready when saved",
            text: "A private agent for your own work. Nobody else sees it." })}
          {choice({ value: "team", icon: "team", title: "My team", tone: "wait", disabled: !canTeam,
            tag: canTeam ? "Needs approval" : "Analysts only",
            text: canTeam ? "Shared with everyone who has access. An admin reviews it before anyone can use it." : "You need the analyst role to share an agent with the team." })}
        </fieldset>
        <div className="modal-foot">
          <button type="button" className="btn" onClick={onCancel}>Cancel</button>
          <button className="btn primary">Continue</button>
        </div>
      </form>
    </div>
  );
}

function Editor({ init, user, opts, onClose }) {
  const editing = !!init.id;
  const readOnly = editing && !init.can_edit;
  const [f, setF] = useState(() => ({ ...init, tools: init.tools || (opts?.tools || []).map((t) => t.name), starter_prompts: [...(init.starter_prompts || [])],
    category: init.category || "", answer_fields: init.answer_fields || [], tests: init.tests || [] }));
  const [saved, setSaved] = useState(init);
  const [tab, setTab] = useState("details");
  const [skills, setSkills] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [helping, setHelping] = useState(false);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));
  useEffect(() => { if (!f.tools.length && opts?.tools && !editing) set("tools", opts.tools.map((t) => t.name)); }, [opts]); // eslint-disable-line react-hooks/exhaustive-deps

  const body = () => ({
    name: f.name, description: f.description, instructions: f.instructions, conversation_starter: f.conversation_starter,
    starter_prompts: f.starter_prompts.filter((p) => p.trim()), model: f.model, effort: f.effort, tools: f.tools, sources: f.sources,
    scope: f.scope, access_role: f.access_role, daily_token_cap: Number(f.daily_token_cap) || 200000,
    category: f.category, answer_fields: f.answer_fields, tests: f.tests.filter((t) => t.question.trim()),
  });
  async function save(andSubmit) {
    setErr("");
    if (!f.name.trim()) { setErr("Give the agent a name."); setTab("details"); return; }
    if (!f.tools.length) { setErr("Choose at least one skill."); setSkills(true); return; }
    setBusy(true);
    try {
      const a = editing ? await api(`/api/builder/agents/${f.id}`, { method: "PUT", body: body() }) : await api("/api/builder/agents", { method: "POST", body: body() });
      if (andSubmit && a.status !== "pending") await api(`/api/builder/agents/${a.id}/submit`, { method: "POST" });
      onClose(f.scope === "personal" ? `Saved "${a.name}". You can chat with it now.`
        : andSubmit || a.status === "pending" ? `Saved "${a.name}" and sent it for approval. An admin will review it.` : `Saved "${a.name}" as a draft. Submit it when it is ready.`);
    } catch (e) { setErr(e.message); } finally { setBusy(false); }
  }
  async function helpWrite() {
    if (f.instructions.trim() && !window.confirm("Replace the current instructions with a new draft?")) return;
    setHelping(true); setErr("");
    try { const r = await api("/api/builder/help-write", { method: "POST", body: { name: f.name, description: f.description, goal: f.description, tools: f.tools } }); set("instructions", r.instructions); }
    catch (e) { setErr(e.message); } finally { setHelping(false); }
  }

  const toolLabel = Object.fromEntries((opts?.tools || []).map((t) => [t.name, t.label]));
  const srcName = Object.fromEntries((opts?.sources || []).map((s) => [s.id, s.name]));
  const team = f.scope === "team";
  const approvedTeam = editing && team && init.in_use_version;

  return (
    <>
      <div className="page-h">
        <a href="#/builder" onClick={(e) => { e.preventDefault(); onClose(); }}>Agent builder</a><span className="muted">/</span>
        <h1 style={{ margin: 0 }}>{readOnly ? f.name : editing ? `Edit ${init.name}` : team ? "Create team agent" : "Create agent"}</h1>
        <span className="right row">
          <button className="btn" onClick={() => onClose()}>{readOnly ? "Back" : "Cancel"}</button>
          {!readOnly && <button className="btn" disabled={busy} onClick={() => save(false)}>{busy ? "Saving..." : "Save"}</button>}
          {!readOnly && team && <button className="btn primary" disabled={busy} onClick={() => save(true)}>Submit for approval</button>}
          {!readOnly && !team && <button className="btn primary" disabled={busy} onClick={() => save(false)}>Save and use</button>}
        </span>
      </div>
      {approvedTeam && !readOnly && <div className="alert alert-warn">Saving sends your change for approval. Until an admin approves it, people keep using version {init.in_use_version}.</div>}
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      <div className="tabs" role="tablist">
        <button role="tab" className="tab" aria-selected={tab === "details"} onClick={() => setTab("details")}>Agent details</button>
        <button role="tab" className="tab" aria-selected={tab === "answers"} onClick={() => setTab("answers")}>Answers and tests</button>
        <button role="tab" className="tab" aria-selected={tab === "access"} onClick={() => setTab("access")}>Agent access</button>
        {editing && <button role="tab" className="tab" aria-selected={tab === "versions"} onClick={() => setTab("versions")}>Versions</button>}
      </div>
      <div className="ab-edit">
        <fieldset className="ab-form" disabled={readOnly}>
          {tab === "details" ? (
            <>
              <Card title="Agent information">
                <div className="stack">
                  <Field label="Name *"><input value={f.name} maxLength={80} onChange={(e) => set("name", e.target.value)} placeholder="Payments on-call helper" /></Field>
                  <Field label="Description" hint="Shown to people choosing an agent."><input value={f.description} maxLength={300} onChange={(e) => set("description", e.target.value)} placeholder="Explains payment incidents and what to check first" /></Field>
                  <Field label="Category" hint="Helps people find agents. An admin manages the list.">
                    <select value={f.category} onChange={(e) => set("category", e.target.value)}><option value="">No category</option>{(opts?.categories || []).map((c) => <option key={c} value={c}>{c}</option>)}</select>
                  </Field>
                  <div className="field">
                    <span className="field-l row">Instructions * <button type="button" className="btn sm ab-help" disabled={helping} onClick={helpWrite}>{helping ? "Writing..." : "✨ Help me write"}</button></span>
                    <textarea rows={9} maxLength={8000} value={f.instructions} onChange={(e) => set("instructions", e.target.value)} aria-label="Instructions"
                      placeholder="What does this agent do? Who is it for? How should it work and answer? What should it avoid?" />
                    <span className="hint">LogFix's safety rules always come first: the agent stays read-only and treats logs as data, whatever these instructions say.</span>
                  </div>
                  <Field label="Conversation starter" hint="The first message people see when they open a chat with this agent."><textarea rows={2} maxLength={500} value={f.conversation_starter} onChange={(e) => set("conversation_starter", e.target.value)} placeholder="Hi! Tell me the service or incident and I will look at the logs." /></Field>
                  <div className="field">
                    <span className="field-l">Starter prompts <span className="muted small">(up to 4, shown as buttons)</span></span>
                    {f.starter_prompts.map((p, i) => (
                      <div className="row" key={i}>
                        <input style={{ flex: 1 }} value={p} maxLength={200} aria-label={`Starter prompt ${i + 1}`} onChange={(e) => set("starter_prompts", f.starter_prompts.map((x, j) => (j === i ? e.target.value : x)))} />
                        <button type="button" className="btn sm" aria-label="Remove starter prompt" onClick={() => set("starter_prompts", f.starter_prompts.filter((_, j) => j !== i))}>&times;</button>
                      </div>
                    ))}
                    {f.starter_prompts.length < 4 && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("starter_prompts", [...f.starter_prompts, ""])}>+ Add prompt</button>}
                  </div>
                </div>
              </Card>
              <Card title="Model" className="mt">
                <div className="stack">
                  <Field label="Model" hint={opts?.provider === "mock" ? "No AI model is set up yet (heuristic mode). An admin can set one in Administration." : "Models from the provider your admin set up. Bigger models cost more."}>
                    <select value={f.model} onChange={(e) => set("model", e.target.value)}>{(opts?.models || [{ value: "", label: "Default" }]).map((m) => <option key={m.value} value={m.value}>{m.label}</option>)}</select>
                  </Field>
                  <div className="field" role="radiogroup" aria-label="Reasoning effort">
                    <span className="field-l">Reasoning effort *</span>
                    <div className="row">{(opts?.efforts || []).map((e) => (
                      <label key={e.value} className="check"><input type="radio" name="effort" checked={f.effort === e.value} onChange={() => set("effort", e.value)} /> {e.label}</label>
                    ))}</div>
                    <span className="hint">{EFFORT_HINT[f.effort]}</span>
                  </div>
                  <Field label="Daily token limit" hint="The agent stops for the day when it reaches this. Protects against surprise costs.">
                    <select value={f.daily_token_cap} onChange={(e) => set("daily_token_cap", Number(e.target.value))}>
                      {[50000, 100000, 200000, 500000, 1000000, 2000000].map((n) => <option key={n} value={n}>{n.toLocaleString()} tokens</option>)}
                    </select>
                  </Field>
                </div>
              </Card>
              <Card title="Skills" className="mt" actions={<button type="button" className="btn sm" onClick={() => setSkills(true)}>+ Add skills</button>}>
                <div className="muted small" style={{ marginBottom: 8 }}>The tools and data sources this agent may use. All of them only read.</div>
                <div className="ab-chips">
                  {f.tools.map((t) => <span key={t} className="chip">{toolLabel[t] || t}</span>)}
                  <span className="chip">{f.sources.length ? `Sources: ${f.sources.map((s) => srcName[s] || `#${s}`).join(", ")}` : "Sources: all"}</span>
                </div>
              </Card>
            </>
          ) : tab === "answers" ? (
            <AnswersAndTests f={f} set={set} saved={saved} editing={editing} readOnly={readOnly} onTested={(r) => setSaved({ ...saved, test_result: r, tests_stale: false, tested_at: new Date().toISOString() })} />
          ) : tab === "versions" ? (
            <Versions agent={init} user={user} onRestored={(m) => onClose(m)} />
          ) : (
            <Card title="Who can use this agent">
              {team ? (
                <div className="stack">
                  <label className="check"><input type="radio" name="access" checked={f.access_role === "viewer"} onChange={() => set("access_role", "viewer")} /> Everyone signed in to LogFix (viewers, analysts and admins)</label>
                  <label className="check"><input type="radio" name="access" checked={f.access_role === "analyst"} onChange={() => set("access_role", "analyst")} /> Analysts and admins only</label>
                  <div className="hint">An admin must approve a team agent before anyone else can use it. Any later change needs approval again.</div>
                </div>
              ) : (
                <div className="stack">
                  <div>Only you ({init.owner_name || user.username}) can use this agent.</div>
                  {can(user, "analyst") && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("scope", "team")}>Make it a team agent</button>}
                </div>
              )}
              {editing && <dl className="kv" style={{ marginTop: 14 }}>
                <dt>Owner</dt><dd>{init.owner_name}</dd><dt>Status</dt><dd>{(STATUS[init.status] || [])[1]}</dd>
                {init.reviewed_by && <><dt>Reviewed</dt><dd>{init.reviewed_by}, {fmtTime(init.reviewed_at)}</dd></>}
                <dt>Used today</dt><dd>{(init.tokens_today || 0).toLocaleString()} of {Number(init.daily_token_cap).toLocaleString()} tokens</dd>
              </dl>}
            </Card>
          )}
        </fieldset>
        <Preview agent={body()} conversationStarter={f.conversation_starter} starters={f.starter_prompts.filter((p) => p.trim())} />
      </div>
      {skills && <SkillsDialog opts={opts} tools={f.tools} sources={f.sources} readOnly={readOnly}
        onCancel={() => setSkills(false)} onApply={(t, s) => { set("tools", t); set("sources", s); setSkills(false); }} />}
    </>
  );
}

function AnswersAndTests({ f, set, saved, editing, readOnly, onTested }) {
  const [running, setRunning] = useState(false);
  const [err, setErr] = useState("");
  const result = saved?.test_result;
  const choices = (f.answer_fields.find((x) => x.kind === "choice") || {}).choices || [];
  const setField = (i, patch) => set("answer_fields", f.answer_fields.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const setTest = (i, patch) => set("tests", f.tests.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  async function run() {
    setRunning(true); setErr("");
    try { onTested(await api(`/api/builder/agents/${f.id}/run-tests`, { method: "POST" })); } catch (e) { setErr(e.message); } finally { setRunning(false); }
  }
  return (
    <>
      <Card title="Answer fields">
        <div className="muted small" style={{ marginBottom: 8 }}>Set values the agent returns with every answer, besides its text. Flows use them to choose a branch (for example a label: database, deploy, network or other). LogFix checks every value.</div>
        <div className="stack">
          {f.answer_fields.map((x, i) => (
            <div key={i} className="ab-frow">
              <input aria-label={`Field ${i + 1} name`} value={x.name} maxLength={30} placeholder="label" onChange={(e) => setField(i, { name: e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_") })} />
              <select aria-label={`Field ${i + 1} kind`} value={x.kind} onChange={(e) => setField(i, { kind: e.target.value, choices: e.target.value === "choice" ? (x.choices || []) : undefined })}>
                {Object.entries(KIND_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
              </select>
              {x.kind === "choice" ? <input aria-label={`Field ${i + 1} choices`} defaultValue={(x.choices || []).join(", ")} placeholder="database, deploy, network, other" onBlur={(e) => setField(i, { choices: csv(e.target.value) })} />
                : <input aria-label={`Field ${i + 1} description`} value={x.description || ""} maxLength={150} placeholder="What it means (optional)" onChange={(e) => setField(i, { description: e.target.value })} />}
              <button type="button" className="btn sm" aria-label={`Remove field ${i + 1}`} onClick={() => set("answer_fields", f.answer_fields.filter((_, j) => j !== i))}>&times;</button>
            </div>
          ))}
          {f.answer_fields.length < 5 && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("answer_fields", [...f.answer_fields, f.answer_fields.length ? { name: "", kind: "text" } : { name: "label", kind: "choice", choices: [] }])}>+ Add field</button>}
        </div>
      </Card>
      <Card title="Test questions" className="mt" actions={editing && !readOnly && f.tests.length > 0 && <button type="button" className="btn sm primary" disabled={running} onClick={run}>{running ? "Running..." : "Run tests"}</button>}>
        <div className="muted small" style={{ marginBottom: 8 }}>Questions with what a good answer must (and must not) say. Team agents with tests are approved only after the tests run on their latest version. Save before running; each run uses tokens.</div>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        <div className="stack">
          {f.tests.map((t, i) => (
            <div key={i} className="ab-test">
              <div className="row"><input style={{ flex: 1 }} aria-label={`Test ${i + 1} question`} value={t.question} maxLength={500} placeholder="Why are payments failing?" onChange={(e) => setTest(i, { question: e.target.value })} />
                <button type="button" className="btn sm" aria-label={`Remove test ${i + 1}`} onClick={() => set("tests", f.tests.filter((_, j) => j !== i))}>&times;</button></div>
              <div className="ab-trow">
                <input aria-label="Must mention" defaultValue={(t.must_mention || []).join(", ")} placeholder="Must mention (comma separated)" onBlur={(e) => setTest(i, { must_mention: csv(e.target.value) })} />
                <input aria-label="Must not mention" defaultValue={(t.must_not_mention || []).join(", ")} placeholder="Must not mention" onBlur={(e) => setTest(i, { must_not_mention: csv(e.target.value) })} />
                {choices.length > 0 && <select aria-label="Expected label" value={t.expect_label || ""} onChange={(e) => setTest(i, { expect_label: e.target.value })}><option value="">Any label</option>{choices.map((c) => <option key={c} value={c}>Label: {c}</option>)}</select>}
              </div>
            </div>
          ))}
          {f.tests.length < 10 && <button type="button" className="btn sm" style={{ alignSelf: "flex-start" }} onClick={() => set("tests", [...f.tests, { question: "", must_mention: [], must_not_mention: [], expect_label: "" }])}>+ Add test question</button>}
        </div>
        {result && (
          <div className="ab-results">
            <div className={`alert ${result.passed === result.total ? "alert-ok" : "alert-warn"}`} role="status">
              {result.passed} of {result.total} passed{saved.tested_at ? `, ${fmtTime(saved.tested_at)}` : ""}{saved.tests_stale ? ". The agent changed since: run again." : "."}
            </div>
            {result.results.map((r, i) => (
              <details key={i} className="ab-res">
                <summary><span className={`badge ${r.ok ? "ok" : "bad"}`}>{r.ok ? "Pass" : "Fail"}</span> {r.question}</summary>
                {!r.ok && <div className="small">{r.missing?.length > 0 && <>Missing: {r.missing.join(", ")}. </>}{r.forbidden?.length > 0 && <>Should not say: {r.forbidden.join(", ")}. </>}{!r.label_ok && <>Label was {String(Object.values(r.fields || {}).find((v) => typeof v === "string") || "none")}. </>}{r.error}</div>}
                <div className="ab-ans small"><Markdown text={r.answer} /></div>
              </details>
            ))}
          </div>
        )}
      </Card>
    </>
  );
}

function Versions({ agent, user, onRestored }) {
  const { data, error, loading, reload } = useLoad(() => api(`/api/builder/agents/${agent.id}/versions`));
  const [err, setErr] = useState("");
  const mayRestore = agent.scope === "team" ? can(user, "admin") : agent.can_edit;
  async function restore(v) {
    if (!window.confirm(`Put version ${v} back in use? It becomes a new version; nothing is deleted.`)) return;
    try { await api(`/api/builder/agents/${agent.id}/versions/${v}/restore`, { method: "POST" }); onRestored(`Version ${v} of "${agent.name}" is in use again.`); }
    catch (e) { setErr(e.message); }
  }
  return (
    <Card title="Versions">
      <div className="muted small" style={{ marginBottom: 8 }}>{agent.scope === "team" ? "A new version is made each time an admin approves a change. Flows and chats use the version in use." : "A new version is made each time you save."}</div>
      {err && <div className="alert alert-err" role="alert">{err}</div>}
      <ErrorBox error={error} onRetry={reload} />
      {loading && !data ? <Spinner /> : (data || []).length === 0 ? <Empty>No version yet. {agent.scope === "team" ? "The first one is made when an admin approves the agent." : ""}</Empty> : (
        <table className="tbl"><thead><tr><th>Version</th><th>When</th><th>By</th><th>Note</th><th /></tr></thead>
          <tbody>{data.map((v) => (
            <tr key={v.version}><td><b>{v.version}</b>{v.in_use && <span className="badge ok" style={{ marginLeft: 6 }}>In use</span>}</td>
              <td>{fmtTime(v.created_at)}</td><td>{v.created_by}{v.approved_by ? `, approved by ${v.approved_by}` : ""}</td><td>{v.note}</td>
              <td>{!v.in_use && mayRestore && <button className="btn sm" onClick={() => restore(v.version)}>Restore</button>}</td></tr>
          ))}</tbody></table>
      )}
    </Card>
  );
}

function FieldsLine({ fields }) {
  const entries = Object.entries(fields || {});
  if (!entries.length) return null;
  return <div className="ab-fields" aria-label="Answer fields">{entries.map(([k, v]) => <span key={k} className={`chip ${v === null ? "bad" : ""}`}>{k}: <b>{v === null ? "invalid" : String(v)}</b></span>)}</div>;
}

function SkillsDialog({ opts, tools, sources, readOnly, onCancel, onApply }) {
  const [tab, setTab] = useState("tools");
  const [t, setT] = useState(tools);
  const [s, setS] = useState(sources);
  const [q, setQ] = useState("");
  const match = (x) => !q || x.toLowerCase().includes(q.toLowerCase());
  const toggle = (list, setList, v) => setList(list.includes(v) ? list.filter((x) => x !== v) : [...list, v]);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label="Skills" onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      <div className="modal ab-skills">
        <div className="row"><h2>Skills</h2><button className="btn sm right" aria-label="Close" onClick={onCancel}>&times;</button></div>
        <div className="muted small">Add tools and data sources to this agent. Every tool only reads.</div>
        <div className="tabs" role="tablist">
          <button role="tab" className="tab" aria-selected={tab === "tools"} onClick={() => setTab("tools")}>Tools</button>
          <button role="tab" className="tab" aria-selected={tab === "data"} onClick={() => setTab("data")}>Data sources</button>
        </div>
        <input type="search" placeholder="Search" aria-label="Search skills" value={q} onChange={(e) => setQ(e.target.value)} />
        <div className="ab-skill-list">
          {tab === "tools" ? (opts?.tools || []).filter((x) => match(x.label + x.desc)).map((x) => (
            <label key={x.name} className="ab-skill">
              <span><b>{x.label}</b> <span className="badge">{x.group}</span><span className="muted small">{x.desc}</span></span>
              <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={t.includes(x.name)} onChange={() => toggle(t, setT, x.name)} />
            </label>
          )) : (
            <>
              <label className="ab-skill">
                <span><b>All sources</b><span className="muted small">The agent can read every connected source, including ones added later.</span></span>
                <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={s.length === 0} onChange={() => setS([])} />
              </label>
              {(opts?.sources || []).filter((x) => x.cloud !== "grafana" && match(x.name)).map((x) => (
                <label key={x.id} className="ab-skill">
                  <span><b>{x.name}</b> <CloudBadge cloud={x.cloud} />{!x.enabled && <span className="badge warn">disabled</span>}<span className="muted small">Only this source's logs, incidents and CI failures.</span></span>
                  <input type="checkbox" role="switch" className="switch" disabled={readOnly} checked={s.includes(x.id)} onChange={() => toggle(s, setS, x.id)} />
                </label>
              ))}
              <div className="hint">The knowledge base (runbooks) is a tool: switch on “Knowledge base” under Tools.</div>
            </>
          )}
        </div>
        <div className="row">
          <span className="muted small">{t.length} tool{t.length === 1 ? "" : "s"}, {s.length ? `${s.length} source(s)` : "all sources"}</span>
          <span className="right row"><button className="btn" onClick={onCancel}>Cancel</button>
            {!readOnly && <button className="btn primary" disabled={!t.length} onClick={() => onApply(t, s)}>Apply selection</button>}</span>
        </div>
      </div>
    </div>
  );
}

function Preview({ agent, conversationStarter, starters }) {
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  async function send(q) {
    const t = (q ?? text).trim();
    if (!t || busy) return;
    const next = [...msgs, { role: "user", content: t }];
    setMsgs(next); setText(""); setBusy(true); setErr("");
    try {
      const r = await api("/api/builder/preview", { method: "POST", body: { agent: { ...agent, name: agent.name || "Preview" }, messages: next.slice(-12).map(({ role, content }) => ({ role, content })) } });
      setMsgs([...next, { role: "assistant", content: r.answer, trace: r.trace, fields: r.fields }]);
    } catch (e) { setErr(e.message); setMsgs(msgs); setText(t); } finally { setBusy(false); }
  }
  return (
    <aside className="ab-preview card" aria-label="Preview agent">
      <div className="row"><h2 style={{ margin: 0 }}>Preview agent</h2>{msgs.length > 0 && <button className="btn sm right" onClick={() => setMsgs([])}>Reset</button>}</div>
      <div className="muted small">Try it before saving. It runs with the same rules, skills and limits as the saved agent (and uses tokens).</div>
      <div className="ab-pv-scroll">
        {conversationStarter && <div className="ab-bubble ai">{conversationStarter}</div>}
        {msgs.length === 0 && starters.length > 0 && <div className="kc-chips" style={{ justifyContent: "flex-start" }}>{starters.map((p) => <button key={p} className="kc-chip" onClick={() => send(p)}>{p}</button>)}</div>}
        {msgs.length === 0 && !conversationStarter && starters.length === 0 && <div className="muted small" style={{ padding: 12 }}>Ask something your users would ask.</div>}
        {msgs.map((m, i) => (
          <div key={i} className={`ab-bubble ${m.role === "user" ? "me" : "ai"}`}>
            {m.role === "user" ? m.content : <><Markdown text={m.content} /><FieldsLine fields={m.fields} /><Trace trace={m.trace} label="How it got this" /></>}
          </div>
        ))}
        {busy && <div className="ab-bubble ai muted">Thinking...</div>}
      </div>
      {err && <div className="alert alert-err">{err}</div>}
      <form className="row" onSubmit={(e) => { e.preventDefault(); send(); }}>
        <input style={{ flex: 1 }} value={text} onChange={(e) => setText(e.target.value)} placeholder="Message the agent" aria-label="Preview message" maxLength={4000} />
        <button className="btn primary" disabled={busy || !text.trim()}>Send</button>
      </form>
    </aside>
  );
}
