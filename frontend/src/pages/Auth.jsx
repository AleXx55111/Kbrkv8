import { useEffect, useState } from "react";
import { api, setToken } from "../api.js";
import { Field } from "../ui.jsx";

export function Login({ onLogin }) {
  const [username, setU] = useState("admin");
  const [password, setP] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [sso, setSso] = useState(null);
  const [showLocal, setShowLocal] = useState(false);

  useEffect(() => {
    api("/api/auth/sso/config").then(setSso).catch(() => setSso({ enabled: false, local_login: "on" }));
    // coming back from the identity provider: #/login?sso_code=... or #/login?sso_error=...
    const q = new URLSearchParams((window.location.hash.split("?")[1]) || "");
    const code = q.get("sso_code"), e = q.get("sso_error");
    if (code || e) window.history.replaceState(null, "", window.location.pathname + "#/overview");
    if (e) setErr(e);
    if (code) {
      setBusy(true);
      api("/api/auth/sso/exchange", { method: "POST", body: { code } })
        .then((r) => { setToken(r.token); onLogin(r.user); })
        .catch((e2) => setErr(e2.message))
        .finally(() => setBusy(false));
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      const r = await api("/api/auth/login", { method: "POST", body: { username, password } });
      setToken(r.token);
      onLogin(r.user);
    } catch (e2) {
      setErr(e2.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <form className="card stack" onSubmit={submit}>
        <div>
          <h1>LogFix AI</h1>
          <div className="muted">Sign in to the investigation console</div>
        </div>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        {sso?.enabled && (
          <>
            <a className="btn primary sso-btn" href="/api/auth/sso/start" aria-disabled={busy}>Sign in with {sso.name}</a>
            {sso.local_login !== "off" && !showLocal && (
              <button type="button" className="btn sm" style={{ alignSelf: "center" }} onClick={() => setShowLocal(true)}>
                {sso.local_login === "admin-only" ? "Emergency admin sign-in" : "Sign in with a LogFix password"}
              </button>
            )}
          </>
        )}
        {(!sso?.enabled || (showLocal && sso.local_login !== "off")) && (
          <>
            <Field label="Username">
              <input value={username} onChange={(e) => setU(e.target.value)} autoComplete="username" autoFocus required />
            </Field>
            <Field label="Password" hint="First run: the generated password is in data/initial_admin_password.txt on the server.">
              <input type="password" value={password} onChange={(e) => setP(e.target.value)} autoComplete="current-password" required />
            </Field>
            <button className="btn primary" disabled={busy}>{busy ? "Signing in..." : "Sign in"}</button>
          </>
        )}
      </form>
    </div>
  );
}

export function ChangePassword({ forced, onDone, onCancel, onLogout }) {
  const [old_password, setOld] = useState("");
  const [n1, setN1] = useState("");
  const [n2, setN2] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e) {
    e.preventDefault();
    setErr("");
    if (n1 !== n2) return setErr("New passwords do not match");
    setBusy(true);
    try {
      await api("/api/auth/change-password", { method: "POST", body: { old_password, new_password: n1 } });
      await onDone();
    } catch (e2) {
      setErr(e2.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="auth">
      <form className="card stack" onSubmit={submit}>
        <div>
          <h1>{forced ? "Set a new password" : "Change password"}</h1>
          {forced && <div className="muted">You must change the generated password before continuing.</div>}
        </div>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        <Field label="Current password">
          <input type="password" value={old_password} onChange={(e) => setOld(e.target.value)} autoComplete="current-password" autoFocus required />
        </Field>
        <Field label="New password" hint="At least 10 characters with upper case, lower case and a digit.">
          <input type="password" value={n1} onChange={(e) => setN1(e.target.value)} autoComplete="new-password" required />
        </Field>
        <Field label="Repeat new password">
          <input type="password" value={n2} onChange={(e) => setN2(e.target.value)} autoComplete="new-password" required />
        </Field>
        <div className="row">
          <button className="btn primary" disabled={busy}>{busy ? "Saving..." : "Save password"}</button>
          {!forced && <button type="button" className="btn" onClick={onCancel}>Cancel</button>}
          <button type="button" className="btn right" onClick={onLogout}>Sign out</button>
        </div>
      </form>
    </div>
  );
}

export function ProfileDialog({ user, onClose, onSaved }) {
  const [name, setName] = useState(user.display_name || "");
  const [email, setEmail] = useState(user.email || "");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function save(e) {
    e.preventDefault(); setErr(""); setBusy(true);
    try { onSaved(await api("/api/auth/me", { method: "PATCH", body: { display_name: name, email: email || null } })); }
    catch (e2) { setErr(e2.message); setBusy(false); }
  }
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <form className="modal" role="dialog" aria-modal="true" aria-labelledby="prof-t" onSubmit={save} onKeyDown={(e) => e.key === "Escape" && onClose()}>
        <h2 id="prof-t">Edit profile</h2>
        <p className="sub muted">How LogFix shows you. You still sign in as <b>{user.username}</b>.</p>
        {err && <div className="alert alert-err" role="alert">{err}</div>}
        <Field label="Display name"><input value={name} maxLength={80} required autoFocus onChange={(e) => setName(e.target.value)} placeholder="e.g. Rohit Krishnan" /></Field>
        <Field label="Email (optional)"><input type="email" value={email} maxLength={254} onChange={(e) => setEmail(e.target.value)} placeholder="name@example.com" /></Field>
        <div className="modal-foot"><button type="button" className="btn" onClick={onClose}>Cancel</button><button className="btn primary" disabled={busy}>{busy ? "Saving…" : "Save"}</button></div>
      </form>
    </div>
  );
}
