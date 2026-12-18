// The incident list: saved views, filters, bulk actions, owner and resolve-by timer.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, download } from "../api.js";
import { can, ErrorBox, Field, handoff, relTime, SevBadge, Spinner, useInterval } from "../ui.jsx";
import { Icon } from "../shell.jsx";
import Inbox, { MuteDialog } from "./Inbox.jsx";
import { cleanTitle, Owner, OwnerPicker, SEV_LABEL, StatusDot, TimerBar, fmtSpan, useNow } from "./incidentBits.jsx";

const PAGE = 50;
const STATUS_OPTS = [["active", "Not resolved"], ["open", "New"], ["acknowledged", "Acknowledged"], ["resolved", "Resolved"], ["", "Any"]];
const SEV_OPTS = [["", "Any"], ["CRITICAL", "Critical"], ["CRITICAL,HIGH", "Critical and high"], ["HIGH", "High"], ["MEDIUM", "Medium"], ["LOW", "Low"], ["INFO", "Info"]];
const DAY_OPTS = [["", "Any time"], ["1", "Last 24 hours"], ["7", "Last 7 days"], ["30", "Last 30 days"]];
const SORT_OPTS = [["priority", "Most urgent"], ["deadline", "Target soonest"], ["newest", "Latest activity"], ["oldest", "Oldest first"]];
const FOLDER_OPTS = [["all", "All active"], ["inbox", "Inbox"], ["unseen", "Unseen"], ["archived", "Archived"], ["trash", "Trash"]];

const same = (a, b) => JSON.stringify(norm(a)) === JSON.stringify(norm(b));
function norm(f) {
  const o = {};
  Object.keys(f || {}).sort().forEach((k) => { if (f[k] !== "" && f[k] != null && f[k] !== false && !(k === "folder" && f[k] === "all")) o[k] = String(f[k]); });
  return o;
}
const toParams = (f) => {
  const p = new URLSearchParams();
  Object.entries(norm(f)).forEach(([k, v]) => p.set(k, v));
  return p;
};

function FSel({ label, value, onChange, children, set }) {
  return (
    <label className={`fsel ${set ? "set" : ""}`}>
      <span className="fl">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>{children}</select>
    </label>
  );
}

