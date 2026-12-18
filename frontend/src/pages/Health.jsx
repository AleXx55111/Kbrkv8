import { api } from "../api.js";
import { Card, CloudBadge, Empty, ErrorBox, fmtTime, relTime, Spinner, useInterval, useLoad } from "../ui.jsx";

const WORD = { ok: "OK", warn: "Check", fail: "Failing", off: "Off" };
const CLS = { ok: "ok", warn: "warn", fail: "bad", off: "" };
const HEAD = {
  ok: ["Everything is working", "No check needs attention."],
  warn: ["Needs attention", "Nothing is down, but at least one check should be looked at."],
  fail: ["Something is failing", "At least one part of the system is not working."],
};

function uptime(s) {
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}
const every = (s) => (!s ? "Manual" : s < 60 ? `Every ${s}s` : s < 3600 ? `Every ${Math.round(s / 60)} min` : `Every ${Math.round(s / 3600)} h`);

export default function Health() {
  const { data, error, loading, reload } = useLoad(() => api("/api/system/health"));
  useInterval(() => reload(true), 15000);
  if (loading && !data) return <Spinner />;
  if (!data) return <ErrorBox error={error} onRetry={reload} />;
  const by = Object.fromEntries(data.checks.map((c) => [c.id, c]));
  const [h, sub] = HEAD[data.status] || HEAD.warn;
  const model = by.model || {}, agents = by.agents || {}, st = by.storage || {};
  return (
    <>
      <div className="page-h"><h1>Health</h1><span className="sub">is every part of LogFix working right now?</span></div>
      <ErrorBox error={error} onRetry={reload} />
      <div className={`hl-banner ${data.status}`} role="status">
        <div><b>{h}</b><div>{sub}</div></div>
        <div style={{ marginLeft: "auto", textAlign: "right", fontSize: 12.5 }}>
          Checked {relTime(data.checked_at)} (refreshes every 15s)<br />Version {data.app.version}, running for {uptime(data.app.uptime_seconds)}
        </div>
      </div>
      <div className="hl-grid">
        {data.checks.map((c) => (
          <div key={c.id} className={`hl-check ${c.status}`}>
            <h3>{c.name}<span className={`badge ${CLS[c.status]}`}>{WORD[c.status]}</span></h3>
            <p>{c.detail}</p>
          </div>
        ))}
      </div>

      <Card title="Log sources">
        {data.sources.length === 0 ? <Empty>No log sources yet. Add one on the Log sources page.</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Source</th><th>Cloud</th><th>State</th><th>Schedule</th><th>Last collected</th><th className="num">Logs in 24h</th><th>Detail</th></tr></thead>
            <tbody>{data.sources.map((s) => (
              <tr key={s.id}>
                <td><a href="#/sources">{s.name}</a></td><td><CloudBadge cloud={s.cloud} /></td>
                <td><span className={`badge ${CLS[s.status]}`}>{WORD[s.status]}</span></td>
                <td className="nowrap">{every(s.interval_seconds)}</td><td className="nowrap">{relTime(s.last_collected_at)}</td>
                <td className="num">{s.logs_24h}</td><td>{s.detail}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>

      <div className="two-col" style={{ marginTop: 14 }}>
        <Card title="AI model">
          <dl className="kv">
            <dt>Provider</dt><dd>{model.provider || "-"}</dd>
            <dt>Model</dt><dd style={{ wordBreak: "break-all" }}>{model.model || "-"}</dd>
            <dt>Calls in 24h</dt><dd>{model.calls_24h ?? 0} ({model.failed_24h ?? 0} failed)</dd>
            <dt>Last success</dt><dd>{model.last_ok ? `${fmtTime(model.last_ok)} (${relTime(model.last_ok)})` : "none in the last 24 hours"}</dd>
            <dt>Last failure</dt><dd>{model.last_error ? `${model.last_error.error_kind || "failed"}, ${relTime(model.last_error.ts)}` : "none recorded"}</dd>
          </dl>
          <a href="#/usage">See token usage and cost</a>
        </Card>
        <Card title="Storage">
          <dl className="kv">
            <dt>Database size</dt><dd>{st.db_mb} MB</dd>
            <dt>Disk free</dt><dd>{st.free_mb} MB ({st.free_pct}%)</dd>
            <dt>Data folder</dt><dd style={{ wordBreak: "break-all" }}>{st.data_dir}</dd>
            <dt>Survives redeploy</dt><dd>{st.mounted_disk ? "Yes, it is on a mounted disk" : "Probably not: it is on the server's own disk"}</dd>
            <dt>Logs stored</dt><dd>{st.logs} (kept {st.retention_days} days{st.oldest_log ? `, oldest ${relTime(st.oldest_log)}` : ""})</dd>
          </dl>
        </Card>
      </div>

      <Card title="Agent failures in the last 24 hours">
        {!agents.failed_by_agent?.length ? <Empty>No agent failed in the last 24 hours ({agents.runs_24h ?? 0} pipeline runs).</Empty> : (
          <div className="tbl-wrap"><table className="tbl">
            <thead><tr><th>Agent</th><th className="num">Failures</th><th>Most recent</th><th>Error</th></tr></thead>
            <tbody>{agents.failed_by_agent.map((a) => (
              <tr key={a.agent}><td><a href="#/agents">{a.agent}</a></td><td className="num">{a.n}</td><td className="nowrap">{relTime(a.last)}</td><td className="msg">{a.error || "-"}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </Card>
    </>
  );
}
