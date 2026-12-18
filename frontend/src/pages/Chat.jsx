import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, fileToB64, streamPost } from "../api.js";
import { Markdown } from "../md.jsx";
import { useClickAway } from "../shell.jsx";
import { can, CloudBadge, ErrorBox, fmtClock, LlmBadge, SevBadge, takeHandoff, Trace, useLoad } from "../ui.jsx";

const SUGGEST = [
  ["What is failing right now?", "Top error patterns in the last hour"],
  ["Why is payment-service failing?", "Root cause with log evidence"],
  ["Which CI jobs failed today?", "GitHub Actions failures and their cause"],
  ["Summarize open incidents", "What needs attention first"],
];
const TOOL_LABEL = { list_sources: "Checking log sources", search_logs: "Searching logs", get_log_context: "Reading surrounding logs", top_error_patterns: "Checking error patterns",
  error_timeline: "Building the timeline", get_incident: "Reading the incident", find_similar_incidents: "Finding similar incidents", search_runbooks: "Searching runbooks",
  get_ci_failure: "Reading the CI failure" };
const MODES = [["auto", "Auto"], ["quick", "Quick answer"], ["deep", "Deep investigation"]];
const MODE_HINT = { auto: "Uses the agent's own setting (or a normal amount of digging)", quick: "Fewer tool calls: faster and cheaper", deep: "More tool calls: slower, costs more, better for hard questions" };

// Date buckets for the history list, newest first.
function bucket(iso) {
  const d = new Date(iso), now = new Date();
  const day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const t = d.getTime();
  if (t >= day0) return "Today";
  if (t >= day0 - 864e5) return "Yesterday";
  if (t >= day0 - 6 * 864e5) return "This week";
  if (t >= day0 - 29 * 864e5) return "Past 30 days";
  if (t >= day0 - 59 * 864e5) return "Past 60 days";
  return "Older";
}
const BUCKETS = ["Today", "Yesterday", "This week", "Past 30 days", "Past 60 days", "Older"];
const shortDate = (iso) => { const d = new Date(iso); return bucket(iso) === "Today" ? fmtClock(iso) : d.toLocaleDateString(undefined, { day: "numeric", month: "short" }) + ", " + fmtClock(iso); };

