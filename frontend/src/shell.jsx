// App shell pieces: icons, top bar, left rail, global search. Own icons (simple stroke paths).
import { useEffect, useRef, useState } from "react";
import { api } from "./api.js";
import { handoff, nav, relTime, SevBadge } from "./ui.jsx";

const P = {
  home: "M3 11.5 12 4l9 7.5M5.5 10v9.5h13V10M10 19.5v-5h4v5",
  incidents: "M12 3.5 2.8 19.5h18.4L12 3.5ZM12 10v4.5M12 17.2v.1",
  logs: "M4 5.5h16M4 10h16M4 14.5h10M4 19h7",
  sources: "M6.5 18.5a4 4 0 0 1-.5-7.97 6 6 0 0 1 11.6-1.2A4.6 4.6 0 0 1 17.5 18.5h-11ZM9 18.5v2M15 18.5v2",
  agents: "M12 3v3M12 18v3M3 12h3M18 12h3M7 7l2 2M15 15l2 2M17 7l-2 2M9 15l-2 2M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z",
  chat: "M4 5h16v11H9.5L5 20v-4H4V5ZM8 9.5h8M8 12.5h5",
  book: "M5 4.5h10.5a3 3 0 0 1 3 3V20H8a3 3 0 0 1-3-3V4.5ZM5 17a3 3 0 0 1 3-3h10.5M9 8h6",
  code: "m8.5 7-5 5 5 5M15.5 7l5 5-5 5M13.5 5l-3 14",
  mail: "M3.5 6.5h17v11h-17zM3.5 7l8.5 6.5L20.5 7",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 11v5.5M12 7.8v.1",
  admin: "M12 3 4.5 6v5.5c0 4.4 3.1 8 7.5 9.5 4.4-1.5 7.5-5.1 7.5-9.5V6L12 3ZM9 12l2.2 2.2L15.5 10",
  report: "M6 3.5h8l4 4V20.5H6V3.5ZM14 3.5V8h4M9 12h6M9 15.5h6",
  heart: "M12 20s-7.5-4.6-7.5-10.2A4.3 4.3 0 0 1 12 7.2a4.3 4.3 0 0 1 7.5 2.6C19.5 15.4 12 20 12 20ZM7 12.5h2.5l1.5-2.5 2 4.5 1.3-2H17",
  coins: "M12 20.5a8.5 8.5 0 1 0 0-17 8.5 8.5 0 0 0 0 17ZM14.8 9.2c-.5-.9-1.5-1.4-2.8-1.4-1.7 0-2.9.9-2.9 2.1 0 2.8 5.9 1.3 5.9 4.2 0 1.2-1.2 2.1-3 2.1-1.4 0-2.5-.6-3-1.6M12 6v1.8M12 16.2V18",
  gauge: "M4.5 17a8.5 8.5 0 1 1 15 0M12 13.5l4-5M12 15.2a1.7 1.7 0 1 0 0-3.4 1.7 1.7 0 0 0 0 3.4ZM6 20h12",
  graph: "M3.5 19.5h17M6 16l4-5 3 3 5-7M18 7h-3M18 7v3",
  plus: "M12 5v14M5 12h14",
  bell: "M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15L6 16.5ZM10 20.5h4",
  search: "M10.5 17a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13ZM15.5 15.5 20 20",
  menu: "M4 7h16M4 12h16M4 17h16",
  sun: "M12 16.5a4.5 4.5 0 1 0 0-9 4.5 4.5 0 0 0 0 9ZM12 2.5v2M12 19.5v2M2.5 12h2M19.5 12h2M5.3 5.3l1.4 1.4M17.3 17.3l1.4 1.4M5.3 18.7l1.4-1.4M17.3 6.7l1.4-1.4",
  moon: "M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z",
  help: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 .9-1 1.7M12 17v.1",
  term: "M4 5.5h16v13H4v-13ZM7.5 10l3 2.5-3 2.5M12.5 15h4",
  gear: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM19 12a7 7 0 0 0-.1-1.2l2-1.5-2-3.4-2.3 1a7 7 0 0 0-2-1.2L14.3 3h-4l-.4 2.7a7 7 0 0 0-2 1.2l-2.3-1-2 3.4 2 1.5A7 7 0 0 0 5 12c0 .4 0 .8.1 1.2l-2 1.5 2 3.4 2.3-1a7 7 0 0 0 2 1.2l.4 2.7h4l.4-2.7a7 7 0 0 0 2-1.2l2.3 1 2-3.4-2-1.5c.1-.4.1-.8.1-1.2Z",
  pulse: "M3 12h4l2.5-6 4 12 2.5-6H21",
  spark: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8L12 3ZM18.5 15.5l.8 2.2 2.2.8-2.2.8-.8 2.2-.8-2.2-2.2-.8 2.2-.8.8-2.2Z",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  chev: "M9 6l6 6-6 6",
  user: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM4.5 20a7.5 7.5 0 0 1 15 0",
  team: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7ZM2.5 20a6.5 6.5 0 0 1 13 0M16 4.4a3.5 3.5 0 0 1 0 6.3M18.2 14.2A6.5 6.5 0 0 1 21.5 20",
  down: "M6 9l6 6 6-6",
  panel: "M4 5h16v14H4V5ZM9.5 5v14",
  drop: "M12 3.5 6.2 10.6a7 7 0 1 0 11.6 0L12 3.5Z",
  key: "M14.5 9.5a4 4 0 1 1-1.2-2.8M13.3 6.7 20 13.5V17h-3v-2h-2v-2h-2l-1.3-1.3",
  out: "M14 4h5v16h-5M10 8l-4 4 4 4M6 12h10",
  more: "M5 12h.01M12 12h.01M19 12h.01",
  x: "M6 6l12 12M18 6 6 18",
  cols: "M4 5h16v14H4V5ZM9.5 5v14M14.5 5v14",
  dl: "M12 4v11M7.5 10.5 12 15l4.5-4.5M5 19.5h14",
};