export default function IncidentList({ user }) {
  const analyst = can(user, "analyst");
  const [classic, setClassic] = useState(false);
  const [tabs, setTabs] = useState(null);
  const [meta, setMeta] = useState(null);
  const [active, setActive] = useState("open");
  const [base, setBase] = useState({ status: "active" });   // filters of the active tab
  const [f, setF] = useState({ status: "active" });
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState(null);
  const [err, setErr] = useState(null);
  const [sel, setSel] = useState(() => new Set());
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [muting, setMuting] = useState(false);
  const [viewMenu, setViewMenu] = useState(false);
  const seq = useRef(0);
  const now = useNow(30000);

  const loadTabs = useCallback(() => api("/api/incident-list/tabs").then(setTabs).catch(() => {}), []);
  const loadMeta = useCallback(() => api("/api/incident-meta").then(setMeta).catch(() => {}), []);
  const load = useCallback(async (quiet) => {
    const mine = ++seq.current;
    if (!quiet) setErr(null);
    try {
      const p = toParams(f);
      p.set("limit", PAGE);
      p.set("offset", offset);
      const d = await api(`/api/incident-list?${p}`);
      if (mine === seq.current) setData(d);
    } catch (e) {
      if (mine === seq.current) setErr(e);
    }
  }, [f, offset]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { loadTabs(); loadMeta(); }, [loadTabs, loadMeta]);
  useInterval(() => { load(true); loadTabs(); }, 20000, !classic);

  const set = (k) => (v) => { setF((x) => ({ ...x, [k]: v })); setOffset(0); setSel(new Set()); };
  const pickTab = (id, filters) => { setActive(id); setBase(filters); setF({ ...filters }); setOffset(0); setSel(new Set()); setViewMenu(false); };
  const changed = !same(f, base);
  const dif = (k) => String(f[k] ?? "").replace(/^all$/, "") !== String(base[k] ?? "").replace(/^all$/, "") && !(f[k] === false && base[k] == null);
  const [showF, setShowF] = useState(false);
  const nSet = ["status", "severity", "owner", "service", "days", "folder", "cloud", "source_id", "past_target"].filter((k) => f[k] && dif(k)).length;
  const activeView = tabs?.views.find((v) => `view:${v.id}` === active);

  async function act(fn, ok) {
    setBusy(true);
    setMsg(null);
    try {
      await fn();
      if (ok) setMsg({ ok: true, text: ok });
      await Promise.all([load(true), loadTabs()]);
    } catch (e) {
      setMsg({ ok: false, text: e.message });
    } finally {
      setBusy(false);
    }
  }
  const bulk = (action, extra = {}, ok) => act(async () => {
    const r = await api("/api/inbox/actions", { method: "POST", body: { ids: [...sel], action, ...extra } });
    setSel(new Set());
    return r;
  }, ok);

  async function exportCsv() {
    setMsg(null);
    try { await download(`/api/incident-list/export.csv?${toParams(f)}`, "logfix-incidents.csv"); } catch (e) { setMsg({ ok: false, text: e.message }); }
  }

  const items = data?.items || [];
  const allOn = items.length > 0 && items.every((i) => sel.has(i.id));
  const toggleAll = () => setSel(allOn ? new Set() : new Set(items.map((i) => i.id)));
  const toggle = (id) => setSel((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const srcValue = f.source_id ? `s:${f.source_id}` : f.cloud ? `c:${f.cloud}` : "";
  const clouds = useMemo(() => [...new Set((meta?.sources || []).map((s) => s.cloud))], [meta]);
  const openCount = tabs?.builtin.find((t) => t.id === "open")?.count;
  const pastCount = tabs?.builtin.find((t) => t.id === "past")?.count;
  const inTrash = f.folder === "trash";
  const targets = meta?.targets;

  if (classic) {
    return (
      <>
        <div className="page-h"><h1>Folders and rules</h1><button className="btn sm" onClick={() => { setClassic(false); load(); loadTabs(); }}>Back to the incident list</button></div>
        <Inbox user={user} />
      </>
    );
  }

  return (
    <div className="il">
      <div className="page-h il-head">
        <div className="stack" style={{ gap: 2 }}>
          <h1>Incidents</h1>
          <span className="muted">{openCount ?? "…"} open{pastCount ? ` · ${pastCount} past ${pastCount === 1 ? "its" : "their"} target` : ""} · updates every 20 seconds</span>
        </div>
        <div className="row right">
          <button className="btn" onClick={() => setClassic(true)} title="Boxes, muted errors and routing rules">Folders and rules</button>
          <button className="btn" onClick={exportCsv}><Icon name="dl" />Export CSV</button>
        </div>
      </div>

      <div className="views" role="group" aria-label="Views">
        {(tabs?.builtin || []).map((t) => (
          <button key={t.id} className="vtab" aria-pressed={active === t.id} onClick={() => pickTab(t.id, t.filters)}>
            {t.name}<span className={`vc ${t.id === "past" && t.count ? "bad" : ""}`}>{t.count}</span>
          </button>
        ))}
        {(tabs?.views || []).map((v) => (
          <button key={v.id} className="vtab" aria-pressed={active === `view:${v.id}`} onClick={() => pickTab(`view:${v.id}`, v.filters)} title={v.shared ? `Shared by ${v.owner}` : "Only you see this view"}>
            {v.name}{v.shared && <span className="vs" aria-label="shared">shared</span>}<span className="vc">{v.count}</span>
          </button>
        ))}
        {changed && <button className="vtab add" onClick={() => setSaving(true)}>+ Save this view</button>}
        {activeView && activeView.mine && (
          <div className="menu-wrap">
            <button className="icon-btn" aria-label={`Options for the view ${activeView.name}`} aria-expanded={viewMenu} onClick={() => setViewMenu(!viewMenu)}><Icon name="more" /></button>
            {viewMenu && (
              <div className="menu-pop" role="menu">
                {changed && <button className="mi" role="menuitem" onClick={() => act(() => api(`/api/views/${activeView.id}`, { method: "PATCH", body: { filters: f } }).then(() => { setBase({ ...f }); setViewMenu(false); }), "View updated")}>Save the current filters into it</button>}
                {analyst && <button className="mi" role="menuitem" onClick={() => act(() => api(`/api/views/${activeView.id}`, { method: "PATCH", body: { shared: !activeView.shared } }).then(() => setViewMenu(false)), activeView.shared ? "Only you see it now" : "Everyone can use it now")}>{activeView.shared ? "Stop sharing" : "Share with everyone"}</button>}
                <button className="mi danger" role="menuitem" onClick={() => act(() => api(`/api/views/${activeView.id}`, { method: "DELETE" }).then(() => pickTab("open", { status: "active" })), "View deleted")}>Delete this view</button>
              </div>
            )}
          </div>
        )}
      </div>

      {msg && <div className={`alert ${msg.ok ? "alert-ok" : "alert-err"}`} role={msg.ok ? "status" : "alert"}>{msg.text}<button className="btn link" onClick={() => setMsg(null)}>Dismiss</button></div>}

      <section className="card flush">
        <div className={`fbar ${showF ? "open" : ""}`}>
          <button className="btn sm fbar-toggle" aria-expanded={showF} onClick={() => setShowF(!showF)}>Filters{nSet ? ` (${nSet})` : ""}</button>
          <FSel set={dif("status")} label="Status" value={f.status ?? ""} onChange={set("status")}>{STATUS_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</FSel>
          <FSel set={dif("severity")} label="Severity" value={f.severity || ""} onChange={set("severity")}>{SEV_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</FSel>
          <FSel set={dif("owner")} label="Owner" value={f.owner || ""} onChange={set("owner")}>
            <option value="">Anyone</option><option value="me">Me</option><option value="none">Unassigned</option>
            {(meta?.owners.teams || []).length > 0 && <optgroup label="Teams">{meta.owners.teams.map((t) => <option key={t} value={t}>{t}</option>)}</optgroup>}
            <optgroup label="People">{(meta?.owners.users || []).map((u) => <option key={u.name} value={u.name}>{u.label}</option>)}</optgroup>
          </FSel>
          <FSel set={dif("cloud") || dif("source_id")} label="Source" value={srcValue} onChange={(v) => { setF((x) => ({ ...x, cloud: v.startsWith("c:") ? v.slice(2) : "", source_id: v.startsWith("s:") ? v.slice(2) : "" })); setOffset(0); }}>
            <option value="">Any</option>
            {clouds.length > 0 && <optgroup label="Cloud">{clouds.map((c) => <option key={c} value={`c:${c}`}>{c.toUpperCase()}</option>)}</optgroup>}
            <optgroup label="Log source">{(meta?.sources || []).map((s) => <option key={s.id} value={`s:${s.id}`}>{s.name}</option>)}</optgroup>
          </FSel>
          <FSel set={dif("service")} label="Service" value={f.service || ""} onChange={set("service")}>
            <option value="">Any</option>{(meta?.services || []).map((s) => <option key={s} value={s}>{s}</option>)}
          </FSel>
          <FSel set={dif("days")} label="Time" value={f.days || ""} onChange={set("days")}>{DAY_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</FSel>
          <FSel set={dif("folder")} label="Folder" value={f.folder && f.folder !== "all" ? f.folder : ""} onChange={(v) => set("folder")(v || "all")}>
            {FOLDER_OPTS.map(([v, l]) => <option key={v} value={v === "all" ? "" : v}>{l}</option>)}
            {(meta?.boxes || []).length > 0 && <optgroup label="Boxes">{meta.boxes.map((b) => <option key={b.id} value={`box:${b.id}`}>{b.name}</option>)}</optgroup>}
          </FSel>
          <label className={`fsel ${f.past_target ? "set" : ""}`}>
            <span className="fl">Past target</span>
            <input type="checkbox" checked={!!f.past_target} onChange={(e) => set("past_target")(e.target.checked)} />
          </label>
          <span className="right row">
            <label className="fsearch"><Icon name="search" /><input aria-label="Filter by text or number" placeholder="Filter by text or #number" value={f.q || ""} onChange={(e) => set("q")(e.target.value)} /></label>
            <FSel label="Sort" value={f.sort || "priority"} onChange={set("sort")}>{SORT_OPTS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</FSel>
            {changed && <button className="btn link" onClick={() => { setF({ ...base }); setOffset(0); }}>Reset</button>}
          </span>
        </div>

        {sel.size > 0 && (
          <div className="bulk" role="region" aria-label="Actions for selected incidents">
            <b>{sel.size} selected</b>
            {analyst ? (
              inTrash ? (
                <>
                  <button className="btn sm" disabled={busy} onClick={() => bulk("restore", {}, "Restored")}>Restore</button>
                  {can(user, "admin") && <button className="btn sm danger" disabled={busy} onClick={() => bulk("delete", {}, "Deleted for good")}>Delete for good</button>}
                </>
              ) : (
                <>
                  <OwnerPicker meta={meta} disabled={busy} label="Owner" className="btn sm" onPick={(n, k) => bulk("assign", { owner: n, owner_kind: k || undefined }, n ? `Assigned to ${n}` : "Owner removed")}>Assign</OwnerPicker>
                  <select className="sm" aria-label="Change status" value="" disabled={busy} onChange={(e) => e.target.value && bulk("status", { status: e.target.value }, "Status changed")}>
                    <option value="">Change status</option><option value="open">New</option><option value="acknowledged">Acknowledged</option><option value="resolved">Resolved</option>
                  </select>
                  <select className="sm" aria-label="Move to a box" value="" disabled={busy} onChange={(e) => e.target.value !== "" && bulk("move", { box_id: e.target.value === "inbox" ? null : Number(e.target.value) }, "Moved")}>
                    <option value="">Move to</option><option value="inbox">Inbox</option>
                    {(meta?.boxes || []).map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
                  </select>
                  <button className="btn sm" disabled={busy} onClick={() => bulk("seen", {}, "Marked as seen")}>Mark seen</button>
                  <button className="btn sm" disabled={busy} onClick={() => bulk(f.folder === "archived" ? "unarchive" : "archive", {}, f.folder === "archived" ? "Moved back" : "Archived")}>{f.folder === "archived" ? "Move back" : "Archive"}</button>
                  <button className="btn sm" disabled={busy} onClick={() => setMuting(true)}>Mute</button>
                  <button className="btn sm danger" disabled={busy} onClick={() => bulk("trash", {}, "Moved to Trash")}>Move to Trash</button>
                </>
              )
            ) : <span className="muted">Analysts and admins can change incidents.</span>}
            <button className="btn link right" onClick={() => setSel(new Set())}>Clear selection</button>
          </div>
        )}
        {muting && <MuteDialog count={sel.size} onCancel={() => setMuting(false)} onConfirm={(hours, reason) => { setMuting(false); bulk("mute", { mute_hours: hours, reason }, "Muted"); }} />}

        {err && !data ? <div style={{ padding: 16 }}><ErrorBox error={err} onRetry={() => load()} /></div> : !data ? <Spinner /> : items.length === 0 ? (
          <div className="il-empty">
            <b>No incidents match.</b>
            <span className="muted">{changed ? "Try fewer filters." : active === "open" ? "Nothing is open right now." : "Nothing here at the moment."}</span>
            {changed && <button className="btn" onClick={() => { setF({ ...base }); setOffset(0); }}>Reset filters</button>}
          </div>
        ) : (
          <div className="tbl-wrap">
            <table className="itbl">
              <thead>
                <tr>
                  <th scope="col" style={{ width: "4%" }}><input type="checkbox" aria-label="Select all on this page" checked={allOn} onChange={toggleAll} /></th>
                  <th scope="col" style={{ width: "10%" }}>Severity</th>
                  <th scope="col" style={{ width: "30%" }}>Incident</th>
                  <th scope="col" style={{ width: "16%" }}>Owner</th>
                  <th scope="col" style={{ width: "12%" }}>Status</th>
                  <th scope="col" style={{ width: "16%" }}>Resolve by</th>
                  <th scope="col" style={{ width: "12%" }}>Updated</th>
                </tr>
              </thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.id} className={`${sel.has(i.id) ? "on" : ""} ${i.seen ? "" : "unseen"}`}>
                    <td><input type="checkbox" aria-label={`Select INC-${i.id}`} checked={sel.has(i.id)} onChange={() => toggle(i.id)} /></td>
                    <td><SevBadge sev={i.severity} /></td>
                    <th scope="row">
                      <div className="itl">
                        <a href={`#/incidents/${i.id}`}>{!i.seen && <span className="udot" aria-label="not seen yet" />}{cleanTitle(i.title, i.service)}</a>
                        <span className="muted">INC-{i.id}{i.service ? ` · ${i.service}` : ""}{i.source_name ? ` · ${i.source_name}` : ""}{i.duplicate_of ? ` · linked to INC-${i.duplicate_of}` : ""}{i.itsm_ref ? ` · ${i.itsm_ref}` : ""}</span>
                      </div>
                    </th>
                    <td><Owner owner={i.owner} kind={i.owner_kind} /></td>
                    <td><StatusDot status={i.status} /></td>
                    <td><TimerBar inc={i} now={now} /></td>
                    <td className="muted nowrap">{relTime(i.last_seen)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && (
          <div className="il-foot">
            <span>{data.total ? `Showing ${offset + 1}–${Math.min(offset + PAGE, data.total)} of ${data.total}` : "0 incidents"}</span>
            {targets && <span>Resolve targets: {["CRITICAL", "HIGH", "MEDIUM", "LOW"].map((s) => `${SEV_LABEL[s]} ${fmtSpan(targets[s] * 60000)}`).join(" · ")}</span>}
            <span className="row right">
              {can(user, "admin") && <a href="#/admin" onClick={() => { handoff.adminTab = "incidents"; }}>Edit targets and teams</a>}
              {data.total > PAGE && (
                <>
                  <button className="btn sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
                  <button className="btn sm" disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>Next</button>
                </>
              )}
            </span>
          </div>
        )}
      </section>

      {saving && <SaveView analyst={analyst} onCancel={() => setSaving(false)} onSave={(name, shared) => act(async () => {
        const v = await api("/api/views", { method: "POST", body: { name, filters: f, shared } });
        setSaving(false);
        await loadTabs();
        setActive(`view:${v.id}`);
        setBase(v.filters);
        setF({ ...v.filters });
      }, "View saved")} />}
    </div>
  );
}

function SaveView({ analyst, onCancel, onSave }) {
  const [name, setName] = useState("");
  const [shared, setShared] = useState(false);
  const first = useRef(null);
  useEffect(() => { first.current?.focus(); }, []);
  return (
    <div className="modal-back" role="dialog" aria-modal="true" aria-label="Save this view" onKeyDown={(e) => e.key === "Escape" && onCancel()}>
      <form className="modal" onSubmit={(e) => { e.preventDefault(); if (name.trim()) onSave(name.trim(), shared); }}>
        <h2>Save this view</h2>
        <p className="muted">Keeps the current filters as a tab, with a live count.</p>
        <Field label="Name"><input ref={first} value={name} maxLength={40} onChange={(e) => setName(e.target.value)} placeholder="Payments, this week" /></Field>
        {analyst && <label className="check"><input type="checkbox" checked={shared} onChange={(e) => setShared(e.target.checked)} />Share with everyone</label>}
        <div className="row" style={{ justifyContent: "flex-end", marginTop: 10 }}>
          <button type="button" className="btn" onClick={onCancel}>Cancel</button>
          <button className="btn primary" disabled={!name.trim()}>Save</button>
        </div>
      </form>
    </div>
  );
}
