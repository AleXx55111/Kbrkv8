// Metrics: Grafana dashboards shown inside LogFix. One page for every cloud; a cloud's tab appears once a
// log source for that cloud exists, and turns green when Grafana can read its metrics.
import { useEffect, useMemo, useState } from "react";
import { api } from "../api.js";
import { can, Card, Empty, ErrorBox, relTime, Spinner, takeHandoff, useLoad } from "../ui.jsx";

const RANGES = [["now-1h", "Last 1 hour"], ["now-6h", "Last 6 hours"], ["now-24h", "Last 24 hours"], ["now-7d", "Last 7 days"], ["now-30d", "Last 30 days"]];

function theme() {
  const t = document.documentElement.dataset.theme;
  if (t === "dark" || t === "light") return t;
  return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}

export function frameUrl(path, { from, to, kiosk }) {
  const u = new URL(path || "/grafana/dashboards", window.location.origin);
  if (!u.pathname.startsWith("/grafana/")) return "/grafana/dashboards";
  if (from) u.searchParams.set("from", String(from));
  if (to) u.searchParams.set("to", String(to));
  u.searchParams.set("theme", theme());
  if (!u.searchParams.has("orgId")) u.searchParams.set("orgId", "1");
  if (kiosk) u.searchParams.set("kiosk", "");
  else u.searchParams.delete("kiosk");
  return u.pathname + "?" + u.searchParams.toString().replace(/kiosk=(&|$)/, "kiosk$1");
}

function Setup() {
  return (
    <Card title="Switch on metrics dashboards">
      <p style={{ marginTop: 0 }}>Metrics use Grafana, which runs privately inside LogFix. People sign in with their LogFix account; Grafana is never on the internet by itself.</p>
      <ol className="steps">
        <li>In Render, open this service, then <b>Environment</b>, and add <code>LOGFIX_GRAFANA_MODE</code> = <code>bundled</code>.</li>
        <li>Make sure <code>LOGFIX_PUBLIC_URL</code> is your LogFix address, for example <code>https://your-app.onrender.com</code>.</li>
        <li>Redeploy. Grafana needs roughly 300 MB more memory, so a 512 MB instance may be too small.</li>
        <li>Give each cloud&apos;s credentials read access to metrics: Azure <i>Monitoring Reader</i> on the subscription; AWS <i>CloudWatchReadOnlyAccess</i> plus <i>ec2:DescribeInstances</i>; GCP <i>Monitoring Viewer</i>.</li>
        <li>Come back here. Each cloud you have a log source for appears as a tab.</li>
      </ol>
      <p className="muted" style={{ marginBottom: 0 }}>Without a persistent disk, dashboards you build yourself are lost on redeploy. The ready-made ones are added again automatically.</p>
    </Card>
  );
}

