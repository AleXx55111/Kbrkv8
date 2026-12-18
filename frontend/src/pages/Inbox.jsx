// Incident inbox: boxes on the left (drop targets), incidents on the right (draggable rows).
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api.js";
import { can, Card, Empty, ErrorBox, Field, fmtTime, nav, relTime, SevBadge, Spinner, StatusBadge, useInterval, useLoad } from "../ui.jsx";

const PAGE = 50;
const DRAG_TYPE = "application/x-logfix-incidents";
const BOX_COLORS = ["#0a64c2", "#137333", "#b45309", "#7a3fc9", "#c4314b", "#0e7a8a", "#5b6b7a"];
export const MUTE_CHOICES = [[1, "1 hour"], [8, "8 hours"], [24, "24 hours"], [168, "7 days"], [0, "Until I unmute it"]];
const SYSTEM_VIEWS = { inbox: "Inbox", unseen: "Unseen", all: "All active", archived: "Archived", trash: "Trash", muted: "Muted errors", rules: "Rules" };

export function MuteDialog({ count, onCancel, onConfirm }) {
  const [hours, setHours] = useState(24);
  const [reason, setReason] = useState("");
  const first = useRef(null);
  useEffect(() => { first.current?.focus(); }, []);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label="Mute error" onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      <form className="modal" onSubmit={(e) => { e.preventDefault(); onConfirm(hours || null, reason.trim()); }}>
        <h2>Mute {count === 1 ? "this error" : `${count} errors`}</h2>
        <p className="muted">While muted, this error creates no incident, no AI analysis and no alert. It stays listed under Muted errors with its latest count, so it is never hidden completely.</p>
        <Field label="Mute for">
          <select ref={first} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
            {MUTE_CHOICES.map(([h, l]) => <option key={h} value={h}>{l}</option>)}
          </select>
        </Field>
        <Field label="Reason (shown to the team)"><input value={reason} maxLength={300} onChange={(e) => setReason(e.target.value)} placeholder="Known issue, fix planned for Friday" /></Field>
        <div className="row" style={{ justifyContent: "flex-end", marginTop: 14 }}>
          <button type="button" className="btn" onClick={onCancel}>Cancel</button>
          <button className="btn primary">Mute</button>
        </div>
      </form>
    </div>
  );
}

function SideItem({ id, label, count, unseen, color, active, onPick, onDropIds, canDrop }) {
  const [over, setOver] = useState(false);
  const dropProps = canDrop ? {
    onDragOver: (e) => { if (e.dataTransfer.types.includes(DRAG_TYPE)) { e.preventDefault(); e.dataTransfer.dropEffect = "move"; setOver(true); } },
    onDragLeave: () => setOver(false),
    onDrop: (e) => {
      setOver(false);
      const raw = e.dataTransfer.getData(DRAG_TYPE);
      if (!raw) return;
      e.preventDefault();
      try { onDropIds(JSON.parse(raw)); } catch { /* not ours */ }
    },
  } : {};
  return (
    <button type="button" className={`ibx-item ${active ? "on" : ""} ${over ? "drop" : ""}`} aria-current={active ? "true" : undefined} onClick={() => onPick(id)} {...dropProps}>
      {color && <span className="ibx-dot" style={{ background: color }} aria-hidden="true" />}
      <span className="ibx-name">{label}</span>
      {unseen > 0 ? <span className="ibx-unseen" title={`${unseen} not seen yet`}>{unseen}</span> : count > 0 ? <span className="ibx-count">{count}</span> : null}
    </button>
  );
}

