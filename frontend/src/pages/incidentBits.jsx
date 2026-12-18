// Small pieces shared by the incident list and the incident page: owner, status, resolve-by timer.
import { useEffect, useRef, useState } from "react";
import { initials, Icon, useClickAway } from "../shell.jsx";

export const STATUS_LABEL = { open: "New", acknowledged: "Acknowledged", resolved: "Resolved" };
export const SEV_LABEL = { CRITICAL: "Critical", HIGH: "High", MEDIUM: "Medium", LOW: "Low", INFO: "Info" };

// Titles are stored as "service: [service] message". Show the message once, without the repeated service name.
export function cleanTitle(title, service) {
  let t = String(title || "");
  if (service) {
    const esc = service.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    t = t.replace(new RegExp(`^${esc}:\\s*`), "").replace(new RegExp(`^\\[${esc}\\]\\s*`), "");
  }
  return t || String(title || "");
}

export function StatusDot({ status }) {
  return (
    <span className="sdot2">
      <span className={`dot st-${status}`} aria-hidden="true" />
      {STATUS_LABEL[status] || status}
    </span>
  );
}

export function Owner({ owner, kind, size = "sm" }) {
  if (!owner) return <span className="owner none"><span className={`avatar ${size} none`} aria-hidden="true" />Unassigned</span>;
  return (
    <span className="owner" title={kind === "team" ? `Team: ${owner}` : owner}>
      <span className={`avatar ${size}`} aria-hidden="true">{initials(owner)}</span>
      <span className="on">{owner}</span>
    </span>
  );
}

// "42 min left", "3 h 44 min left", "2 days left"
export function fmtSpan(ms) {
  const m = Math.max(0, Math.floor(ms / 60000));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  if (h < 48) return m % 60 ? `${h} h ${m % 60} min` : `${h} h`;
  const d = Math.floor(h / 24);
  return h % 24 ? `${d} days ${h % 24} h` : `${d} days`;
}

export function timerText(inc, now = Date.now()) {
  if (!inc.resolve_by) return { text: "No target", tone: "muted", pct: 0 };
  const due = Date.parse(inc.resolve_by);
  const pct = Math.min(100, Math.round((inc.status === "resolved" ? inc.target_used ?? 1 : Math.max(0, (now - Date.parse(inc.created_at)) / (inc.target_min * 60000))) * 100));
  if (inc.status === "resolved") {
    if (inc.target_state === "missed") return { text: "Missed target", tone: "bad", pct: 100 };
    if (inc.target_state === "met") return { text: "Met target", tone: "ok", pct };
    return { text: "Resolved", tone: "muted", pct: 0 };
  }
  if (now > due) return { text: `Past target by ${fmtSpan(now - due)}`, tone: "bad", pct: 100 };
  return { text: `${fmtSpan(due - now)} left`, tone: pct >= 75 ? "warn" : "ok", pct };
}

export function TimerBar({ inc, now }) {
  const t = timerText(inc, now);
  return (
    <div className="tmr">
      <span className={`tmr-t ${t.tone}`}>{t.text}</span>
      {t.tone !== "muted" && <span className="tmr-bar" aria-hidden="true"><span className={t.tone} style={{ width: `${Math.max(3, t.pct)}%` }} /></span>}
    </div>
  );
}

// mm:ss under an hour, otherwise "3 h 44 min"
export function countdown(inc, now = Date.now()) {
  if (!inc.resolve_by || inc.status === "resolved") return null;
  const left = Date.parse(inc.resolve_by) - now;
  const a = Math.abs(left);
  if (a < 3600000) {
    const m = Math.floor(a / 60000), s = Math.floor((a % 60000) / 1000);
    return { text: `${left < 0 ? "-" : ""}${m}:${String(s).padStart(2, "0")}`, past: left < 0 };
  }
  return { text: `${left < 0 ? "-" : ""}${fmtSpan(a)}`, past: left < 0 };
}

export function useNow(ms = 1000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(t);
  }, [ms]);
  return now;
}

// A button that opens a list of users and teams. onPick(name, kind); name "" removes the owner.
export function OwnerPicker({ meta, value, kind, disabled, onPick, children, className = "", label = "Owner" }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const ref = useRef(null);
  useClickAway(ref, () => setOpen(false), open);
  const users = (meta?.owners?.users || []).filter((u) => !q || u.label.toLowerCase().includes(q.toLowerCase()) || u.name.toLowerCase().includes(q.toLowerCase()));
  const teams = (meta?.owners?.teams || []).filter((t) => !q || t.toLowerCase().includes(q.toLowerCase()));
  const pick = (n, k) => { setOpen(false); setQ(""); onPick(n, k); };
  return (
    <div className="menu-wrap" ref={ref}>
      <button type="button" className={className || "btn"} disabled={disabled} aria-haspopup="listbox" aria-expanded={open} onClick={() => setOpen(!open)} aria-label={children ? undefined : `${label}: ${value || "unassigned"}`}>
        {children || <><Owner owner={value} kind={kind} size="xs" /><Icon name="down" /></>}
      </button>
      {open && (
        <div className="menu-pop picker" role="listbox" aria-label={`Choose ${label.toLowerCase()}`}>
          <input autoFocus placeholder="Find a person or team" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Find a person or team" />
          {teams.length > 0 && <div className="pk-h">Teams</div>}
          {teams.map((t) => (
            <button key={"t" + t} className="mi" role="option" aria-selected={value === t} onClick={() => pick(t, "team")}><span className="avatar xs" aria-hidden="true">{initials(t)}</span>{t}</button>
          ))}
          {users.length > 0 && <div className="pk-h">People</div>}
          {users.map((u) => (
            <button key={"u" + u.name} className="mi" role="option" aria-selected={value === u.name} onClick={() => pick(u.name, "user")}><span className="avatar xs" aria-hidden="true">{initials(u.label)}</span>{u.label}<span className="muted small right">{u.role}</span></button>
          ))}
          {!teams.length && !users.length && <div className="gs-none">No match.</div>}
          {value && <><div className="sep" /><button className="mi" onClick={() => pick("", null)}>Remove the owner</button></>}
          {meta?.owners && !(meta.owners.teams || []).length && <div className="hint" style={{ padding: "6px 10px" }}>Teams are added by an admin under Administration › Incidents.</div>}
        </div>
      )}
    </div>
  );
}