export default function Metrics({ user }) {
  const admin = can(user, "admin");
  const analyst = can(user, "analyst");
  const { data: st, error, loading, reload } = useLoad(() => api("/api/grafana/status"));
  const [hand] = useState(() => takeHandoff("metrics") || null);
  const [tab, setTab] = useState(hand?.cloud || "all");
  const [path, setPath] = useState(hand?.path || null);
  const [range, setRange] = useState(hand ? null : "now-6h");
  const [kiosk, setKiosk] = useState(true);
  const [ready, setReady] = useState(false);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  const [frameKey, setFrameKey] = useState(0);
  const enabled = st?.enabled;

  useEffect(() => {
    if (!enabled) return;
    api("/api/grafana/session", { method: "POST" }).then(() => setReady(true)).catch((e) => setMsg({ error: e.message }));
  }, [enabled]);

  const dash = useLoad(() => (enabled ? api(`/api/grafana/dashboards${tab === "all" ? "" : `?cloud=${tab}`}`) : Promise.resolve({ items: [] })), [enabled, tab]);
  const items = dash.data?.items || [];
  const cloud = st?.clouds?.find((c) => c.cloud === tab);
  useEffect(() => { if (!path && items.length) setPath(items[0].path); }, [items, path]);

  const src = useMemo(() => {
    const from = range ? range : hand?.from;
    const to = range ? "now" : hand?.to;
    return frameUrl(path, { from, to, kiosk });
  }, [path, range, kiosk, hand]);

  if (loading && !st) return <Spinner />;
  if (!st) return <ErrorBox error={error} onRetry={reload} />;
  if (!enabled) return (<><div className="page-h"><h1>Metrics</h1><span className="sub">VM and cluster dashboards for every cloud</span></div><Setup /></>);

  const sync = async () => {
    setBusy(true); setMsg(null);
    try {
      const r = await api("/api/grafana/sync", { method: "POST" });
      setMsg(r.error ? { error: r.error } : { ok: "Clouds synced with Grafana." });
      await reload(true); await dash.reload(true); setFrameKey((k) => k + 1);
    } catch (e) { setMsg({ error: e.message }); } finally { setBusy(false); }
  };
  const pick = (t) => { setTab(t); setPath(null); };

  return (
    <>
      <div className="page-h">
        <h1>Metrics</h1><span className="sub">VM and cluster dashboards for every connected cloud</span>
        <div className="row" style={{ marginLeft: "auto" }}>
          {admin && <button className="btn" disabled={busy} onClick={sync}>{busy ? "Syncing..." : "Sync clouds now"}</button>}
          <a className="btn" href={frameUrl(path, { from: range || hand?.from, to: range ? "now" : hand?.to, kiosk: false })} target="_blank" rel="noopener">Open in new tab</a>
        </div>
      </div>
      {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
      {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
      {!st.reachable && <div className="alert alert-warn">Grafana is not answering yet: {st.error} If LogFix was just deployed, wait a minute and refresh.</div>}
      {hand && <div className="alert alert-ok">Showing the time around incident #{hand.incident}. {hand.how}</div>}

      <div className="mx-tabs" role="tablist" aria-label="Cloud">
        <button role="tab" aria-selected={tab === "all"} className={`mx-tab ${tab === "all" ? "on" : ""}`} onClick={() => pick("all")}>All dashboards</button>
        {st.clouds.map((c) => (
          <button key={c.cloud} role="tab" aria-selected={tab === c.cloud} className={`mx-tab ${tab === c.cloud ? "on" : ""}`} onClick={() => pick(c.cloud)}>
            <span className={`mx-dot ${c.connected ? "ok" : "bad"}`} aria-hidden="true" />{c.title}
            <span className="sr-only">{c.connected ? " (connected)" : " (not connected)"}</span>
          </button>
        ))}
        {st.clouds.length === 0 && <span className="muted" style={{ alignSelf: "center" }}>No cloud connected yet: add an AWS, Azure or GCP source on the Log sources page.</span>}
      </div>

      {cloud && !cloud.connected && (
        <div className="alert alert-warn"><div>
          Grafana cannot read {cloud.title} metrics yet:
          <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>{cloud.sources.map((s) => <li key={s.id}><b>{s.name}</b>: {s.message || "not synced"}</li>)}</ul>
        </div></div>
      )}

      <div className="mx">
        <aside className="mx-side" aria-label="Dashboards">
          <div className="mx-h">Dashboards</div>
          {dash.loading && !dash.data ? <Spinner /> : items.length === 0 ? (
            <p className="muted" style={{ fontSize: 12.5, margin: "4px 8px" }}>{dash.data?.error || (tab === "all" ? "No dashboards yet." : "No dashboards in this cloud's folder yet.")}{admin ? " Try Sync clouds now." : ""}</p>
          ) : items.map((d) => (
            <button key={d.uid} className={`mx-item ${path && path.startsWith(d.path) ? "on" : ""}`} onClick={() => setPath(d.path)} title={d.title}>
              {d.title}{tab === "all" && d.folder ? <span className="muted"> · {d.folder}</span> : null}
            </button>
          ))}
          {analyst && (
            <>
              <div className="mx-h">Grafana</div>
              <button className="mx-item" onClick={() => { setPath("/grafana/explore"); setKiosk(false); }}>Explore metrics</button>
              <button className="mx-item" onClick={() => { setPath("/grafana/alerting/list"); setKiosk(false); }}>Alert rules</button>
              <button className="mx-item" onClick={() => { setPath("/grafana/dashboard/new"); setKiosk(false); }}>New dashboard</button>
            </>
          )}
        </aside>
        <div className="mx-main">
          <div className="row mx-bar">
            <select value={range || ""} aria-label="Time range" onChange={(e) => setRange(e.target.value || null)} style={{ width: "auto" }}>
              {!range && <option value="">Incident time</option>}
              {RANGES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
            </select>
            <label className="check"><input type="checkbox" checked={!kiosk} onChange={(e) => setKiosk(!e.target.checked)} /> Show Grafana menus</label>
            <button className="btn sm" onClick={() => setFrameKey((k) => k + 1)}>Reload</button>
            <span className="muted" style={{ marginLeft: "auto", fontSize: 12.5 }}>
              {st.version ? `Grafana ${st.version}` : ""}{st.last_sync_at ? ` · synced ${relTime(st.last_sync_at)}` : ""}
            </span>
          </div>
          {!ready ? <Spinner label="Signing in to Grafana" /> : !path ? (
            <Empty>Pick a dashboard on the left.</Empty>
          ) : (
            <iframe key={frameKey} className="mx-frame" title="Grafana dashboard" src={src} />
          )}
        </div>
      </div>
    </>
  );
}