export default function Inbox({ user }) {
  const analyst = can(user, "analyst");
  const admin = can(user, "admin");
  const [view, setView] = useState("inbox");
  const [f, setF] = useState({ q: "", severity: "", status: "" });
  const [offset, setOffset] = useState(0);
  const [sel, setSel] = useState(() => new Set());
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [muting, setMuting] = useState(null);
  const [newBox, setNewBox] = useState(null);
  const [renaming, setRenaming] = useState(null);
  const [confirmDel, setConfirmDel] = useState(false);
  const listView = view !== "muted" && view !== "rules";

  const { data, error, loading, reload } = useLoad(() => {
    const p = new URLSearchParams({ view: listView ? view : "inbox", limit: PAGE, offset: listView ? offset : 0 });
    if (listView) Object.entries(f).forEach(([k, v]) => v && p.set(k, v));
    return api("/api/inbox?" + p);
  }, [view, f.q, f.severity, f.status, offset]);
  useInterval(() => reload(true), 10000);
  useEffect(() => { setSel(new Set()); setOffset(0); setConfirmDel(false); }, [view, f.q, f.severity, f.status]);

  const items = listView ? data?.items || [] : [];
  const boxes = data?.boxes || [];
  const counts = data?.counts || {};
  const boxId = view.startsWith("box:") ? Number(view.slice(4)) : null;
  const box = boxes.find((b) => b.id === boxId);
  const title = box ? box.name : SYSTEM_VIEWS[view] || "Inbox";
  const ids = useMemo(() => [...sel].filter((i) => items.some((x) => x.id === i)), [sel, items]);
  const allOn = items.length > 0 && ids.length === items.length;

  async function run(fn, okText) {
    setBusy(true); setMsg(null);
    try { const r = await fn(); if (okText) setMsg({ ok: typeof okText === "function" ? okText(r) : okText }); await reload(true); return r; }
    catch (e) { setMsg({ error: e.message }); return null; }
    finally { setBusy(false); }
  }
  const act = (list, action, extra = {}, okText) => {
    if (!list.length) return null;
    return run(async () => {
      const r = await api("/api/inbox/actions", { method: "POST", body: { ids: list, action, ...extra } });
      setSel(new Set());
      return r;
    }, okText || ((r) => `${r.changed} incident${r.changed === 1 ? "" : "s"} updated.`));
  };
  const dropOn = (target) => (list) => {
    if (target === "inbox") return act(list, "move", { box_id: null }, `Moved ${list.length} to Inbox.`);
    if (target === "archived") return act(list, "archive", {}, `Archived ${list.length}.`);
    if (target === "trash") return act(list, "trash", {}, `Moved ${list.length} to Trash.`);
    const b = boxes.find((x) => x.id === target);
    return act(list, "move", { box_id: target }, `Moved ${list.length} to ${b ? b.name : "box"}.`);
  };
  const toggle = (id) => setSel((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });

  const createBox = (e) => {
    e.preventDefault();
    const name = (newBox || "").trim();
    if (!name) return;
    run(async () => {
      const b = await api("/api/inbox/boxes", { method: "POST", body: { name, color: BOX_COLORS[boxes.length % BOX_COLORS.length] } });
      setNewBox(null); setView(`box:${b.id}`);
    }, `Box "${name}" created. Drag incidents onto it.`);
  };
  const renameBox = (e) => {
    e.preventDefault();
    const name = (renaming || "").trim();
    if (!name || !box) return;
    run(async () => { await api(`/api/inbox/boxes/${box.id}`, { method: "PATCH", body: { name } }); setRenaming(null); }, "Box renamed.");
  };
  const deleteBox = () => run(async () => {
    const r = await api(`/api/inbox/boxes/${box.id}`, { method: "DELETE" });
    setView("inbox");
    return r;
  }, (r) => `Box deleted. ${r.moved_to_inbox} incident(s) went back to the Inbox.`);

  const dragStart = (e, id) => {
    const list = sel.has(id) ? ids : [id];
    e.dataTransfer.setData(DRAG_TYPE, JSON.stringify(list));
    e.dataTransfer.setData("text/plain", list.map((i) => `#${i}`).join(", "));
    e.dataTransfer.effectAllowed = "move";
  };

  return (
    <>
      <div className="page-h"><h1>Incidents</h1><span className="sub">drag incidents onto a box, or tick them and use the buttons</span></div>
      {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
      {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
      <ErrorBox error={error} onRetry={reload} />
      <div className="ibx">
        <aside className="ibx-side" aria-label="Incident boxes">
          <SideItem id="inbox" label="Inbox" count={counts.inbox} unseen={counts.inbox_unseen} active={view === "inbox"} onPick={setView} canDrop={analyst} onDropIds={dropOn("inbox")} />
          <SideItem id="unseen" label="Unseen" count={counts.unseen} active={view === "unseen"} onPick={setView} />
          <SideItem id="all" label="All active" count={counts.all_active} active={view === "all"} onPick={setView} />
          <div className="ibx-h">Boxes</div>
          {boxes.map((b) => (
            <SideItem key={b.id} id={`box:${b.id}`} label={b.name} color={b.color || "#5b6b7a"} count={counts.boxes?.[b.id]?.total} unseen={counts.boxes?.[b.id]?.unseen}
              active={view === `box:${b.id}`} onPick={setView} canDrop={analyst} onDropIds={dropOn(b.id)} />
          ))}
          {analyst && (newBox === null ? (
            <button type="button" className="ibx-item ibx-add" onClick={() => setNewBox("")}>+ New box</button>
          ) : (
            <form className="ibx-new" onSubmit={createBox}>
              <input autoFocus value={newBox} maxLength={40} placeholder="Box name" aria-label="New box name" onChange={(e) => setNewBox(e.target.value)} onKeyDown={(e) => e.key === "Escape" && setNewBox(null)} />
              <button className="btn sm primary" disabled={busy || !newBox.trim()}>Add</button>
            </form>
          ))}
          <div className="ibx-h">Filed away</div>
          <SideItem id="archived" label="Archived" count={counts.archived} active={view === "archived"} onPick={setView} canDrop={analyst} onDropIds={dropOn("archived")} />
          <SideItem id="trash" label="Trash" count={counts.trash} active={view === "trash"} onPick={setView} canDrop={analyst} onDropIds={dropOn("trash")} />
          <div className="ibx-h">Automation</div>
          <SideItem id="muted" label="Muted errors" count={counts.muted} active={view === "muted"} onPick={setView} />
          <SideItem id="rules" label="Rules" active={view === "rules"} onPick={setView} />
        </aside>

        <div className="ibx-main">
          {view === "muted" ? <Muted analyst={analyst} onChange={() => reload(true)} /> : view === "rules" ? <Rules analyst={analyst} boxes={boxes} onChange={() => reload(true)} /> : (
            <Card title={`${title}${data ? ` (${data.total})` : ""}`} actions={box && analyst && (
              renaming === null ? (
                <>
                  <button className="btn sm" onClick={() => setRenaming(box.name)}>Rename box</button>
                  {confirmDel ? (
                    <><span className="muted">Incidents go back to the Inbox.</span><button className="btn sm danger" disabled={busy} onClick={deleteBox}>Yes, delete box</button><button className="btn sm" onClick={() => setConfirmDel(false)}>Cancel</button></>
                  ) : <button className="btn sm danger" onClick={() => setConfirmDel(true)}>Delete box</button>}
                </>
              ) : (
                <form className="row" onSubmit={renameBox}>
                  <input autoFocus value={renaming} maxLength={40} aria-label="Box name" onChange={(e) => setRenaming(e.target.value)} />
                  <button className="btn sm primary">Save</button><button type="button" className="btn sm" onClick={() => setRenaming(null)}>Cancel</button>
                </form>
              )
            )}>
              <div className="ibx-tools">
                {analyst && <label className="check" title="Select all on this page"><input type="checkbox" checked={allOn} onChange={() => setSel(allOn ? new Set() : new Set(items.map((i) => i.id)))} aria-label="Select all" /></label>}
                {ids.length > 0 ? (
                  <div className="row ibx-bulk">
                    <b>{ids.length} selected</b>
                    {view === "trash" ? (
                      <>
                        <button className="btn sm" disabled={busy} onClick={() => act(ids, "restore")}>Restore</button>
                        {admin && <button className="btn sm danger" disabled={busy} onClick={() => act(ids, "delete", {}, (r) => `${r.changed} deleted for good.`)}>Delete for good</button>}
                      </>
                    ) : (
                      <>
                        <button className="btn sm" disabled={busy} onClick={() => act(ids, "seen")}>Mark seen</button>
                        <button className="btn sm" disabled={busy} onClick={() => act(ids, "unseen")}>Mark unseen</button>
                        {view === "archived"
                          ? <button className="btn sm" disabled={busy} onClick={() => act(ids, "unarchive")}>Move back</button>
                          : <button className="btn sm" disabled={busy} onClick={() => act(ids, "archive")}>Archive</button>}
                        <select className="ibx-move" value="" disabled={busy} aria-label="Move selected to a box" onChange={(e) => { const v = e.target.value; if (v) dropOn(v === "inbox" ? "inbox" : Number(v))(ids); }}>
                          <option value="">Move to...</option>
                          <option value="inbox">Inbox</option>
                          {boxes.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                        </select>
                        <button className="btn sm" disabled={busy} onClick={() => setMuting(ids)}>Mute</button>
                        <button className="btn sm danger" disabled={busy} onClick={() => act(ids, "trash")}>Delete</button>
                      </>
                    )}
                  </div>
                ) : (
                  <div className="row ibx-filter">
                    <input className="ibx-q" value={f.q} placeholder="Search title or service" aria-label="Search incidents" onChange={(e) => setF({ ...f, q: e.target.value })} />
                    <select value={f.severity} aria-label="Severity" onChange={(e) => setF({ ...f, severity: e.target.value })}><option value="">All severities</option><option>CRITICAL</option><option>HIGH</option><option>MEDIUM</option></select>
                    <select value={f.status} aria-label="Status" onChange={(e) => setF({ ...f, status: e.target.value })}><option value="">Any status</option><option>open</option><option>acknowledged</option><option>resolved</option></select>
                    {view === "trash" && admin && counts.trash > 0 && (confirmDel
                      ? <><button className="btn sm danger" disabled={busy} onClick={() => run(() => api("/api/inbox/trash/empty", { method: "POST" }), (r) => `${r.changed} deleted for good.`).then(() => setConfirmDel(false))}>Yes, delete all for good</button><button className="btn sm" onClick={() => setConfirmDel(false)}>Cancel</button></>
                      : <button className="btn sm danger" onClick={() => setConfirmDel(true)}>Empty trash</button>)}
                  </div>
                )}
              </div>
              {loading && !data ? <Spinner /> : items.length === 0 ? (
                <Empty>{view === "inbox" ? "Nothing in the Inbox. New incidents appear here when collected logs repeat an error."
                  : view === "trash" ? "Trash is empty. Deleted incidents wait here until an admin removes them for good."
                    : view === "archived" ? "Nothing archived. Archived incidents come back on their own if the error happens again."
                      : box ? "This box is empty. Drag incidents here, or add a rule to file them automatically." : "No incidents match."}</Empty>
              ) : (
                <div className="tbl-wrap"><table className="tbl ibx-tbl">
                  <thead><tr>{analyst && <th aria-label="Select" />}<th aria-label="Seen" /><th>Priority</th><th>Severity</th><th>Status</th><th>Incident</th><th className="num">Events</th><th>Last seen</th>{analyst && <th aria-label="Actions" />}</tr></thead>
                  <tbody>{items.map((i) => (
                    <tr key={i.id} className={`${i.seen ? "" : "unseen"} ${sel.has(i.id) ? "picked" : ""}`} draggable={analyst} onDragStart={(e) => dragStart(e, i.id)}>
                      {analyst && <td className="ibx-c"><input type="checkbox" checked={sel.has(i.id)} onChange={() => toggle(i.id)} aria-label={`Select incident ${i.id}`} /></td>}
                      <td className="ibx-c"><span className={i.seen ? "ibx-seen" : "ibx-new-dot"} title={i.seen ? `Seen by ${i.seen_by || "someone"} ${relTime(i.seen_at)}` : "Not seen yet"} /></td>
                      <td>{i.priority ? <span className={`prio ${i.priority}`}>{i.priority}</span> : <span className="muted">-</span>}</td>
                      <td><SevBadge sev={i.severity} /></td><td><StatusBadge status={i.status} /></td>
                      <td className="ibx-title">
                        <a href={`#/incidents/${i.id}`} draggable={false}>{i.title}</a>
                        <div className="muted ibx-sub">#{i.id}{i.service ? ` · ${i.service}` : ""}{!boxId && i.box_id && view !== "inbox" ? ` · ${boxes.find((b) => b.id === i.box_id)?.name || "box"}` : ""}{i.state_changed_by && view !== "inbox" && view !== "unseen" && view !== "all" && !boxId ? ` · by ${i.state_changed_by} ${relTime(i.state_changed_at)}` : ""}</div>
                      </td>
                      <td className="num">{i.event_count}</td><td className="nowrap muted">{relTime(i.last_seen)}</td>
                      {analyst && (
                        <td className="nowrap ibx-acts">
                          {view === "trash" ? <button className="btn sm" disabled={busy} onClick={() => act([i.id], "restore")}>Restore</button> : (
                            <>
                              <button className="btn sm" disabled={busy} onClick={() => act([i.id], i.seen ? "unseen" : "seen", {}, i.seen ? "Marked unseen." : "Marked seen.")}>{i.seen ? "Unseen" : "Seen"}</button>
                              {view === "archived"
                                ? <button className="btn sm" disabled={busy} onClick={() => act([i.id], "unarchive", {}, "Moved back.")}>Move back</button>
                                : <button className="btn sm" disabled={busy} onClick={() => act([i.id], "archive", {}, "Archived.")}>Archive</button>}
                            </>
                          )}
                        </td>
                      )}
                    </tr>
                  ))}</tbody>
                </table></div>
              )}
              {data && data.total > PAGE && (
                <div className="row" style={{ marginTop: 12 }}>
                  <button className="btn sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
                  <span className="muted">{offset + 1}-{Math.min(offset + PAGE, data.total)} of {data.total}</span>
                  <button className="btn sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
                </div>
              )}
            </Card>
          )}
        </div>
      </div>
      {muting && <MuteDialog count={muting.length} onCancel={() => setMuting(null)} onConfirm={(hours, reason) => { const list = muting; setMuting(null); act(list, "mute", { mute_hours: hours, reason }, `Muted ${list.length}. See Muted errors to undo.`); }} />}
    </>
  );
}

function Muted({ analyst, onChange }) {
  const { data, error, loading, reload } = useLoad(() => api("/api/inbox/mutes"));
  const [err, setErr] = useState("");
  const unmute = async (m) => {
    setErr("");
    try { await api(`/api/inbox/mutes/${m.id}`, { method: "DELETE" }); await reload(true); onChange(); } catch (e) { setErr(e.message); }
  };
  return (
    <Card title="Muted errors">
      <p className="muted" style={{ marginTop: 0 }}>These errors create no incident and no alert while muted. The count shows they are still happening.</p>
      <ErrorBox error={error || err} onRetry={reload} />
      {loading && !data ? <Spinner /> : !data?.length ? <Empty>Nothing is muted. To mute an error, tick an incident and choose Mute.</Empty> : (
        <div className="tbl-wrap"><table className="tbl">
          <thead><tr><th>Error</th><th>Service</th><th>Muted until</th><th>Still happening</th><th>Reason</th><th>By</th>{analyst && <th />}</tr></thead>
          <tbody>{data.map((m) => (
            <tr key={m.id}>
              <td>{m.title || m.fingerprint}</td><td>{m.service || "-"}</td>
              <td className="nowrap">{m.active ? (m.until ? fmtTime(m.until) : "Until unmuted") : <span className="badge">ended</span>}</td>
              <td className="nowrap">{m.last_hit ? <span className="badge warn" title={fmtTime(m.last_hit)}>{m.last_count} in the last hour, {relTime(m.last_hit)}</span> : <span className="muted">not since muting</span>}</td>
              <td>{m.reason || <span className="muted">-</span>}</td><td className="nowrap muted">{m.created_by} · {relTime(m.created_at)}</td>
              {analyst && <td><button className="btn sm" onClick={() => unmute(m)}>{m.active ? "Unmute" : "Remove"}</button></td>}
            </tr>
          ))}</tbody>
        </table></div>
      )}
    </Card>
  );
}

const EMPTY_RULE = { name: "", service: "", title_contains: "", severity_min: "", box_id: "", mark_seen: false, archive: false };
function describeMatch(m) {
  const p = [];
  if (m.service) p.push(`service is "${m.service}"`);
  if (m.title_contains) p.push(`title contains "${m.title_contains}"`);
  if (m.severity_min) p.push(`severity is ${m.severity_min} or higher`);
  if (m.category) p.push(`category is "${m.category}"`);
  if (m.source_id) p.push(`from source #${m.source_id}`);
  return p.join(" and ");
}
function describeAction(a, boxes) {
  const p = [];
  if (a.box_id) p.push(`move to ${boxes.find((b) => b.id === a.box_id)?.name || "a deleted box"}`);
  if (a.mark_seen) p.push("mark seen");
  if (a.archive) p.push("archive (no AI analysis, no alert)");
  return p.join(", ") || "nothing";
}

function Rules({ analyst, boxes, onChange }) {
  const { data, error, loading, reload } = useLoad(() => api("/api/inbox/rules"));
  const services = useLoad(() => api("/api/logs/services")).data || [];
  const [form, setForm] = useState(EMPTY_RULE);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const guard = async (fn, ok) => {
    setBusy(true); setMsg(null);
    try { const r = await fn(); setMsg({ ok: typeof ok === "function" ? ok(r) : ok }); await reload(true); onChange(); } catch (e) { setMsg({ error: e.message }); } finally { setBusy(false); }
  };
  const save = (e) => {
    e.preventDefault();
    guard(async () => {
      await api("/api/inbox/rules", { method: "POST", body: {
        name: form.name.trim(), enabled: true,
        match: { service: form.service, title_contains: form.title_contains, severity_min: form.severity_min },
        action: { box_id: form.box_id ? Number(form.box_id) : null, mark_seen: form.mark_seen, archive: form.archive },
      } });
      setForm(EMPTY_RULE);
    }, "Rule added. It applies to new incidents from now on.");
  };
  const toggle = (r) => guard(() => api(`/api/inbox/rules/${r.id}`, { method: "PATCH", body: { name: r.name, enabled: !r.enabled, match: r.match, action: r.action } }), r.enabled ? "Rule paused." : "Rule switched on.");
  return (
    <>
      <Card title="Rules">
        <p className="muted" style={{ marginTop: 0 }}>Rules file new incidents automatically, like mail filters. They run in the order shown when an incident is created.</p>
        {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
        {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
        <ErrorBox error={error} onRetry={reload} />
        {loading && !data ? <Spinner /> : !data?.length ? <Empty>No rules yet.{analyst ? " Add one below." : ""}</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Rule</th><th>When</th><th>Then</th><th className="num">Used</th><th>State</th>{analyst && <th />}</tr></thead>
            <tbody>{data.map((r) => (
              <tr key={r.id}>
                <td><b>{r.name}</b></td><td>{describeMatch(r.match)}</td><td>{describeAction(r.action, boxes)}</td><td className="num">{r.hits}</td>
                <td><span className={`badge ${r.enabled ? "ok" : ""}`}>{r.enabled ? "on" : "paused"}</span></td>
                {analyst && (
                  <td className="nowrap">
                    <button className="btn sm" disabled={busy} onClick={() => toggle(r)}>{r.enabled ? "Pause" : "Switch on"}</button>{" "}
                    <button className="btn sm" disabled={busy || !r.enabled} title="Run this rule over the incidents that are active now" onClick={() => guard(() => api(`/api/inbox/rules/${r.id}/apply`, { method: "POST" }), (x) => `Applied to ${x.matched} existing incident(s).`)}>Apply now</button>{" "}
                    <button className="btn sm danger" disabled={busy} onClick={() => guard(() => api(`/api/inbox/rules/${r.id}`, { method: "DELETE" }), "Rule deleted.")}>Delete</button>
                  </td>
                )}
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      {analyst && (
        <Card title="Add a rule" className="mt">
          <form onSubmit={save}>
            <div className="form-grid">
              <Field label="Rule name"><input required maxLength={60} value={form.name} onChange={set("name")} placeholder="Billing errors" /></Field>
              <Field label="When the service is" hint="Leave empty for any service."><input list="ibx-services" value={form.service} onChange={set("service")} placeholder="payment-service" /><datalist id="ibx-services">{services.map((s) => <option key={s} value={s} />)}</datalist></Field>
              <Field label="And the title contains" hint="Leave empty for any text."><input value={form.title_contains} onChange={set("title_contains")} placeholder="timeout" /></Field>
              <Field label="And severity is at least"><select value={form.severity_min} onChange={set("severity_min")}><option value="">Any</option><option>MEDIUM</option><option>HIGH</option><option>CRITICAL</option></select></Field>
              <Field label="Then move it to" hint={boxes.length ? "" : "Create a box first to use this."}><select value={form.box_id} onChange={set("box_id")}><option value="">Leave in the Inbox</option>{boxes.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}</select></Field>
            </div>
            <div className="row" style={{ margin: "10px 0" }}>
              <label className="check"><input type="checkbox" checked={form.mark_seen} onChange={set("mark_seen")} /> Mark as seen</label>
              <label className="check"><input type="checkbox" checked={form.archive} onChange={set("archive")} /> Archive on arrival (skips AI analysis and alerts)</label>
            </div>
            <button className="btn primary" disabled={busy || !form.name.trim()}>Add rule</button>
          </form>
        </Card>
      )}
    </>
  );
}
