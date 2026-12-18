import { useEffect, useState } from "react";
import { api, download } from "../api.js";
import { can, Card, Empty, ErrorBox, Field, fmtTime, relTime, Spinner, useInterval, useLoad } from "../ui.jsx";

const STATUS = { ok: ["Within target", "ok"], warn: ["Needs a look", "warn"], breach: ["Outside target", "bad"], nodata: ["No data yet", ""] };
const RAG = { red: ["Red", "bad"], amber: ["Amber", "warn"], green: ["Green", "ok"] };
const OVERALL = { red: "fail", amber: "warn", green: "ok" };
const SERIES = [["critical", "Critical"], ["high", "High"], ["medium", "Medium"]];
const TARGET_FIELDS = [
  ["open_critical_max", "Open critical incidents allowed"], ["open_high_max", "Open high incidents allowed"],
  ["first_look_minutes", "First look within (minutes)"], ["resolve_hours", "Resolve within (hours)"],
  ["repeat_pct_max", "Repeat incidents allowed (%)"], ["aged_days", "An open incident is aged after (days)"],
];
const day = (d) => new Date(d + "T00:00:00Z").toLocaleDateString([], { month: "short", day: "numeric", timeZone: "UTC" });
const show = (k) => (k.value == null ? "No data" : `${k.value}${k.unit === "%" ? "%" : k.unit ? ` ${k.unit}` : ""}`);

function change(k) {
  if (k.value == null || k.previous == null) return null;
  const d = Math.round((k.value - k.previous) * 10) / 10;
  if (d === 0) return "Same as the previous period";
  const better = (d < 0) === k.lower_is_better;
  return `${better ? "Better" : "Worse"}: was ${k.previous}${k.unit === "%" ? "%" : k.unit ? ` ${k.unit}` : ""} in the previous period`;
}

function Trend({ trend }) {
  const { buckets, step_days: step } = trend;
  const total = (b) => b.critical + b.high + b.medium;
  const max = Math.max(...buckets.map(total), 0);
  const [tip, setTip] = useState(null);
  if (!max) return <Empty>No incidents were created in this period.</Empty>;
  const label = (b) => (step === 1 ? day(b.start) : `Week of ${day(b.start)}`);
  const text = (b) => `${label(b)}: ${total(b)} incident${total(b) === 1 ? "" : "s"} (${b.critical} critical, ${b.high} high, ${b.medium} medium)`;
  const cur = tip || buckets[buckets.length - 1];
  return (
    <>
      <div className="legend">{SERIES.map(([k, l]) => <span key={k}><i className={`sw sw-${k}`} />{l}</span>)}</div>
      <div className="bars sbars" role="img" aria-label="New incidents over time by severity">
        {buckets.map((b) => (
          <div key={b.start} className="scol" tabIndex={0} aria-label={text(b)} onMouseEnter={() => setTip(b)} onFocus={() => setTip(b)} onMouseLeave={() => setTip(null)} onBlur={() => setTip(null)}>
            {SERIES.map(([k]) => b[k] > 0 && <div key={k} className={`sseg sw-${k}`} style={{ height: `${(100 * b[k]) / max}%` }} />)}
          </div>
        ))}
      </div>
      <div className="bars-x"><span>{label(buckets[0])}</span><span>{label(buckets[buckets.length - 1])}</span></div>
      <div className="bar-tip">{text(cur)}</div>
    </>
  );
}

function Bars({ rows, empty }) {
  const max = Math.max(...rows.map((r) => r.n), 0);
  if (!max) return <Empty>{empty}</Empty>;
  return rows.map((r) => (
    <div className="featbar" key={r.label}>
      <span>{r.label}</span><div className="track"><div className="fill" style={{ width: `${(100 * r.n) / max}%` }} /></div><span className="v">{r.n}</span>
    </div>
  ));
}

