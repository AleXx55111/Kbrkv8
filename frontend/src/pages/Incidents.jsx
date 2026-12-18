import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import PipelineCard from "./Pipeline.jsx";
import CiCard from "./CiCard.jsx";
import IncidentList from "./IncidentList.jsx";
import { MuteDialog } from "./Inbox.jsx";
import { api, openReport } from "../api.js";
import { can, Card, Empty, ErrorBox, fmtTime, handoff, LlmBadge, nav, relTime, SevBadge, Spinner, Trace, useInterval, useLoad } from "../ui.jsx";
import { Icon, initials, useClickAway } from "../shell.jsx";
import { cleanTitle, countdown, fmtSpan, Owner, OwnerPicker, SEV_LABEL, STATUS_LABEL, useNow } from "./incidentBits.jsx";

export default function Incidents({ user, route }) {
  return route.id ? <Detail id={route.id} user={user} /> : <IncidentList user={user} />;
}

// ---------------------------------------------------------------- incident page
function Detail({ id, user }) {
  const { data, error, loading, reload } = useLoad(() => api(`/api/incidents/${id}`), [id]);
  const meta = useLoad(() => api("/api/incident-meta")).data;
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [muting, setMuting] = useState(false);
  const [more, setMore] = useState(false);
  const [actTick, setActTick] = useState(0);
  const moreRef = useRef(null);
  useClickAway(moreRef, () => setMore(false), more);
  const analyst = can(user, "analyst");
  const marked = useRef(false);
  const now = useNow(1000);
  useInterval(() => reload(true), 20000, !!data);

  // Opening an incident counts as seeing it (recorded with your name), like opening an email.
  useEffect(() => {
    if (data && analyst && !data.seen && data.inbox_state !== "trash" && !marked.current) {
      marked.current = true;
      api("/api/inbox/actions", { method: "POST", body: { ids: [data.id], action: "seen" } }).then(() => reload(true)).catch(() => {});
    }
  }, [data, analyst, reload]);

  async function act(fn, ok) {
    setBusy(true);
    setMsg(null);
    setMore(false);
    try {
      await fn();
      if (ok) setMsg({ ok: true, text: ok });
      await reload(true);
      setActTick((t) => t + 1);
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  }
  const inbox = (action, extra = {}, ok) => act(async () => {
    await api("/api/inbox/actions", { method: "POST", body: { ids: [Number(id)], action, ...extra } });
    if (action === "trash") window.location.hash = "#/incidents";
  }, ok);
  const patch = (body, ok) => act(() => api(`/api/incidents/${id}`, { method: "PATCH", body }), ok);
  const investigate = () => act(() => api(`/api/incidents/${id}/investigate`, { method: "POST" }), "The AI is investigating. This takes a few seconds to a minute.");

  if (loading && !data) return <Spinner />;
  if (!data) return <><a href="#/incidents">Back to incidents</a><ErrorBox error={error} onRetry={reload} /></>;
  const running = data.investigations.some((i) => i.status === "running");
  const latestDone = data.investigations.find((i) => i.status === "done");
  const cd = countdown(data, now);
  const askChat = () => { handoff.chatIncident = { id: data.id, title: data.title, severity: data.severity }; nav("chat"); };
  const resolved = data.status === "resolved";

  return (
    <div className="inc">
      <div className="inc-head">
        <div className="grow stack" style={{ gap: 6 }}>
          <span className="crumbs" style={{ margin: 0 }}><a href="#/incidents">Incidents</a> › INC-{data.id}</span>
          <div className="row" style={{ gap: 10 }}>
            <h1 className="inc-title">{cleanTitle(data.title, data.service)}</h1>
            <SevBadge sev={data.severity} />
            {analyst ? (
              <label className="st-pick">
                <span className={`dot st-${data.status}`} aria-hidden="true" />
                <select aria-label="Incident status" value={data.status} disabled={busy} onChange={(e) => patch({ status: e.target.value }, `Status changed to ${STATUS_LABEL[e.target.value]}`)}>
                  <option value="open">New</option><option value="acknowledged">Acknowledged</option><option value="resolved">Resolved</option>
                </select>
              </label>
            ) : <span className="st-pick"><span className={`dot st-${data.status}`} aria-hidden="true" />{STATUS_LABEL[data.status]}</span>}
            {data.inbox_state === "trash" && <span className="badge bad">In Trash</span>}
            {data.inbox_state === "archived" && <span className="badge">Archived</span>}
          </div>
          <span className="muted">
            {data.service || "unknown service"}{data.source_name ? ` · ${data.source_name}` : ""} · opened {fmtTime(data.created_at)}
            {data.duplicate_of ? <> · linked to <a href={`#/incidents/${data.duplicate_of}`}>INC-{data.duplicate_of}</a></> : null} · {data.event_count} events
          </span>
        </div>
        <div className="inc-head-r">
          <div className="hcard">
            <span className="hl">Owner</span>
            {analyst ? (
              <OwnerPicker meta={meta} value={data.owner} kind={data.owner_kind} disabled={busy} className="owner-btn"
                onPick={(n, k) => patch({ owner: n, owner_kind: k || undefined }, n ? `${n} is now the owner` : "Owner removed")} />
            ) : <Owner owner={data.owner} kind={data.owner_kind} size="xs" />}
          </div>
          <div className="hcard">
            <span className="hl">{resolved ? "Resolve target" : "Resolve within"} · target {fmtSpan((data.target_min || 0) * 60000)}</span>
            {resolved ? (
              <span className={`cd ${data.target_state === "missed" ? "bad" : "ok"}`}>{data.target_state === "missed" ? "Missed" : data.target_state === "met" ? "Met" : "Resolved"}</span>
            ) : (
              <span className={`cd ${cd?.past ? "bad" : (data.target_used >= 0.75 ? "warn" : "ok")}`} aria-label={cd?.past ? `Past target by ${cd.text.slice(1)}` : `${cd?.text} left`}>{cd?.text}</span>
            )}
            {!resolved && <span className="tmr-bar"><span className={cd?.past ? "bad" : data.target_used >= 0.75 ? "warn" : "ok"} style={{ width: `${Math.min(100, Math.max(3, ((now - Date.parse(data.created_at)) / (data.target_min * 60000)) * 100))}%` }} /></span>}
          </div>
          {analyst && (
            !latestDone && !running
              ? <button className="btn primary big" disabled={busy} onClick={investigate}><Icon name="spark" />Investigate with AI</button>
              : resolved
                ? <button className="btn big" disabled={busy} onClick={() => patch({ status: "open" }, "Reopened")}>Reopen</button>
                : <button className="btn primary big" disabled={busy} onClick={() => patch({ status: "resolved" }, "Marked as resolved")}>Mark resolved</button>
          )}
          <div className="menu-wrap" ref={moreRef}>
            <button className="icon-btn boxed big" aria-label="More actions" aria-haspopup="menu" aria-expanded={more} onClick={() => setMore(!more)}><Icon name="more" /></button>
            {more && (
              <div className="menu-pop" role="menu">
                {analyst && <button className="mi" role="menuitem" disabled={running} onClick={investigate}>{running ? "AI investigation running" : latestDone ? "Investigate again with AI" : "Investigate with AI"}</button>}
                <button className="mi" role="menuitem" onClick={askChat}>Ask about it in chat</button>
                <button className="mi" role="menuitem" onClick={() => act(() => openReport(id))}>Open the report</button>
                <button className="mi" role="menuitem" onClick={() => act(async () => {
                  const l = await api(`/api/grafana/incident/${id}`);
                  handoff.metrics = { ...l, incident: Number(id) };
                  nav("metrics");
                })}>View metrics</button>
                {analyst && <>
                  <div className="sep" />
                  {data.inbox_state === "trash" ? (
                    <button className="mi" role="menuitem" onClick={() => inbox("restore", {}, "Restored")}>Restore from Trash</button>
                  ) : (
                    <>
                      <button className="mi" role="menuitem" onClick={() => inbox("unseen", {}, "Marked as not seen")}>Mark as not seen</button>
                      {data.inbox_state === "archived"
                        ? <button className="mi" role="menuitem" onClick={() => inbox("unarchive", {}, "Moved back to the inbox")}>Move back to the inbox</button>
                        : <button className="mi" role="menuitem" onClick={() => inbox("archive", {}, "Archived")}>Archive</button>}
                      <button className="mi" role="menuitem" onClick={() => { setMore(false); setMuting(true); }}>Mute this error</button>
                      <button className="mi danger" role="menuitem" onClick={() => inbox("trash")}>Move to Trash</button>
                    </>
                  )}
                </>}
              </div>
            )}
          </div>
        </div>
      </div>
      {muting && <MuteDialog count={1} onCancel={() => setMuting(false)} onConfirm={(hours, reason) => { setMuting(false); inbox("mute", { mute_hours: hours, reason }, "Muted"); }} />}
      {msg && <div className={`alert ${msg.ok ? "alert-ok" : "alert-err"}`} role={msg.ok ? "status" : "alert"}>{msg.text}<button className="btn link" onClick={() => setMsg(null)}>Dismiss</button></div>}

      <div className="inc-grid">
        <div className="inc-main">
          <AiSummary inc={data} running={running} latest={latestDone} analyst={analyst} busy={busy} onInvestigate={investigate} onAsk={askChat}
            onDone={() => { reload(true); setActTick((t) => t + 1); }} />
          <CiCard id={id} analyst={analyst} />
          {!["github", "azure_devops"].includes(data.cloud) && <ServiceMap id={id} admin={can(user, "admin")} tick={data.event_count} />}
          <Activity id={id} user={user} analyst={analyst} tick={actTick} />
          <details className="card more-sec">
            <summary><h2>AI pipeline: all 9 steps</h2><span className="muted">monitor, mask, de-duplicate, classify, root cause, fix, notify, report, ticket</span></summary>
            <div style={{ marginTop: 12 }}><PipelineCard id={id} analyst={analyst} onChange={() => { reload(true); setActTick((t) => t + 1); }} /></div>
          </details>
          <InvestigationHistory data={data} analyst={analyst} onDone={() => reload(true)} />
          <Notes data={data} analyst={analyst} onSave={(notes) => patch({ resolution_notes: notes }, "Notes saved")} busy={busy} />
          <details className="card more-sec" id="sample-logs">
            <summary><h2>Log lines for this error</h2><span className="muted">{data.sample_logs.length} most recent</span></summary>
            {data.sample_logs.length === 0 ? <Empty>No logs kept for this error (removed by the retention rules).</Empty> : (
              <div className="tbl-wrap" style={{ marginTop: 10 }}><table className="tbl">
                <thead><tr><th>ID</th><th>Time</th><th>Severity</th><th>Host</th><th>Message</th></tr></thead>
                <tbody>{data.sample_logs.map((l) => (
                  <tr key={l.id} id={`log-${l.id}`}><td className="muted">#{l.id}</td><td className="nowrap">{fmtTime(l.ts)}</td><td><SevBadge sev={l.severity} /></td><td>{l.host}</td><td className="msg">{l.message}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </details>
        </div>

        <div className="inc-side">
          <Card title="Details">
            <dl className="dl2">
              <dt>Status</dt><dd><span className="sdot2"><span className={`dot st-${data.status}`} aria-hidden="true" />{STATUS_LABEL[data.status]}</span></dd>
              <dt>Severity</dt><dd><SevBadge sev={data.severity} /></dd>
              <dt>Owner</dt><dd><Owner owner={data.owner} kind={data.owner_kind} size="xs" />{data.assigned_by && <span className="muted small"> · by {data.assigned_by}</span>}</dd>
              {data.priority && <><dt>Priority</dt><dd>{data.priority}{data.category ? ` · ${data.category}` : ""}</dd></>}
              <dt>Service</dt><dd>{data.service || "-"}</dd>
              <dt>Source</dt><dd>{data.source_name || "-"}{data.cloud ? <span className="muted"> · {CLOUD_NAME[data.cloud] || data.cloud}</span> : null}</dd>
              <dt>Opened</dt><dd>{fmtTime(data.created_at)}</dd>
              <dt>Last event</dt><dd>{relTime(data.last_seen)}</dd>
              <dt>Target</dt><dd>{fmtSpan((data.target_min || 0) * 60000)} for {SEV_LABEL[data.severity] || data.severity}</dd>
              <dt>ServiceNow</dt><dd>{data.itsm_ref ? (data.itsm_url ? <a href={data.itsm_url} target="_blank" rel="noopener noreferrer">{data.itsm_ref}</a> : data.itsm_ref)
                : analyst ? <button className="btn link" disabled={busy} onClick={() => act(() => api(`/api/incidents/${id}/ticket`, { method: "POST" }), "Ticket created")}>Create ticket</button> : "-"}</dd>
              <dt>Folder</dt><dd>
                {analyst && data.inbox_state !== "trash" ? (
                  <select className="sm" aria-label="Move to a box" value={data.box_id || ""} disabled={busy} onChange={(e) => inbox("move", { box_id: e.target.value ? Number(e.target.value) : null }, "Moved")}>
                    <option value="">Inbox</option>
                    {(meta?.boxes || []).map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                ) : data.inbox_state === "trash" ? "Trash" : (meta?.boxes || []).find((b) => b.id === data.box_id)?.name || "Inbox"}
              </dd>
              <dt>Seen</dt><dd>{data.seen ? `by ${data.seen_by || "someone"} ${relTime(data.seen_at)}` : "not yet"}</dd>
            </dl>
          </Card>
          <PipelineSteps id={id} tick={actTick} />
          <SeenBefore id={id} />
        </div>
      </div>
    </div>
  );
}

const CLOUD_NAME = { aws: "AWS", azure: "Azure", gcp: "GCP", demo: "Demo", github: "GitHub Actions", azure_devops: "Azure DevOps", grafana: "Grafana" };

// ---------------------------------------------------------------- AI summary
function useInvestigation(invId, onDone) {
  const [inv, setInv] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!invId) { setInv(null); return undefined; }
    let stop = false, timer;
    async function tick() {
      try {
        const d = await api(`/api/investigations/${invId}`);
        if (stop) return;
        setInv(d);
        if (d.status === "running") timer = setTimeout(tick, 2000);
        else if (onDone) onDone(d);
      } catch (e) {
        if (!stop) setErr(e.message);
      }
    }
    tick();
    return () => { stop = true; clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [invId]);
  return { inv, err };
}

const CONF = { high: ["ok", "High confidence"], medium: ["warn", "Medium confidence"], low: ["bad", "Low confidence"] };

function AiSummary({ inc, running, latest, analyst, busy, onInvestigate, onAsk, onDone }) {
  const runningInv = inc.investigations.find((i) => i.status === "running");
  const show = runningInv || latest || inc.investigations[0];
  const { inv } = useInvestigation(show?.id, runningInv ? onDone : null);
  const r = inv?.result;
  const conf = r && CONF[r.confidence];
  const evidence = (r?.evidence || []).filter((e) => e.log_id != null).slice(0, 5);
  return (
    <section className="card ai-sum">
      <header className="card-h">
        <h2 className="row" style={{ gap: 8 }}><span className="acc"><Icon name="spark" /></span>Summary by LogFix AI</h2>
        <div className="row">
          {conf && <span className={`badge ${conf[0]}`}>{conf[1]}</span>}
          {inv && <LlmBadge llm={{ provider: inv.provider, model: inv.model, is_real: inv.provider !== "mock" }} />}
        </div>
      </header>
      {!show && (
        <div className="ai-empty">
          <p>No AI investigation yet. The AI reads the logs around this incident, checks the runbooks and past incidents, and explains the cause with evidence.</p>
          {analyst ? <button className="btn primary" disabled={busy} onClick={onInvestigate}><Icon name="spark" />Investigate with AI</button> : <span className="muted">An analyst can start one.</span>}
        </div>
      )}
      {show && (!inv || inv.status === "running" || running) && <Spinner label="The AI is reading the logs and checking the evidence" />}
      {inv && inv.status === "failed" && <div className="alert alert-err" role="alert">The investigation failed: {inv.error}. Check Administration › AI model, then try again.</div>}
      {r && inv.status === "done" && (
        <>
          {r.parse_error && <div className="alert alert-warn">The AI did not answer in the expected format; showing its text as it is.</div>}
          <p className="ai-text">{r.summary}</p>
          {r.root_cause && r.root_cause !== r.summary && <p className="ai-cause"><b>Root cause:</b> {r.root_cause}</p>}
          {evidence.length > 0 && (
            <div className="row ev-chips">
              <span className="muted small">Evidence</span>
              {evidence.map((e, i) => (
                <a key={i} href="#sample-logs" className={`echip ${e.verified ? "" : "nv"}`} title={`${e.verified ? "Checked against the logs" : "Not found in what the tools returned"}: ${e.note || ""}`}
                  onClick={(ev) => { ev.preventDefault(); const d = document.getElementById("sample-logs"); if (d) { d.open = true; d.scrollIntoView({ behavior: "smooth" }); } }}>
                  log #{e.log_id}{!e.verified && " (unchecked)"}
                </a>
              ))}
              {r.grounding && <span className="muted small">{r.grounding.verified} of {r.grounding.total} checked</span>}
            </div>
          )}
          {r.recommendations?.length > 0 && (
            <div className="fixbox">
              <b>Suggested fix</b>
              <ol>{r.recommendations.slice(0, 5).map((x, i) => <li key={i}>{x}</li>)}</ol>
            </div>
          )}
          <div className="row">
            <button className="btn" onClick={onAsk}>Ask a question</button>
            {analyst && <button className="btn" disabled={busy || running} onClick={onInvestigate}>Investigate again</button>}
            <span className="muted small right">{relTime(inv.created_at)}{inv.created_by ? ` · started by ${inv.created_by}` : " · started automatically"}</span>
          </div>
        </>
      )}
    </section>
  );
}

function InvestigationHistory({ data, analyst, onDone }) {
  const [active, setActive] = useState(null);
  const list = data.investigations;
  const cur = active ?? list[0]?.id;
  if (!list.length) return null;
  return (
    <details className="card more-sec">
      <summary><h2>How the AI got this</h2><span className="muted">every step, tool call and the evidence check · {list.length} investigation{list.length === 1 ? "" : "s"}</span></summary>
      <div className="row" style={{ margin: "12px 0" }}>
        {list.length > 1 && (
          <select aria-label="Earlier investigations" value={cur} onChange={(e) => setActive(Number(e.target.value))}>
            {list.map((i) => <option key={i.id} value={i.id}>#{i.id} {i.status} {relTime(i.created_at)}</option>)}
          </select>
        )}
        {!analyst && <span className="muted small">Read only</span>}
      </div>
      {cur && <InvestigationView key={cur} id={cur} onDone={onDone} />}
    </details>
  );
}

function Notes({ data, analyst, onSave, busy }) {
  const [notes, setNotes] = useState(null);
  return (
    <details className="card more-sec" open={!!data.resolution_notes || data.status === "resolved"}>
      <summary><h2>Resolution notes</h2><span className="muted">what fixed it · the AI searches these for future incidents</span></summary>
      <textarea style={{ marginTop: 10 }} aria-label="Resolution notes" value={notes ?? data.resolution_notes ?? ""} onChange={(e) => setNotes(e.target.value)} disabled={!analyst} placeholder="What fixed it?" />
      <div className="row" style={{ marginTop: 8 }}>
        <button className="btn" disabled={!analyst || busy || notes === null} onClick={() => { onSave(notes); setNotes(null); }}>Save notes</button>
      </div>
    </details>
  );
}

// ---------------------------------------------------------------- service map
const NW = 156, NH = 58, CG = 54, RG = 24, PAD = 12, TOP = 26;

function ServiceMap({ id, admin, tick }) {
  const { data, error, reload } = useLoad(() => api(`/api/incidents/${id}/map`), [id]);
  useEffect(() => { if (data) reload(true); /* new events: redraw */ }, [tick]); // eslint-disable-line react-hooks/exhaustive-deps
  const layout = useMemo(() => {
    if (!data || data.nodes.length === 0) return null;
    const layers = [...new Set(data.nodes.map((n) => n.layer))].sort((a, b) => a - b);
    const rank = { incident: 0, failing: 1, healthy: 2 };
    const cols = layers.map((l) => data.nodes.filter((n) => n.layer === l).sort((a, b) => rank[a.status] - rank[b.status] || a.id.localeCompare(b.id)));
    const rows = Math.max(...cols.map((c) => c.length));
    const H = TOP + rows * NH + (rows - 1) * RG + PAD * 2;
    const W = cols.length * NW + (cols.length - 1) * CG + PAD * 2;
    const pos = {};
    cols.forEach((c, ci) => {
      const colH = c.length * NH + (c.length - 1) * RG;
      const y0 = TOP + PAD + (rows * NH + (rows - 1) * RG - colH) / 2;
      c.forEach((n, ri) => { pos[n.id] = { x: PAD + ci * (NW + CG), y: y0 + ri * (NH + RG), col: ci }; });
    });
    return { W, H, pos };
  }, [data]);
  if (error) return <Card title="How the failure spread"><ErrorBox error={error} onRetry={reload} /></Card>;
  if (!data) return <Card title="How the failure spread"><Spinner /></Card>;
  const lonely = data.nodes.length <= 1;
  const root = data.root;
  const edgeClass = (e) => (e.failing ? (e.to === root ? "e-root" : "e-hit") : "e-ok");
  return (
    <section className="card smap">
      <header className="card-h">
        <h2>How the failure spread</h2>
        <div className="row legend small">
          <span><i className="lg-root" />This incident</span><span><i className="lg-hit" />Also failing</span><span><i className="lg-ok" />Healthy</span>
        </div>
      </header>
      {lonely ? (
        <Empty>No connected services were found in the logs around this incident.{admin ? <> Add the dependencies you know under <a href="#/admin" onClick={() => { handoff.adminTab = "incidents"; }}>Administration › Incidents</a>.</> : " An admin can add known dependencies."}</Empty>
      ) : (
        <div className="smap-wrap">
          <svg viewBox={`0 0 ${layout.W} ${layout.H}`} style={{ width: "100%", maxWidth: layout.W * 1.25, height: "auto" }} role="img"
            aria-label={`Service map. ${root} is this incident's service. ${data.nodes.filter((n) => n.status === "failing").map((n) => n.id).join(", ") || "No other service"} also failing.`}>
            <defs>
              {["root", "hit", "ok"].map((k) => (
                <marker key={k} id={`ar-${k}-${id}`} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8 z" className={`m-${k}`} /></marker>
              ))}
            </defs>
            {data.edges.map((e, i) => {
              const a = layout.pos[e.from], b = layout.pos[e.to];
              if (!a || !b) return null;
              let d;
              if (a.col < b.col) {
                const x1 = a.x + NW, y1 = a.y + NH / 2, x2 = b.x - 2, y2 = b.y + NH / 2;
                d = `M${x1},${y1} C${x1 + CG / 2},${y1} ${x2 - CG / 2},${y2} ${x2},${y2}`;
              } else if (a.col > b.col) {
                const x1 = a.x, y1 = a.y + NH / 2, x2 = b.x + NW + 2, y2 = b.y + NH / 2;
                d = `M${x1},${y1} C${x1 - CG / 2},${y1} ${x2 + CG / 2},${y2} ${x2},${y2}`;
              } else {
                const x = a.x + NW / 2, y1 = a.y < b.y ? a.y + NH : a.y, y2 = a.y < b.y ? b.y - 2 : b.y + NH + 2;
                d = `M${x},${y1} L${x},${y2}`;
              }
              const k = edgeClass(e);
              return <path key={i} d={d} className={`edge ${k} ${e.kind === "configured" && !e.failing ? "dash" : ""}`} markerEnd={`url(#ar-${k.slice(2)}-${id})`} />;
            })}
            {data.nodes.map((n) => {
              const p = layout.pos[n.id];
              const sub = n.status === "incident" ? `this incident · ${n.errors}` : n.status === "failing" ? `${n.errors} errors` : "no errors";
              const label = n.id.length > 17 ? n.id.slice(0, 16) + "…" : n.id;
              const ch = n.change;
              return (
                <a key={n.id} href="#/logs" onClick={() => { handoff.logsService = n.id; }} className={`node n-${n.status}`}>
                  <title>{`${n.id}: ${sub}. Open its logs.`}</title>
                  {ch && (
                    <g className="chg">
                      <rect x={p.x} y={p.y - 24} width={NW} height="20" rx="10" />
                      <text x={p.x + NW / 2} y={p.y - 10} textAnchor="middle">{(ch.version ? `${ch.version} at ` : "deployed ") + fmtHM(ch.ts)}</text>
                    </g>
                  )}
                  <rect x={p.x} y={p.y} width={NW} height={NH} rx="12" className="nb" />
                  <circle cx={p.x + NW - 14} cy={p.y + 15} r="4" className="nd" />
                  <text x={p.x + 14} y={p.y + 25} className="nt">{label}</text>
                  <text x={p.x + 14} y={p.y + 43} className="ns">{sub}</text>
                </a>
              );
            })}
          </svg>
        </div>
      )}
      <div className="row small muted" style={{ marginTop: 8 }}>
        <span>{data.inferred ? "Links marked solid were worked out from error messages that name another service, so check them before relying on them." : lonely ? "" : "Built from the logs and the dependencies set by an admin."} Select a service to open its logs.</span>
        {admin && !lonely && <a className="right" href="#/admin" onClick={() => { handoff.adminTab = "incidents"; }}>Edit dependencies</a>}
      </div>
    </section>
  );
}
const fmtHM = (iso) => { try { return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }); } catch { return ""; } };

// ---------------------------------------------------------------- activity and comments
function Activity({ id, user, analyst, tick }) {
  const [items, setItems] = useState(null);
  const [err, setErr] = useState(null);
  const [show, setShow] = useState("all");
  const [text, setText] = useState("");
  const [teams, setTeams] = useState(false);
  const [busy, setBusy] = useState(false);
  const [fail, setFail] = useState("");
  const [all, setAll] = useState(false);
  const load = useCallback(() => api(`/api/incidents/${id}/activity`).then((d) => { setItems(d); setErr(null); }).catch(setErr), [id]);
  useEffect(() => { load(); }, [load, tick]);
  useInterval(load, 20000);
  const sending = (items || []).some((e) => e.posted_to === "sending");
  useInterval(load, 3000, sending);
  async function post(e) {
    e.preventDefault();
    if (!text.trim()) return;
    setBusy(true);
    setFail("");
    try {
      await api(`/api/incidents/${id}/comments`, { method: "POST", body: { text, post_to_teams: teams } });
      setText("");
      await load();
    } catch (x) {
      setFail(x.message);
    } finally {
      setBusy(false);
    }
  }
  async function del(cid) {
    try { await api(`/api/incidents/${id}/comments/${cid}`, { method: "DELETE" }); await load(); } catch (x) { setFail(x.message); }
  }
  const full = (items || []).filter((e) => show === "all" || (show === "comment" ? e.kind === "comment" : e.kind !== "comment"));
  const list = all ? full : full.slice(0, 10);
  const POSTED = { teams: "Posted to Teams", failed: "Teams post failed", not_set_up: "Teams is not set up", sending: "Posting to Teams…" };
  return (
    <section className="card act">
      <header className="card-h">
        <h2>Activity</h2>
        <div className="seg" role="group" aria-label="Show">
          {[["all", "All"], ["comment", "Comments"], ["event", "System"]].map(([k, l]) => <button key={k} aria-pressed={show === k} onClick={() => setShow(k)}>{l}</button>)}
        </div>
      </header>
      {analyst && (
        <form className="composer" onSubmit={post}>
          <label htmlFor={`cm-${id}`} className="small" style={{ fontWeight: 600 }}>Add a comment</label>
          <textarea id={`cm-${id}`} rows={2} maxLength={4000} value={text} onChange={(e) => setText(e.target.value)} placeholder="Write an update for the team. Secrets in it are masked." />
          <div className="row">
            <label className="check small muted"><input type="checkbox" checked={teams} onChange={(e) => setTeams(e.target.checked)} />Also post to Teams</label>
            {fail && <span className="bad-t small" role="alert">{fail}</span>}
            <button className="btn primary right" disabled={busy || !text.trim()}>Comment</button>
          </div>
        </form>
      )}
      {err && !items ? <ErrorBox error={err} onRetry={load} /> : !items ? <Spinner /> : list.length === 0 ? <Empty>Nothing here yet.</Empty> : (
        <ol className="tl">
          {list.map((e, i) => e.kind === "comment" ? (
            <li key={`c${e.id}`} className="tl-c">
              <span className="tl-t">{fmtHM(e.ts)}</span>
              <span className="avatar sm" aria-hidden="true">{initials(e.actor)}</span>
              <div className="bubble">
                <div className="row small"><b>{e.actor}</b><span className="muted">commented {relTime(e.ts)}</span>
                  {e.posted_to && <span className={`muted ${e.posted_to === "failed" ? "bad-t" : ""}`}>· {POSTED[e.posted_to] || e.posted_to}</span>}
                  {(e.actor === user.username || can(user, "admin")) && analyst && <button className="btn link right small" onClick={() => del(e.id)} aria-label="Delete this comment">Delete</button>}
                </div>
                <div className="ctext">{e.text}</div>
              </div>
            </li>
          ) : (
            <li key={`e${i}`} className="tl-e">
              <span className="tl-t" title={fmtTime(e.ts)}>{fmtHM(e.ts)}</span>
              <span className="tl-dot"><i className={`t-${e.tone}`} /></span>
              <span className="tl-x">{e.actor && !["LogFix", "LogFix AI", "system", ""].includes(e.actor) ? <b>{e.actor} </b> : null}{e.text}</span>
            </li>
          ))}
        </ol>
      )}
      {full.length > 10 && <button className="btn link" style={{ marginTop: 10 }} onClick={() => setAll(!all)}>{all ? "Show fewer" : `Show all ${full.length}`}</button>}
    </section>
  );
}

// ---------------------------------------------------------------- side cards
function PipelineSteps({ id, tick }) {
  const [d, setD] = useState(null);
  const load = useCallback(() => api(`/api/incidents/${id}/pipeline`).then(setD).catch(() => {}), [id]);
  useEffect(() => { load(); }, [load, tick]);
  const runningRun = d?.run?.status === "running";
  useInterval(load, 3000, runningRun);
  const stages = d?.run?.stages || [];
  const done = stages.filter((s) => s.status === "ok").length;
  const MARK = { ok: ["✓", "ok"], failed: ["!", "bad"], error: ["!", "bad"], running: ["●", "run"], skipped: ["–", "pend"], pending: ["○", "pend"] };
  return (
    <Card title={d?.run ? `AI pipeline · ${done} of ${stages.length}` : "AI pipeline"}>
      {!d ? <Spinner /> : !d.run ? <p className="muted small" style={{ margin: 0 }}>Not run yet. Open “AI pipeline: all 9 steps” on the left to run it.</p> : (
        <div className="psteps">
          {stages.map((s) => {
            const [m, cls] = MARK[s.status] || ["○", "pend"];
            return <span key={s.agent} className={`ps ${cls}`} title={s.summary || s.status}><span aria-hidden="true">{m}</span>{s.name}<span className="sr-only"> ({s.status})</span></span>;
          })}
        </div>
      )}
    </Card>
  );
}

function SeenBefore({ id }) {
  const { data } = useLoad(() => api(`/api/incidents/${id}/similar`), [id]);
  return (
    <Card title="Seen before">
      {!data ? <Spinner /> : data.length === 0 ? <p className="muted small" style={{ margin: 0 }}>No resolved incident like this one yet. Resolution notes you write here will help next time.</p> : (
        <div className="stack" style={{ gap: 8 }}>
          {data.map((s) => (
            <a key={s.id} className="seen" href={`#/incidents/${s.id}`}>
              <b>{cleanTitle(s.title, s.service)}</b>
              <span className="muted small">INC-{s.id}{s.minutes_to_fix != null ? ` · fixed in ${fmtSpan(s.minutes_to_fix * 60000)}` : ""}{s.same_error ? " · same error" : ""}</span>
              {s.notes && <span className="small">{s.notes}</span>}
            </a>
          ))}
        </div>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- full investigation (kept for engineers)
export function InvestigationView({ id, onDone }) {
  const { inv, err } = useInvestigation(id, onDone);
  if (err) return <ErrorBox error={err} />;
  if (!inv) return <Spinner />;
  const r = inv.result;
  const mock = inv.provider === "mock";
  return (
    <div>
      <div className="row" style={{ marginBottom: 8 }}>
        <LlmBadge llm={{ provider: inv.provider, model: inv.model, is_real: !mock }} />
        <span className={`badge ${inv.status === "done" ? "ok" : inv.status === "failed" ? "bad" : "warn"}`}>{inv.status}</span>
        <span className="muted">started {relTime(inv.created_at)}{inv.created_by ? ` by ${inv.created_by}` : ""}</span>
      </div>
      {inv.status === "running" && <Spinner label="The agent is gathering evidence" />}
      {inv.status === "failed" && <div className="alert alert-err" role="alert">Investigation failed: {inv.error}</div>}
      {r && (
        <>
          <dl className="kv">
            <dt>Root cause</dt><dd>{r.root_cause || "-"}</dd>
            <dt>Confidence</dt><dd><span className={`badge ${r.confidence === "high" ? "ok" : r.confidence === "medium" ? "warn" : "bad"}`}>{r.confidence || "n/a"}</span></dd>
            <dt>Evidence check</dt>
            <dd>{r.grounding ? `${r.grounding.verified} of ${r.grounding.total} cited logs verified against what the tools returned` : "-"}</dd>
          </dl>
          {r.evidence && r.evidence.length > 0 && (
            <>
              <h3>Evidence</h3>
              <ul className="ev">{r.evidence.map((e, i) => (
                <li key={i} className={e.verified ? "v" : "nv"}>
                  <span className={`badge ${e.verified ? "ok" : "bad"}`}>{e.verified ? "verified" : "not verified"}</span>
                  <span className="muted">log #{e.log_id ?? "?"}</span><span className="mono">{e.note}</span>
                </li>
              ))}</ul>
            </>
          )}
          {r.runbooks && r.runbooks.length > 0 && <div>{r.runbooks.map((x) => <span className="chip" key={x}>{x}</span>)}</div>}
          {r.forced_final && <div className="hint">The agent hit its step limit and was asked to answer with what it had.</div>}
          {r.note && <div className="hint">{r.note}</div>}
          {r.usage && (r.usage.input || r.usage.output) ? <div className="hint">Tokens: {r.usage.input} in, {r.usage.output} out</div> : null}
        </>
      )}
      <Trace trace={inv.trace} open />
    </div>
  );
}