export default function Chat({ user }) {
  const [q, setQ] = useState("");
  const [qDeb, setQDeb] = useState("");
  const [agentFilter, setAgentFilter] = useState("");
  const sessions = useLoad(() => api(`/api/chat/sessions?q=${encodeURIComponent(qDeb)}${agentFilter !== "" ? `&agent_id=${agentFilter}` : ""}`), [qDeb, agentFilter]);
  const agents = useLoad(() => api("/api/builder/agents"));
  const prompts = useLoad(() => api("/api/builder/prompts"));
  const sources = useLoad(() => api("/api/sources"));
  const [sid, setSid] = useState(null);
  const [agent, setAgent] = useState(() => takeHandoff("chatAgent"));   // agent of the open chat, or the one picked for the next new chat
  const [msgs, setMsgs] = useState([]);
  const [text, setText] = useState("");
  const [live, setLive] = useState(null);
  const [err, setErr] = useState("");
  const [provider, setProvider] = useState(null);
  const [editing, setEditing] = useState(null);
  const [atts, setAtts] = useState([]);
  const [incs, setIncs] = useState(() => { const i = takeHandoff("chatIncident"); return i ? [i] : []; });  // incidents attached to the next message [{id,title,severity}]
  const [srcPick, setSrcPick] = useState(null); // null = all sources
  const [mode, setMode] = useState("auto");
  const [dragging, setDragging] = useState(false);
  const [menu, setMenu] = useState(null);       // null | "root" | "prompts" | "agents" | "sources"
  const [panel, setPanel] = useState(null);     // null | "assets" | "agents" | "prompts"
  const endRef = useRef(null), taRef = useRef(null), abortRef = useRef(null), stickRef = useRef(true), scrollRef = useRef(null), fileRef = useRef(null), menuRef = useRef(null);
  const busy = !!live;
  useClickAway(menuRef, () => setMenu(null), !!menu);

  useEffect(() => { const t = setTimeout(() => setQDeb(q.trim()), 300); return () => clearTimeout(t); }, [q]);
  useEffect(() => { if (stickRef.current) endRef.current?.scrollIntoView({ block: "end" }); }, [msgs, live]);
  useEffect(() => { const t = taRef.current; if (t) { t.style.height = "auto"; t.style.height = Math.min(t.scrollHeight, 200) + "px"; } }, [text]);
  useEffect(() => () => abortRef.current?.abort(), []);

  const grouped = useMemo(() => {
    const g = {};
    for (const s of sessions.data || []) (g[bucket(s.updated_at || s.created_at)] ||= []).push(s);
    return BUCKETS.filter((b) => g[b]).map((b) => [b, g[b]]);
  }, [sessions.data]);
  const usedAgents = useMemo(() => {
    const m = new Map();
    for (const a of agents.data || []) m.set(a.id, a.name);
    for (const s of sessions.data || []) if (s.agent_id && s.agent_name) m.set(s.agent_id, s.agent_name);
    return [...m.entries()];
  }, [agents.data, sessions.data]);

  async function addFiles(list) {
    const files = Array.from(list || []);
    const room = 4 - atts.length;
    if (files.length > room) setErr("You can attach up to 4 files per message.");
    const next = [];
    for (const f of files.slice(0, Math.max(room, 0))) {
      const isImg = f.type.startsWith("image/");
      if (f.size > (isImg ? 5 : 10) * 1024 * 1024) { setErr(`${f.name} is larger than ${isImg ? 5 : 10} MB.`); continue; }
      try { next.push({ name: f.name || "pasted-image.png", size: f.size, kind: isImg ? "image" : "text", data: await fileToB64(f), preview: isImg ? URL.createObjectURL(f) : null }); }
      catch (e) { setErr(e.message); }
    }
    if (next.length) setAtts((a) => [...a, ...next]);
  }
  const dropAtt = (i) => setAtts((a) => { if (a[i]?.preview) URL.revokeObjectURL(a[i].preview); return a.filter((_, j) => j !== i); });
  const onPaste = (e) => { const fs = Array.from(e.clipboardData?.files || []); if (fs.length) { e.preventDefault(); addFiles(fs); } };
  const onScroll = () => { const el = scrollRef.current; if (el) stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; };
  const attachIncident = (i) => setIncs((l) => (l.some((x) => x.id === i.id) || l.length >= 5 ? l : [...l, { id: i.id, title: i.title, severity: i.severity }]));

  async function open(id) {
    if (busy) return;
    setSid(id); setErr(""); setProvider(null); setIncs([]);
    try { const s = await api(`/api/chat/sessions/${id}`); setMsgs(s.messages); setAgent(s.agent); stickRef.current = true; } catch (e) { setErr(e.message); }
  }
  function newChat(withAgent = null) {
    if (busy) return;
    setSid(null); setMsgs([]); setErr(""); setProvider(null); setAgent(withAgent); setIncs([]); setMenu(null);
    setTimeout(() => taRef.current?.focus(), 0);
  }
  async function remove(id) {
    if (!window.confirm("Delete this chat?")) return;
    try { await api(`/api/chat/sessions/${id}`, { method: "DELETE" }); if (sid === id) newChat(); sessions.reload(true); } catch (e) { setErr(e.message); }
  }
  async function rename(id, title) {
    setEditing(null);
    if (!title.trim()) return;
    try { await api(`/api/chat/sessions/${id}`, { method: "PATCH", body: { title: title.trim() } }); sessions.reload(true); } catch (e) { setErr(e.message); }
  }

  const run = useCallback(async (id, body, optimisticUser, optimisticAtts) => {
    setErr("");
    if (optimisticUser) setMsgs((m) => [...m, { id: "tmp-" + Date.now(), role: "user", content: optimisticUser, attachments: optimisticAtts || [] }]);
    setLive({ text: "", steps: [] });
    stickRef.current = true;
    const ac = new AbortController();
    abortRef.current = ac;
    let final = null;
    try {
      await streamPost(`/api/chat/sessions/${id}/stream`, body, (ev, d) => {
        if (ev === "delta") setLive((l) => l && { ...l, text: l.text + d.text });
        else if (ev === "discard_text") setLive((l) => l && { ...l, text: "" });
        else if (ev === "step") setLive((l) => {
          if (!l) return l;
          const steps = l.steps.slice();
          if (d.status === "running") steps.push({ name: d.name, status: "run" });
          else { const j = steps.findLastIndex((s) => s.name === d.name && s.status === "run"); if (j >= 0) steps[j] = { ...steps[j], status: d.status === "ok" ? "done" : "err" }; }
          return { ...l, steps };
        });
        else if (ev === "answer") { final = d; setProvider(d.provider); if (d.error) setErr(d.error); }
        else if (ev === "error") setErr(d.message);
      }, ac.signal);
    } catch (e) {
      setErr(e.message);
    } finally {
      abortRef.current = null;
      setLive(null);
      try { setMsgs((await api(`/api/chat/sessions/${id}`)).messages); } catch { if (final) setMsgs((m) => [...m, { id: "a-" + Date.now(), role: "assistant", content: final.text, trace: final.trace }]); }
      sessions.reload(true);
    }
  }, [sessions]);

  async function send(q2) {
    const t = (q2 ?? text).trim();
    if ((!t && atts.length === 0 && incs.length === 0) || busy) return;
    const sending = atts, sendingIncs = incs;
    setText(""); setAtts([]); setIncs([]); setMenu(null);
    let id = sid;
    try { if (!id) { id = (await api("/api/chat/sessions", { method: "POST", body: agent ? { agent_id: agent.id } : {} })).id; setSid(id); } } catch (e) { setErr(e.message); return; }
    const shown = [...sending.map((a) => ({ name: a.name, kind: a.kind, preview: a.preview })), ...sendingIncs.map((i) => ({ name: `incident-${i.id}.txt`, kind: "text" }))];
    run(id, { text: t, attachments: sending.map((a) => ({ name: a.name, data: a.data })), incident_ids: sendingIncs.map((i) => i.id), mode, source_ids: srcPick },
      t || "(see attached files)", shown);
  }
  const stop = () => abortRef.current?.abort();
  function regenerate() {
    if (busy || !sid) return;
    setMsgs((m) => (m.length && m[m.length - 1].role === "assistant" ? m.slice(0, -1) : m));
    run(sid, { regenerate: true, mode, source_ids: srcPick });
  }
  const copy = (t) => navigator.clipboard?.writeText(t).catch(() => {});
  function usePrompt(p) {
    setText((cur) => (cur.trim() ? cur.trimEnd() + "\n" + p.text : p.text));
    setMenu(null);
    api(`/api/builder/prompts/${p.id}/used`, { method: "POST" }).catch(() => {});
    setTimeout(() => taRef.current?.focus(), 0);
  }
  async function savePrompt(title, body, shared) {
    try { await api("/api/builder/prompts", { method: "POST", body: { title, text: body, shared } }); prompts.reload(true); return true; } catch (e) { setErr(e.message); return false; }
  }
  const pickAgent = (a) => { setMenu(null); setPanel(null); if (!sid && msgs.length === 0) { setAgent(a); setTimeout(() => taRef.current?.focus(), 0); } else newChat(a); };
  const toggleSrc = (id) => setSrcPick((cur) => { const all = (sources.data || []).filter((s) => s.cloud !== "grafana").map((s) => s.id); const base = cur || all; const next = base.includes(id) ? base.filter((x) => x !== id) : [...base, id]; return next.length === all.length ? null : next; });

  const empty = msgs.length === 0 && !busy;
  const srcLabel = srcPick === null ? "All sources" : `${srcPick.length} source${srcPick.length === 1 ? "" : "s"}`;
  const myPrompts = prompts.data || [];
  const myAgents = agents.data || [];

  const composer = (
    <div className={`gpt-compose ${empty ? "centered" : ""}`}>
      {agent && (
        <div className="kc-agentbar">
          <span className="kc-agent-pill" title={agent.description || ""}><span aria-hidden="true">&#9679;</span> {agent.name}</span>
          {!sid && <button className="btn sm" onClick={() => setAgent(null)} aria-label="Stop using this agent">&times;</button>}
          {sid && <span className="muted small">This chat uses this agent. Start a new chat to change it.</span>}
        </div>
      )}
      {(atts.length > 0 || incs.length > 0) && <div className="attrow">
        {atts.map((a, i) => (
          <span className="att" key={`f${i}`}>{a.preview ? <img src={a.preview} alt="" /> : <span aria-hidden="true">{"\u{1F4C4}"}</span>}<span className="nm" title={a.name}>{a.name}</span>
            <button aria-label={`Remove ${a.name}`} onClick={() => dropAtt(i)}>&times;</button></span>))}
        {incs.map((i) => (
          <span className="att inc" key={`i${i.id}`} title={i.title}><SevBadge sev={i.severity} /><span className="nm">#{i.id} {i.title}</span>
            <button aria-label={`Remove incident ${i.id}`} onClick={() => setIncs((l) => l.filter((x) => x.id !== i.id))}>&times;</button></span>))}
      </div>}
      <div className="gpt-box kc-box">
        <input ref={fileRef} type="file" multiple hidden accept="image/png,image/jpeg,image/gif,image/webp,.pdf,.docx,.txt,.md,.log,.json,.yaml,.yml,.csv,.xml" onChange={(e) => { addFiles(e.target.files); e.target.value = ""; }} />
        <textarea ref={taRef} onPaste={onPaste} aria-label="Message" rows={empty ? 2 : 1} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000}
          placeholder={agent ? `Ask ${agent.name}...` : "Ask LogFix anything about your logs, incidents and CI..."} onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); send(); } }} />
        <div className="kc-tools">
          <div className="kc-plus" ref={menuRef}>
            <button className="btn kc-iconbtn" aria-haspopup="menu" aria-expanded={!!menu} aria-label="Add prompts, agents, files, incidents or choose sources" title="Prompts, agents, files, incidents, sources" disabled={busy} onClick={() => setMenu(menu ? null : "root")}>+</button>
            {menu && (
              <div className="kc-menu" role="menu">
                <div className="kc-menu-col">
                  {[["prompts", "Prompts"], ["agents", "Agents"], ["sources", `Sources: ${srcLabel}`]].map(([k, l]) => (
                    <button key={k} role="menuitem" className={`mi ${menu === k ? "on" : ""}`} onClick={() => setMenu(k)} aria-haspopup="menu">{l}<span aria-hidden="true">&rsaquo;</span></button>
                  ))}
                  <button role="menuitem" className="mi" disabled={atts.length >= 4} onClick={() => { setMenu(null); fileRef.current?.click(); }}>Attach files</button>
                  <button role="menuitem" className="mi" onClick={() => { setMenu(null); setPanel("assets"); }}>Attach an incident</button>
                </div>
                {menu === "prompts" && (
                  <div className="kc-menu-col sub" role="menu" aria-label="Prompts">
                    <div className="kc-menu-h">Saved prompts</div>
                    {myPrompts.slice(0, 6).map((p) => <button key={p.id} role="menuitem" className="mi" title={p.text} onClick={() => usePrompt(p)}>{p.title}{p.shared && <span className="badge">team</span>}</button>)}
                    {myPrompts.length === 0 && <div className="muted small kc-pad">No saved prompts yet.</div>}
                    {text.trim() && <button role="menuitem" className="mi accent" onClick={async () => { const t = window.prompt("Name this prompt", text.trim().slice(0, 40)); if (t && await savePrompt(t.slice(0, 80), text.trim(), false)) setMenu(null); }}>Save this message as a prompt</button>}
                    <button role="menuitem" className="mi accent" onClick={() => { setMenu(null); setPanel("prompts"); }}>All prompts &rarr;</button>
                  </div>
                )}
                {menu === "agents" && (
                  <div className="kc-menu-col sub" role="menu" aria-label="Agents">
                    <div className="kc-menu-h">Agents you can use</div>
                    <button role="menuitem" className="mi" onClick={() => pickAgent(null)}>LogFix assistant <span className="muted small">(general)</span></button>
                    {myAgents.slice(0, 6).map((a) => <button key={a.id} role="menuitem" className="mi" title={a.description} onClick={() => pickAgent(a)}>{a.name}</button>)}
                    <button role="menuitem" className="mi accent" onClick={() => { setMenu(null); setPanel("agents"); }}>View all agents &rarr;</button>
                    <a role="menuitem" className="mi accent" href="#/builder">Build a new agent</a>
                  </div>
                )}
                {menu === "sources" && (
                  <div className="kc-menu-col sub" role="menu" aria-label="Sources">
                    <div className="kc-menu-h">Only read these sources</div>
                    <label className="mi check"><input type="checkbox" checked={srcPick === null} onChange={() => setSrcPick(null)} /> All sources</label>
                    {(sources.data || []).filter((s) => s.cloud !== "grafana").map((s) => (
                      <label key={s.id} className="mi check"><input type="checkbox" checked={srcPick === null || srcPick.includes(s.id)} onChange={() => toggleSrc(s.id)} /> {s.name} <CloudBadge cloud={s.cloud} /></label>
                    ))}
                    {agent && <div className="muted small kc-pad">The agent's own source limit still applies.</div>}
                  </div>
                )}
              </div>
            )}
          </div>
          <select className="kc-mode" aria-label="Answer mode" title={MODE_HINT[mode]} value={mode} onChange={(e) => setMode(e.target.value)}>{MODES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
          {srcPick !== null && <span className="chip" title="Change in + > Sources">{srcLabel}</span>}
          <span className="kc-spacer" />
          {busy
            ? <button className="btn send" onClick={stop} aria-label="Stop generating" title="Stop">&#9632;</button>
            : <button className="btn primary send" disabled={!text.trim() && atts.length === 0 && incs.length === 0} onClick={() => send()} aria-label="Send" title="Send (Enter)">&#10148;</button>}
        </div>
      </div>
      {!empty && <div className="gpt-foot">Enter to send, Shift+Enter for a new line. Answers can be wrong; check the cited logs and incidents.</div>}
    </div>
  );

  return (
    <>
      <div className="page-h">
        <h1>Chat</h1><span className="sub">{agent ? `with ${agent.name}` : "ask about your logs, incidents, CI failures and runbooks"}</span>
        <span className="right row"><LlmBadge llm={provider} />
          <button className={`btn sm ${panel ? "primary" : ""}`} aria-pressed={!!panel} onClick={() => setPanel(panel ? null : "agents")}>Context</button>
        </span>
      </div>
      <div className={`gpt kc ${panel ? "with-panel" : ""}`}>
        <aside className="gpt-side" aria-label="Chat history">
          <div className="kc-side-h">
            <b>Chat history</b>
            <button className="btn sm primary" onClick={() => newChat()} disabled={busy}>+ New chat</button>
          </div>
          <div className="kc-search">
            <input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search chats" aria-label="Search chats" />
            <select aria-label="Filter by agent" value={agentFilter} onChange={(e) => setAgentFilter(e.target.value)}>
              <option value="">All</option><option value="0">LogFix assistant</option>
              {usedAgents.map(([id, n]) => <option key={id} value={id}>{n}</option>)}
            </select>
          </div>
          <div className="gpt-list">
            {(sessions.data || []).length === 0 && <div className="muted small" style={{ padding: 10 }}>{qDeb || agentFilter ? "No chats match." : "No chats yet."}</div>}
            {grouped.map(([label, list]) => (
              <div key={label}>
                <div className="kc-group">{label}</div>
                {list.map((s) => (
                  <div className={`gpt-item ${s.id === sid ? "on" : ""}`} key={s.id}>
                    {editing === s.id ? (
                      <input autoFocus defaultValue={s.title} maxLength={80} aria-label="Chat title" onBlur={(e) => rename(s.id, e.target.value)}
                        onKeyDown={(e) => { if (e.key === "Enter") e.target.blur(); if (e.key === "Escape") setEditing(null); }} />
                    ) : (
                      <button className="sess kc-sess" aria-current={s.id === sid} onClick={() => open(s.id)} onDoubleClick={() => setEditing(s.id)} title={`${s.title} (double-click to rename)`}>
                        <span className="t">{s.title}</span>
                        <span className="m">{shortDate(s.updated_at || s.created_at)}{s.agent_name ? ` · ${s.agent_name}` : ""}</span>
                      </button>
                    )}
                    <button className="x" aria-label={`Rename ${s.title}`} title="Rename" onClick={() => setEditing(s.id)}>&#9998;</button>
                    <button className="x" aria-label={`Delete ${s.title}`} title="Delete" onClick={() => remove(s.id)}>&#10005;</button>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </aside>

        <div className={`gpt-main ${dragging ? "dropping" : ""}`}
          onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setDragging(true); } }} onDragLeave={(e) => { if (e.currentTarget === e.target) setDragging(false); }}
          onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files); }}>
          <div className="gpt-scroll" ref={scrollRef} onScroll={onScroll}>
            <div className="gpt-inner">
              <ErrorBox error={err} />
              {empty && (
                <div className="kc-welcome">
                  <div className="kc-hello">Welcome, {user.username}</div>
                  <h2>{agent ? agent.name : "What can we get started on?"}</h2>
                  {agent?.description && <p className="muted">{agent.description}</p>}
                </div>
              )}
              {agent?.conversation_starter && (
                <div className="turn assistant">
                  <div className="av" aria-hidden="true">AI</div>
                  <div className="tbody"><div className="who">{agent.name}</div><div style={{ whiteSpace: "pre-wrap" }}>{agent.conversation_starter}</div></div>
                </div>
              )}
              {empty && composer}
              {empty && (
                agent ? (
                  (agent.starter_prompts || []).length > 0 && <div className="kc-chips">{agent.starter_prompts.map((p) => <button key={p} className="kc-chip" onClick={() => send(p)}>{p}</button>)}</div>
                ) : (
                  <>
                    {myAgents.length > 0 && (
                      <div className="kc-chips">
                        {myAgents.slice(0, 3).map((a) => <button key={a.id} className="kc-chip" title={a.description} onClick={() => pickAgent(a)}>{a.name}</button>)}
                        <button className="kc-link" onClick={() => setPanel("agents")}>See more</button>
                      </div>
                    )}
                    <div className="gpt-sugg">{SUGGEST.map(([s, d]) => <button key={s} onClick={() => send(s)}><b>{s}</b><div className="muted small">{d}</div></button>)}</div>
                    <div className="muted small" style={{ textAlign: "center", marginTop: 12 }}>I read real collected logs with tools and cite log ids. I am read-only: I suggest steps, you run them.</div>
                  </>
                )
              )}
              {msgs.map((m, i) => (
                <div key={m.id + "-" + i} className={`turn ${m.role}`}>
                  <div className="av" aria-hidden="true">{m.role === "user" ? "You" : "AI"}</div>
                  <div className="tbody">
                    <div className="who">{m.role === "user" ? "You" : agent?.name || "LogFix AI"}</div>
                    {m.role === "user" ? <div style={{ whiteSpace: "pre-wrap" }}>{m.content}</div> : <><Markdown text={m.content} />{m.fields && Object.keys(m.fields).length > 0 && <div className="ab-fields" aria-label="Answer fields">{Object.entries(m.fields).map(([k, v]) => <span key={k} className={`chip ${v === null ? "bad" : ""}`}>{k}: <b>{v === null ? "invalid" : String(v)}</b></span>)}</div>}</>}
                    {m.attachments && m.attachments.length > 0 && <div className="attrow" style={{ margin: "6px 0 0", padding: 0 }}>{m.attachments.map((a, k) => <span className="att" key={k}>{a.preview ? <img src={a.preview} alt="" /> : <span aria-hidden="true">{a.kind === "image" ? "\u{1F5BC}" : "\u{1F4C4}"}</span>}<span className="nm">{a.name}</span></span>)}</div>}
                    {m.trace && m.trace.length > 0 && <Trace trace={m.trace} label="How I got this" />}
                    {m.role === "assistant" && !busy && (
                      <div className="turn-actions">
                        <button className="btn sm" onClick={() => copy(m.content)}>Copy</button>
                        {i === msgs.length - 1 && <button className="btn sm" onClick={regenerate}>Regenerate</button>}
                      </div>
                    )}
                    {m.role === "user" && !busy && m.content && m.content !== "(see attached files)" && (
                      <div className="turn-actions"><button className="btn sm" onClick={async () => { const t = window.prompt("Save as a prompt. Name:", m.content.slice(0, 40)); if (t) await savePrompt(t.slice(0, 80), m.content, false); }}>Save as prompt</button></div>
                    )}
                  </div>
                </div>
              ))}
              {live && (
                <div className="turn assistant">
                  <div className="av" aria-hidden="true">AI</div>
                  <div className="tbody" aria-live="polite">
                    <div className="who">{agent?.name || "LogFix AI"}</div>
                    {live.steps.length > 0 && <div className="toolchips">{live.steps.map((s, i) => <span key={i} className={`toolchip ${s.status}`}>{TOOL_LABEL[s.name] || s.name}</span>)}</div>}
                    {live.text ? <div className="cursor"><Markdown text={live.text} /></div> : live.steps.every((s) => s.status !== "run") && <span className="muted cursor">Thinking</span>}
                  </div>
                </div>
              )}
              <div ref={endRef} />
            </div>
          </div>
          {!empty && composer}
        </div>

        {panel && <ContextPanel tab={panel} setTab={setPanel} user={user} agents={myAgents} prompts={myPrompts} msgs={msgs}
          onAgent={pickAgent} onPrompt={usePrompt} onIncident={attachIncident} attached={incs} onSavePrompt={savePrompt}
          onDeletePrompt={async (p) => { if (!window.confirm(`Delete prompt "${p.title}"?`)) return; try { await api(`/api/builder/prompts/${p.id}`, { method: "DELETE" }); prompts.reload(true); } catch (e) { setErr(e.message); } }} />}
      </div>
    </>
  );
}

// Right-hand panel: things you can bring into the chat.
function ContextPanel({ tab, setTab, user, agents, prompts, msgs, onAgent, onPrompt, onIncident, attached, onSavePrompt, onDeletePrompt }) {
  const [f, setF] = useState("");
  const [incQ, setIncQ] = useState("");
  const [incDeb, setIncDeb] = useState("");
  const [adding, setAdding] = useState(null);
  useEffect(() => { const t = setTimeout(() => setIncDeb(incQ.trim()), 300); return () => clearTimeout(t); }, [incQ]);
  const incidents = useLoad(() => (tab === "assets" ? api(`/api/incidents?limit=25&q=${encodeURIComponent(incDeb)}`) : Promise.resolve([])), [tab, incDeb]);
  const files = msgs.flatMap((m) => (m.attachments || []).map((a) => a.name));
  const match = (s) => !f || (s || "").toLowerCase().includes(f.toLowerCase());
  const tabs = [["assets", "Assets"], ["agents", "Agents"], ["prompts", "Prompts"]];

  return (
    <aside className="kc-panel" aria-label="Context">
      <div className="kc-panel-h"><b>Context</b><button className="x" aria-label="Close context panel" onClick={() => setTab(null)}>&times;</button></div>
      <div className="tabs" role="tablist">{tabs.map(([k, l]) => <button key={k} role="tab" className="tab" aria-selected={tab === k} onClick={() => setTab(k)}>{l}</button>)}</div>
      {tab === "assets" && (
        <div className="kc-panel-body">
          <div className="kc-sec">Incidents</div>
          <input type="search" value={incQ} onChange={(e) => setIncQ(e.target.value)} placeholder="Search incidents" aria-label="Search incidents" />
          {(incidents.data || []).length === 0 && <div className="muted small kc-pad">{incidents.loading ? "Loading..." : "No incidents found."}</div>}
          {(incidents.data || []).map((i) => {
            const on = attached.some((x) => x.id === i.id);
            return (
              <div key={i.id} className="kc-item">
                <div className="kc-item-t"><SevBadge sev={i.severity} /> #{i.id} {i.title}</div>
                <div className="row"><span className="muted small">{i.status} · {i.service}</span>
                  <button className="btn sm right" disabled={on || attached.length >= 5} onClick={() => onIncident(i)}>{on ? "Attached" : "Attach"}</button></div>
              </div>
            );
          })}
          <div className="kc-sec">Files in this chat</div>
          {files.length === 0 ? <div className="muted small kc-pad">None yet. Use + &rsaquo; Attach files.</div> : <ul className="kc-files">{files.map((n, i) => <li key={i}>{n}</li>)}</ul>}
        </div>
      )}
      {tab === "agents" && (
        <div className="kc-panel-body">
          <input type="search" value={f} onChange={(e) => setF(e.target.value)} placeholder="Search agents" aria-label="Search agents" />
          <div className="kc-item clickable" onClick={() => onAgent(null)} role="button" tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onAgent(null)}>
            <div className="kc-item-t">LogFix assistant</div><div className="muted small">General assistant with every read-only tool.</div>
          </div>
          {agents.filter((a) => match(a.name) || match(a.description)).map((a) => (
            <div key={a.id} className="kc-item clickable" onClick={() => onAgent(a)} role="button" tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onAgent(a)}>
              <div className="kc-item-t">{a.name} <span className="badge">{a.scope === "team" ? "team" : "personal"}</span></div>
              <div className="muted small">{a.description || "No description"}</div>
            </div>
          ))}
          {agents.length === 0 && <div className="muted small kc-pad">No agents yet.</div>}
          <a className="btn primary kc-build" href="#/builder">+ Build new agent</a>
        </div>
      )}
      {tab === "prompts" && (
        <div className="kc-panel-body">
          <div className="row"><input type="search" value={f} onChange={(e) => setF(e.target.value)} placeholder="Search prompts" aria-label="Search prompts" style={{ flex: 1 }} />
            <button className="btn sm" onClick={() => setAdding({ title: "", text: "", shared: false })}>+ New</button></div>
          {adding && (
            <form className="kc-item" onSubmit={async (e) => { e.preventDefault(); if (await onSavePrompt(adding.title.trim(), adding.text.trim(), adding.shared)) setAdding(null); }}>
              <input required maxLength={80} placeholder="Name" value={adding.title} onChange={(e) => setAdding({ ...adding, title: e.target.value })} aria-label="Prompt name" />
              <textarea required maxLength={4000} rows={3} placeholder="Prompt text" value={adding.text} onChange={(e) => setAdding({ ...adding, text: e.target.value })} aria-label="Prompt text" />
              {can(user, "analyst") && <label className="check small"><input type="checkbox" checked={adding.shared} onChange={(e) => setAdding({ ...adding, shared: e.target.checked })} /> Share with everyone</label>}
              <div className="row"><button className="btn sm primary">Save</button><button type="button" className="btn sm" onClick={() => setAdding(null)}>Cancel</button></div>
            </form>
          )}
          {prompts.filter((p) => match(p.title) || match(p.text)).map((p) => (
            <div key={p.id} className="kc-item">
              <div className="kc-item-t">{p.title} {p.shared && <span className="badge">team</span>}</div>
              <div className="muted small kc-clamp">{p.text}</div>
              <div className="row"><button className="btn sm" onClick={() => onPrompt(p)}>Use</button>{p.mine && <button className="btn sm danger" onClick={() => onDeletePrompt(p)}>Delete</button>}<span className="muted small right">{p.owner_name}</span></div>
            </div>
          ))}
          {prompts.length === 0 && !adding && <div className="muted small kc-pad">No saved prompts. Save one from any message you sent, or click + New.</div>}
        </div>
      )}
    </aside>
  );
}
