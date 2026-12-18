import { useEffect, useState } from "react";
import { api } from "../api.js";
import { can, Card, Empty, ErrorBox, Field, fmtTime, Spinner, useInterval, useLoad } from "../ui.jsx";

const money = (v) => (v == null ? "-" : v > 0 && v < 0.01 ? `$${v.toFixed(4)}` : `$${v.toFixed(2)}`);
const num = (v) => (v >= 1e6 ? `${(v / 1e6).toFixed(2)}M` : v >= 1e4 ? `${(v / 1e3).toFixed(1)}K` : String(v || 0));
const tokens = (r) => r.input_tokens + r.output_tokens;
const shortDay = (d) => new Date(d + "T00:00:00Z").toLocaleDateString([], { month: "short", day: "numeric", timeZone: "UTC" });

function DayBars({ days, metric }) {
  const val = (d) => (metric === "cost" ? d.cost : tokens(d));
  const fmt = (d) => (metric === "cost" ? money(d.cost) : `${num(tokens(d))} tokens`);
  const max = Math.max(...days.map(val), 0);
  const [tip, setTip] = useState(null);
  const show = tip || days[days.length - 1];
  if (!max) return <Empty>No model calls in this period yet. Usage appears here after the first AI analysis or chat.</Empty>;
  return (
    <>
      <div className="bars" role="img" aria-label={`${metric === "cost" ? "Estimated cost" : "Tokens"} per day`}>
        {days.map((d) => (
          <div key={d.day} tabIndex={0} className={`bar ${val(d) ? "" : "zero"}`} style={{ height: `${Math.max(1, (100 * val(d)) / max)}%` }}
            aria-label={`${shortDay(d.day)}: ${fmt(d)}, ${d.calls} calls`} onMouseEnter={() => setTip(d)} onFocus={() => setTip(d)} onMouseLeave={() => setTip(null)} onBlur={() => setTip(null)} />
        ))}
      </div>
      <div className="bars-x"><span>{shortDay(days[0].day)}</span><span>{shortDay(days[days.length - 1].day)}</span></div>
      <div className="bar-tip"><b>{shortDay(show.day)}</b>: {fmt(show)}, {show.calls} call{show.calls === 1 ? "" : "s"}{show.failed ? `, ${show.failed} failed` : ""}</div>
    </>
  );
}

function Prices({ data, onSaved }) {
  const [rows, setRows] = useState(data.prices);
  const [budget, setBudget] = useState(String(data.budget.daily_usd || ""));
  const [msg, setMsg] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { setRows(data.prices); }, [data.custom_prices]); // eslint-disable-line react-hooks/exhaustive-deps
  const edit = (i, k) => (e) => setRows(rows.map((r, j) => (j === i ? { ...r, [k]: e.target.value } : r)));
  const save = async (body, ok) => {
    setBusy(true); setMsg(null);
    try { const r = await api("/api/system/usage/settings", { method: "PUT", body }); setRows(r.prices); setMsg({ ok }); onSaved(); } catch (e) { setMsg({ error: e.message }); } finally { setBusy(false); }
  };
  return (
    <Card title="Prices and budget (admin)">
      <p className="muted" style={{ marginTop: 0 }}>Prices are in US dollars per 1 million tokens. The starting values are a guide only: check them against your AWS or Azure price page. A row applies when its text appears in the model name; the longest match wins.</p>
      {msg?.error && <div className="alert alert-err" role="alert">{msg.error}</div>}
      {msg?.ok && <div className="alert alert-ok" role="status">{msg.ok}</div>}
      <div className="price-row muted" style={{ fontSize: 12 }}><span>Model name contains</span><span>Input $ / 1M</span><span>Output $ / 1M</span><span /></div>
      {rows.map((r, i) => (
        <div className="price-row" key={i}>
          <input value={r.match} aria-label="Model name contains" onChange={edit(i, "match")} />
          <input value={r.input} inputMode="decimal" aria-label="Input price" onChange={edit(i, "input")} />
          <input value={r.output} inputMode="decimal" aria-label="Output price" onChange={edit(i, "output")} />
          <button className="btn sm danger" onClick={() => setRows(rows.filter((_, j) => j !== i))}>Remove</button>
        </div>
      ))}
      <div className="row" style={{ margin: "8px 0 16px" }}>
        <button className="btn sm" onClick={() => setRows([...rows, { match: "", input: 0, output: 0 }])}>Add a price row</button>
        <button className="btn sm primary" disabled={busy} onClick={() => save({ prices: rows }, "Prices saved. Past usage is re-priced with them.")}>Save prices</button>
        {data.custom_prices && <button className="btn sm" disabled={busy} onClick={() => save({ reset_prices: true }, "Back to the starting prices.")}>Reset to starting prices</button>}
      </div>
      <div className="row" style={{ alignItems: "flex-end" }}>
        <Field label="Daily budget in US dollars (0 = none)" hint="Health shows a warning at 80% and an alert at 100%. It does not stop the AI."><input value={budget} inputMode="decimal" onChange={(e) => setBudget(e.target.value)} placeholder="0" /></Field>
        <button className="btn" disabled={busy || isNaN(Number(budget || 0))} onClick={() => save({ daily_budget_usd: Number(budget || 0) }, "Budget saved.")}>Save budget</button>
      </div>
    </Card>
  );
}