function Targets({ targets, onSaved }) {
  const [f, setF] = useState(targets);
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setF(targets); }, [JSON.stringify(targets)]); // eslint-disable-line react-hooks/exhaustive-deps
  const save = async (body, ok) => {
    setBusy(true); setMsg(null);
    try { setF(await api("/api/risk/targets", { method: "PUT", body })); setMsg({ ok }); onSaved(); } catch (e) { setMsg({ error: e.message }); } finally { setBusy(false); }
  };
  return (
    <Card title="Targets (admin)" className="mt">
      <p className="muted" style={{ marginTop: 0 }}>These are starting values, not your organisation's policy. Set them to your agreed risk appetite. An indicator is "Within target" up to the target, "Needs a look" up to 25% over, and "Outside target" beyond that. Counts with a target of 0 are outside target at the first one.</p>
      {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
      {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
      <form onSubmit={(e) => { e.preventDefault(); save(Object.fromEntries(TARGET_FIELDS.map(([k]) => [k, Number(f[k])])), "Targets saved."); }}>
        <div className="form-grid">
          {TARGET_FIELDS.map(([k, l]) => <Field key={k} label={l}><input inputMode="decimal" required value={f[k] ?? ""} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></Field>)}
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <button className="btn primary" disabled={busy}>Save targets</button>
          <button type="button" className="btn" disabled={busy} onClick={() => save({ reset: true }, "Back to the starting targets.")}>Reset</button>
        </div>
      </form>
    </Card>
  );
}

export default function Risk({ user }) {
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const { data, error, loading, reload } = useLoad(() => api(`/api/risk/dashboard?days=${days}`), [days]);
  useInterval(() => reload(true), 30000);
  if (loading && !data) return <Spinner />;
  if (!data) return <ErrorBox error={error} onRetry={reload} />;
  const pdf = async () => {
    setBusy(true); setErr("");
    try { await download(`/api/risk/report.pdf?days=${days}`, "risk-summary.pdf"); } catch (e) { setErr(e.message); } finally { setBusy(false); }
  };
  const t = data.totals;
  const short = data.history_from && (Date.now() - new Date(data.history_from).getTime()) / 86400000 < data.days;
  return (
    <>
      <div className="page-h">
        <h1>Risk dashboard</h1><span className="sub">are we inside our targets, and which way are things moving?</span>
        <div className="row" style={{ marginLeft: "auto" }}>
          <select value={days} aria-label="Period" style={{ width: "auto" }} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option><option value={180}>Last 180 days</option>
          </select>
          <button className="btn" disabled={busy} onClick={pdf}>{busy ? "Preparing..." : "Download PDF summary"}</button>
        </div>
      </div>
      <ErrorBox error={error || err} onRetry={reload} />
      <div className={`hl-banner ${OVERALL[data.overall]}`} role="status">
        <div><b>Overall: {RAG[data.overall][0]}</b><div>{data.headline}.</div></div>
        <div style={{ marginLeft: "auto", textAlign: "right", fontSize: 12.5 }}>
          {t.new} new incident{t.new === 1 ? "" : "s"} in {data.days} days (previous period: {t.new_previous})<br />{t.resolved} resolved, {t.open} open now · updated {relTime(data.generated_at)}
        </div>
      </div>
      {(!data.history_from || short) && (
        <div className="alert alert-warn">{data.history_from ? `History only goes back to ${fmtTime(data.history_from)}, so trends and comparisons for this period are incomplete.` : "There is no incident history yet, so most indicators show no data."} History is lost if the database is wiped on a redeploy: see Health &gt; Storage.</div>
      )}

      <div className="kri-grid">
        {data.kris.map((k) => (
          <div key={k.id} className={`hl-check ${k.status === "breach" ? "fail" : k.status === "nodata" ? "off" : k.status}`}>
            <h3>{k.name}<span className={`badge ${STATUS[k.status][1]}`}>{STATUS[k.status][0]}</span></h3>
            <div className="kri-v">{show(k)}</div>
            <p>Target: {k.target}</p>
            {change(k) && <p>{change(k)}</p>}
            <p>{k.note}</p>
          </div>
        ))}
      </div>

      <Card title={`New incidents per ${data.trend.step_days === 1 ? "day" : "week"}`}><Trend trend={data.trend} /></Card>

      <Card title="Services" className="mt">
        {data.services.length === 0 ? <Empty>No service has an open incident or had one in this period.</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Service</th><th>Status</th><th>Why</th><th className="num">Open</th><th className="num">Critical</th><th className="num">High</th><th className="num">New in period</th><th>Oldest open</th></tr></thead>
            <tbody>{data.services.map((s) => (
              <tr key={s.service}>
                <td><b>{s.service}</b></td><td><span className={`badge ${RAG[s.rag][1]}`}>{RAG[s.rag][0]}</span></td><td>{s.why}</td>
                <td className="num">{s.open}</td><td className="num">{s.open_critical}</td><td className="num">{s.open_high}</td><td className="num">{s.new}</td>
                <td className="nowrap">{s.oldest_open ? relTime(s.oldest_open) : "-"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      <div className="two-col" style={{ marginTop: 14 }}>
        <Card title="Open incidents by age"><Bars rows={data.ageing} empty="No open incidents." /></Card>
        <Card title="Most common problem types"><Bars rows={data.categories.map((c) => ({ label: c.label, n: c.n }))} empty="No incidents in this period." /></Card>
      </div>

      <Card title="How to read this">
        <ul style={{ margin: 0, paddingLeft: 18 }}>
          <li>Critical means priority P1, or CRITICAL severity when the incident is not classified yet. High means P2 or HIGH.</li>
          <li>Time to first look runs from when the incident was created to when a person first opened or marked it seen. It is only recorded since the inbox was installed.</li>
          <li>A repeat is an incident for an error that already had an incident on the same service in the 30 days before.</li>
          <li>Trashed incidents are left out. Muted errors create no incident, so check the muted indicator.</li>
          <li>The figures cover only what LogFix collects. A system that sends no logs here shows no risk here.</li>
        </ul>
      </Card>
      {can(user, "admin") && <Targets targets={data.targets} onSaved={() => reload(true)} />}
    </>
  );
}