export function Icon({ name }) {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={P[name] || P.pulse} />
    </svg>
  );
}

export function BrandMark() {
  return (
    <svg viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill="var(--accent)" />
      <path d="M7.5 19l4.5-5.5 4 5 3-3.7 5.5 4.7" fill="none" stroke="var(--accent-ink)" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

// Pages shown in the rail and the home tiles. color = tile icon color.
export const NAV = [
  { id: "overview", label: "Home", icon: "home" },
  { id: "risk", label: "Risk dashboard", icon: "gauge", color: "#0b5cad" },
  { id: "incidents", label: "Incidents", icon: "incidents", color: "#c4314b" },
  { id: "agents", label: "Agents", icon: "agents", color: "#d83b01" },
  { id: "rca", label: "RCA reports", icon: "report", color: "#b4237a" },
  { id: "metrics", label: "Metrics", icon: "graph", color: "#e8590c" },
  { id: "logs", label: "Logs", icon: "logs", color: "#0a64c2" },
  { id: "sources", label: "Log sources", icon: "sources", color: "#0e7a8a" },
  { id: "chat", label: "Chat", icon: "chat", color: "#7a3fc9" },
  { id: "builder", label: "Agent builder", icon: "spark", color: "#5b3fc9" },
  { id: "knowledge", label: "Knowledge base", icon: "book", color: "#b45309" },
  { id: "code", label: "Code assistant", icon: "code", color: "#137333" },
  { id: "health", label: "Health", icon: "heart", color: "#107c10" },
  { id: "usage", label: "Usage and cost", icon: "coins", color: "#8a6a00" },
  { id: "admin", label: "Administration", icon: "admin", color: "#505a64", role: "admin" },
  { id: "about", label: "About", icon: "info", color: "#0b5cad" },
];

// The menu: Home plus four groups. Only the group you are in opens by itself.
export const GROUPS = [
  { id: "incidents", label: "Incidents", icon: "incidents", pages: ["incidents", "rca", "risk"] },
  { id: "observe", label: "Observe", icon: "pulse", pages: ["logs", "metrics", "health"] },
  { id: "ai", label: "AI", icon: "spark", pages: ["chat", "agents", "builder", "code", "knowledge"] },
  { id: "settings", label: "Settings", icon: "gear", pages: ["sources", "usage", "admin", "about"] },
];
const SUB_LABEL = { incidents: "All incidents", rca: "Root cause reports", agents: "Agents", builder: "Agent builder" };

function readSet(key) {
  try { return new Set(JSON.parse(localStorage.getItem(key) || "[]")); } catch { return new Set(); }
}

export function Sidebar({ user, visible, current, openCount, mini, open, onClose, onChangePassword, onEditProfile, onLogout, glass, setGlass }) {
  const [openGroups, setOpenGroups] = useState(() => readSet("logfix.groups"));
  const [menu, setMenu] = useState(false);
  const ref = useRef(null);
  useClickAway(ref, () => setMenu(false), menu);
  const byId = Object.fromEntries(visible.map((p) => [p.id, p]));
  const groupOf = GROUPS.find((g) => g.pages.includes(current.id));
  const toggle = (id) => setOpenGroups((s) => {
    const n = new Set(s);
    if (n.has(id)) n.delete(id); else n.add(id);
    try { localStorage.setItem("logfix.groups", JSON.stringify([...n])); } catch { /* storage blocked */ }
    return n;
  });
  const home = byId.overview;
  return (
    <>
      <div className={`side-scrim ${open ? "open" : ""}`} onClick={onClose} aria-hidden="true" />
      <nav className={`side ${mini ? "mini" : ""} ${open ? "open" : ""}`} aria-label="Main">
        <a className="brand" href="#/overview" aria-label="LogFix AI home" onClick={onClose}><BrandMark /><span>LogFix AI</span></a>
        {home && (
          <a className="nv" href="#/overview" aria-current={current.id === "overview" ? "page" : undefined} title="Home" onClick={onClose}>
            <Icon name="home" /><span className="lbl">Home</span>
          </a>
        )}
        {GROUPS.map((g) => {
          const pages = g.pages.map((id) => byId[id]).filter(Boolean);
          if (!pages.length) return null;
          const isOpen = openGroups.has(g.id) || groupOf?.id === g.id;
          const here = groupOf?.id === g.id;
          const warn = g.id === "incidents" && openCount > 0;
          return (
            <div key={g.id}>
              {mini ? (
                <a className={`nv ${here ? "on" : ""}`} href={`#/${pages[0].id}`} title={g.label} aria-label={g.label} aria-current={here ? "page" : undefined}><Icon name={g.icon} /></a>
              ) : (
                <button className={`nv ${here ? "on" : ""}`} aria-expanded={isOpen} onClick={() => toggle(g.id)}>
                  <Icon name={g.icon} /><span className="lbl">{g.label}</span>
                  {!isOpen && warn && <span className="cnt" aria-label={`${openCount} not seen`}>{openCount}</span>}
                  <span className="chev"><Icon name="chev" /></span>
                </button>
              )}
              {!mini && isOpen && pages.map((p) => (
                <a key={p.id} className="sb" href={`#/${p.id}`} aria-current={p.id === current.id ? "page" : undefined} onClick={onClose}>
                  {SUB_LABEL[p.id] || p.label}
                  {p.id === "incidents" && openCount > 0 && <span className="cnt" aria-label={`${openCount} not seen`}>{openCount > 99 ? "99+" : openCount}</span>}
                </a>
              ))}
            </div>
          );
        })}
        <div className="side-foot menu-wrap" ref={ref}>
          <button className="userbtn2" aria-haspopup="menu" aria-expanded={menu} onClick={() => setMenu(!menu)} title={user.username}>
            <span className="avatar" aria-hidden="true">{initials(user.display_name || user.username)}</span>
            <span className="ut"><b>{user.display_name || user.username}</b><span>{cap(user.role)}{user.auth_source === "sso" ? " · single sign-on" : ""}</span></span>
          </button>
          {menu && (
            <div className="menu-pop up" role="menu">
              <div className="mh"><b>{user.display_name || user.username}</b>{user.display_name ? `${user.username} · ` : ""}{cap(user.role)} role{user.email ? <><br />{user.email}</> : null}</div>
              <button className="mi" role="menuitemcheckbox" aria-checked={glass === "off"} onClick={() => setGlass(glass === "off" ? "on" : "off")}>
                <Icon name="drop" />{glass === "off" ? "Turn transparency back on" : "Reduce transparency"}
              </button>
              <a className="mi" role="menuitem" href="/api/docs" target="_blank" rel="noopener noreferrer"><Icon name="help" />API reference</a>
              {user.auth_source !== "sso" && <button className="mi" role="menuitem" onClick={() => { setMenu(false); onEditProfile(); }}><Icon name="user" />Edit profile</button>}
              {user.auth_source !== "sso" && <button className="mi" role="menuitem" onClick={() => { setMenu(false); onChangePassword(); }}><Icon name="key" />Change password</button>}
              <div className="sep" />
              <button className="mi" role="menuitem" onClick={onLogout}><Icon name="out" />Sign out</button>
            </div>
          )}
        </div>
      </nav>
    </>
  );
}

export const initials = (name) => {
  const parts = String(name || "?").replace(/[^\p{L}\p{N}\s._-]/gu, "").trim().split(/[\s._-]+/).filter(Boolean);
  return ((parts[0]?.[0] || "?") + (parts.length > 1 ? parts[1][0] : parts[0]?.[1] || "")).toUpperCase();
};
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : "");

export function useClickAway(ref, onAway, active) {
  useEffect(() => {
    if (!active) return undefined;
    const f = (e) => { if (ref.current && !ref.current.contains(e.target)) onAway(); };
    const k = (e) => { if (e.key === "Escape") onAway(); };
    document.addEventListener("mousedown", f);
    document.addEventListener("keydown", k);
    return () => { document.removeEventListener("mousedown", f); document.removeEventListener("keydown", k); };
  }, [active, onAway, ref]);
}

function bump() { window.dispatchEvent(new Event("logfix-handoff")); }

export function GlobalSearch() {
  const [q, setQ] = useState("");
  const [res, setRes] = useState(null);
  const [open, setOpen] = useState(false);
  const wrap = useRef(null);
  const input = useRef(null);
  const seq = useRef(0);
  useClickAway(wrap, () => setOpen(false), open);

  useEffect(() => {
    const f = (e) => {
      if (e.key === "/" && !/^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "")) { e.preventDefault(); input.current?.focus(); }
    };
    window.addEventListener("keydown", f);
    return () => window.removeEventListener("keydown", f);
  }, []);

  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) { setRes(null); return undefined; }
    const mine = ++seq.current;
    const t = setTimeout(async () => {
      const enc = encodeURIComponent(term);
      const [inc, logs, kb] = await Promise.all([
        api(`/api/incidents?q=${enc}&limit=5`).catch(() => []),
        api(`/api/logs?q=${enc}&minutes=1440&limit=5`).catch(() => ({ logs: [], total: 0 })),
        api(`/api/kb/search?q=${enc}`).catch(() => ({ results: [] })),
      ]);
      if (mine === seq.current) setRes({ inc, logs, kb: kb.results || [], term });
    }, 250);
    return () => clearTimeout(t);
  }, [q]);

  const go = (kind) => { handoff[kind] = q.trim(); bump(); setOpen(false); };
  const empty = res && !res.inc.length && !res.logs.logs.length && !res.kb.length;
  return (
    <div className="gsearch" ref={wrap} role="search">
      <input
        ref={input}
        aria-label="Search incidents, logs and runbooks"
        placeholder="Search incidents, logs and runbooks  ( / )"
        value={q}
        onChange={(e) => { setQ(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && q.trim()) { go("logsQ"); nav("logs"); }
        }}
      />
      <svg className="gs-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d={P.search} /></svg>
      {open && q.trim().length >= 2 && (
        <div className="gs-pop">
          {!res && <div className="gs-none">Searching...</div>}
          {empty && <div className="gs-none">No incidents, logs or runbooks match "{res.term}".</div>}
          {res && res.inc.length > 0 && (<><h3>Incidents</h3>{res.inc.map((i) => (
            <a key={i.id} href={`#/incidents/${i.id}`} onClick={() => setOpen(false)}><SevBadge sev={i.severity} /><span className="t">{i.title}</span></a>
          ))}</>)}
          {res && res.logs.logs.length > 0 && (<><h3>Logs (last 24h, {res.logs.total} matches)</h3>{res.logs.logs.map((l) => (
            <a key={l.id} href="#/logs" onClick={() => go("logsQ")}><SevBadge sev={l.severity} /><span className="t mono">{l.message}</span><span className="muted">{relTime(l.ts)}</span></a>
          ))}</>)}
          {res && res.kb.length > 0 && (<><h3>Runbooks (keyword match)</h3>{res.kb.map((d) => (
            <a key={d.doc_id} href="#/knowledge" onClick={() => go("kbQ")}><span className="t">{d.title}</span></a>
          ))}</>)}
        </div>
      )}
    </div>
  );
}
