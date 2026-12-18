import { useCallback, useEffect, useState } from "react";
import { api, clearToken, getToken, hooks } from "./api.js";
import { can, Spinner, useInterval, useRoute } from "./ui.jsx";
import { GlobalSearch, Icon, NAV, Sidebar } from "./shell.jsx";
import { ChangePassword, Login, ProfileDialog } from "./pages/Auth.jsx";
import About from "./pages/About.jsx";
import Overview from "./pages/Overview.jsx";
import Incidents from "./pages/Incidents.jsx";
import Agents from "./pages/Agents.jsx";
import Logs from "./pages/Logs.jsx";
import Sources from "./pages/Sources.jsx";
import Chat from "./pages/Chat.jsx";
import Builder from "./pages/Builder.jsx";
import Knowledge from "./pages/Knowledge.jsx";
import Code from "./pages/Code.jsx";
import Admin from "./pages/Admin.jsx";
import Rca from "./pages/Rca.jsx";
import Health from "./pages/Health.jsx";
import Usage from "./pages/Usage.jsx";
import Risk from "./pages/Risk.jsx";
import Metrics from "./pages/Metrics.jsx";

const COMPONENTS = { overview: Overview, risk: Risk, incidents: Incidents, agents: Agents, rca: Rca, metrics: Metrics, logs: Logs, sources: Sources, chat: Chat, builder: Builder, knowledge: Knowledge, code: Code, health: Health, usage: Usage, admin: Admin, about: About };

function readPref(key, fallback) {
  try { return localStorage.getItem(key) || fallback; } catch { return fallback; }
}
function savePref(key, value) {
  try { localStorage.setItem(key, value); } catch { /* storage unavailable */ }
}

export default function App() {
  const [user, setUser] = useState(null);
  const [boot, setBoot] = useState(true);
  const [mustChange, setMustChange] = useState(false);
  const [showChange, setShowChange] = useState(false);
  const [showProfile, setShowProfile] = useState(false);
  const [theme, setTheme] = useState(() => readPref("logfix.theme", "light"));
  const [glass, setGlass] = useState(() => readPref("logfix.glass", "on"));
  const [mini, setMini] = useState(() => readPref("logfix.mini", "0") === "1");
  const [drawer, setDrawer] = useState(false);
  const [openCount, setOpenCount] = useState(0);
  const [nonce, setNonce] = useState(0);
  const route = useRoute();

  useEffect(() => { document.documentElement.dataset.theme = theme; savePref("logfix.theme", theme); }, [theme]);
  useEffect(() => { document.documentElement.dataset.glass = glass; savePref("logfix.glass", glass); }, [glass]);
  useEffect(() => { savePref("logfix.mini", mini ? "1" : "0"); }, [mini]);
  useEffect(() => { setDrawer(false); }, [route.page, route.id]);

  useEffect(() => {
    const f = () => setNonce((n) => n + 1); // global search handed a query to a page: remount it
    window.addEventListener("logfix-handoff", f);
    return () => window.removeEventListener("logfix-handoff", f);
  }, []);

  useEffect(() => {
    hooks.onUnauthorized = () => { clearToken(); setUser(null); };
    hooks.onPasswordChange = () => setMustChange(true);
    if (getToken()) {
      api("/api/auth/me")
        .then((u) => { setUser(u); setMustChange(u.must_change); })
        .catch(() => {})
        .finally(() => setBoot(false));
    } else {
      setBoot(false);
    }
  }, []);

  const loadCount = useCallback(() => {
    if (!user || mustChange) return;
    api("/api/inbox?view=unseen&limit=1").then((r) => setOpenCount(r.counts.unseen || 0)).catch(() => {});
  }, [user, mustChange]);
  useEffect(loadCount, [loadCount, route.page]);
  useInterval(loadCount, 20000, !!user && !mustChange);

  const logout = () => { clearToken(); setUser(null); setMustChange(false); setShowChange(false); };

  if (boot) return <Spinner label="Starting" />;
  if (!user) return <Login onLogin={(u) => { setUser(u); setMustChange(u.must_change); }} />;
  if (mustChange || showChange)
    return (
      <ChangePassword
        forced={mustChange}
        onDone={async () => {
          try { setUser(await api("/api/auth/me")); } catch { /* handled by hooks */ }
          setMustChange(false);
          setShowChange(false);
        }}
        onCancel={() => setShowChange(false)}
        onLogout={logout}
      />
    );

  const visible = NAV.filter((p) => !p.role || can(user, p.role));
  const current = visible.find((p) => p.id === route.page) || visible[0];
  const Page = COMPONENTS[current.id];

  const showCrumbs = current.id !== "overview" && !(current.id === "incidents" && route.id);
  return (
    <div className="app">
      <a className="skip" href="#main">Skip to content</a>
      <Sidebar user={user} visible={visible} current={current} openCount={openCount} mini={mini} open={drawer}
        onClose={() => setDrawer(false)} onChangePassword={() => setShowChange(true)} onEditProfile={() => setShowProfile(true)} onLogout={logout} glass={glass} setGlass={setGlass} />
      {showProfile && <ProfileDialog user={user} onClose={() => setShowProfile(false)} onSaved={(u) => { setUser(u); setShowProfile(false); }} />}
      <div className="app-main">
        <header className="topbar2">
          <button className="icon-btn menu-only" aria-label="Open the menu" aria-expanded={drawer} onClick={() => setDrawer(true)}><Icon name="menu" /></button>
          <button className="icon-btn mini-toggle" aria-label={mini ? "Show the full menu" : "Make the menu narrow"} title={mini ? "Show the full menu" : "Make the menu narrow"} onClick={() => setMini(!mini)}><Icon name="panel" /></button>
          <GlobalSearch />
          <div className="top-actions">
            <a className="ask-btn" href="#/chat" title="Ask LogFix (chat)"><Icon name="spark" /><span>Ask LogFix</span></a>
            <a className="icon-btn boxed" href="#/incidents" title={`${openCount} incidents not seen yet`} aria-label={`${openCount} incidents not seen yet`}>
              <Icon name="bell" />
              {openCount > 0 && <span className="dot-badge">{openCount > 99 ? "99+" : openCount}</span>}
            </a>
            <button className="icon-btn boxed" aria-label={`Switch to ${theme === "light" ? "dark" : "light"} theme`} title="Light or dark" onClick={() => setTheme(theme === "light" ? "dark" : "light")}>
              <Icon name={theme === "light" ? "moon" : "sun"} />
            </button>
          </div>
        </header>
        <main className="main" id="main" tabIndex={-1}>
          {showCrumbs && <div className="crumbs"><a href="#/overview">Home</a> &rsaquo; {current.label}</div>}
          <Page user={user} route={route} key={`${current.id}-${nonce}`} />
        </main>
      </div>
    </div>
  );
}