export default function Usage({ user }) {
  const [days, setDays] = useState(30);
  const [metric, setMetric] = useState("cost");
  const { data, error, loading, reload } = useLoad(() => api(`/api/system/usage?days=${days}`), [days]);
  useInterval(() => reload(true), 30000);
  if (loading && !data) return <Spinner />;
  if (!data) return <ErrorBox error={error} onRetry={reload} />;
  const t = data.total;
  const maxF = Math.max(...data.by_feature.map((f) => (metric === "cost" ? f.cost : tokens(f))), 0);
  return (
    <>
      <div className="page-h">
        <h1>Usage and cost</h1><span className="sub">AI model calls, tokens and estimated spend</span>
        <select value={days} aria-label="Period" style={{ marginLeft: "auto", width: "auto" }} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option><option value={90}>Last 90 days</option>
        </select>
      </div>
      <ErrorBox error={error} onRetry={reload} />
      {t.unpriced_calls > 0 && <div className="alert alert-warn">{t.unpriced_calls} call(s) used a model with no price set, so they count as $0. {can(user, "admin") ? "Add a price row for that model below." : "Ask an admin to add its price."}</div>}
      <div className="statrow">
        <div className="stat"><b>{money(data.today.cost)}</b><span>Today{data.budget.daily_usd ? ` of ${money(data.budget.daily_usd)} budget (${data.budget.used_pct}%)` : ""}</span></div>
        <div className="stat"><b>{money(data.last7.cost)}</b><span>Last 7 days</span></div>
        <div className="stat"><b>{money(t.cost)}</b><span>Last {data.days} days</span></div>
        <div className={`stat ${t.failed ? "warn" : ""}`}><b>{t.calls}</b><span>Model calls ({t.failed} failed)</span></div>
        <div className="stat"><b>{num(t.input_tokens)}</b><span>Input tokens</span></div>
        <div className="stat"><b>{num(t.output_tokens)}</b><span>Output tokens</span></div>
        <div className="stat"><b>{money(data.avg_cost_per_incident)}</b><span>Average per incident</span></div>
      </div>

      <Card title={metric === "cost" ? "Estimated cost per day" : "Tokens per day"} actions={
        <div className="row" role="group" aria-label="Chart shows">
          <button className={`btn sm ${metric === "cost" ? "primary" : ""}`} aria-pressed={metric === "cost"} onClick={() => setMetric("cost")}>Cost</button>
          <button className={`btn sm ${metric === "tokens" ? "primary" : ""}`} aria-pressed={metric === "tokens"} onClick={() => setMetric("tokens")}>Tokens</button>
        </div>}>
        <DayBars days={data.by_day} metric={metric} />
      </Card>

      <div className="two-col" style={{ marginTop: 14 }}>
        <Card title="By feature">
          {data.by_feature.length === 0 ? <Empty>No usage yet.</Empty> : data.by_feature.map((f) => (
            <div className="featbar" key={f.tag}>
              <span>{f.name}</span>
              <div className="track"><div className="fill" style={{ width: `${maxF ? (100 * (metric === "cost" ? f.cost : tokens(f))) / maxF : 0}%` }} /></div>
              <span className="v">{metric === "cost" ? money(f.cost) : num(tokens(f))} · {f.calls} calls</span>
            </div>
          ))}
        </Card>
        <Card title="By model">
          {data.by_model.length === 0 ? <Empty>No usage yet.</Empty> : (
            <div className="tbl-wrap"><table className="tbl">
              <thead><tr><th>Model</th><th className="num">Calls</th><th className="num">In</th><th className="num">Out</th><th className="num">Cost</th></tr></thead>
              <tbody>{data.by_model.map((m) => (
                <tr key={m.model}><td style={{ wordBreak: "break-all" }}>{m.model}{!m.price && <div><span className="badge warn">no price set</span></div>}</td>
                  <td className="num">{m.calls}</td><td className="num">{num(m.input_tokens)}</td><td className="num">{num(m.output_tokens)}</td><td className="num">{m.price ? money(m.cost) : "-"}</td></tr>
              ))}</tbody>
            </table></div>
          )}
        </Card>
      </div>

      <Card title="Most expensive incidents">
        {data.top_incidents.length === 0 ? <Empty>No incident has used the AI model in this period.</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Incident</th><th className="num">Calls</th><th className="num">Tokens</th><th className="num">Cost</th></tr></thead>
            <tbody>{data.top_incidents.map((i) => (
              <tr key={i.incident_id}><td><a href={`#/incidents/${i.incident_id}`}>#{i.incident_id}</a> {i.title}</td><td className="num">{i.calls}</td><td className="num">{num(tokens(i))}</td><td className="num">{money(i.cost)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      <Card title="Latest model calls" className="mt">
        {data.recent.length === 0 ? <Empty>No model calls recorded yet.</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Time</th><th>Feature</th><th>Model</th><th className="num">In</th><th className="num">Out</th><th className="num">Seconds</th><th>Result</th></tr></thead>
            <tbody>{data.recent.map((r) => (
              <tr key={r.id}><td className="nowrap">{fmtTime(r.ts)}</td><td>{r.tag}{r.incident_id ? <> · <a href={`#/incidents/${r.incident_id}`}>#{r.incident_id}</a></> : null}</td>
                <td style={{ wordBreak: "break-all" }}>{r.model}</td><td className="num">{r.input_tokens}</td><td className="num">{r.output_tokens}</td><td className="num">{((r.ms || 0) / 1000).toFixed(1)}</td>
                <td><span className={`badge ${r.ok ? "ok" : "bad"}`}>{r.ok ? "ok" : r.error_kind || "failed"}</span></td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
      <p className="muted" style={{ fontSize: 12.5 }}>Cost is an estimate: recorded tokens multiplied by the price table. Your cloud invoice is the real figure. Days are counted in UTC. Usage is recorded from the day this version was installed.</p>
      {can(user, "admin") && <Prices data={data} onSaved={() => reload(true)} />}
    </>
  );
}
