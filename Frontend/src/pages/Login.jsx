import { useState } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useAuth } from "../auth.jsx";
import { useEnvironment } from "../components/EnvBadge.jsx";

export default function Login() {
  const { username, login } = useAuth();
  const location = useLocation();
  const [form, setForm] = useState({ username: "", password: "" });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const env = useEnvironment().data;

  if (username) return <Navigate to={location.state?.from?.pathname ?? "/"} replace />;

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await login(form.username, form.password);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="login">
      <h1 className="brand brand--login">Plate check</h1>
      {env && (
        <p className={`envline envline--${env.env}`}>
          <strong>{env.env}</strong>{env.read_only ? " · read-only" : ""} · {env.database}
        </p>
      )}
      <p className="muted">Sign in with your Django account, created with <code>createsuperuser</code> or in the admin.</p>
      {error && <p className="error" role="alert">{error}</p>}
      <form onSubmit={submit} className="stack">
        <label htmlFor="username">Username</label>
        <input id="username" autoComplete="username" required autoFocus value={form.username}
               onChange={(e) => setForm({ ...form, username: e.target.value })} />
        <label htmlFor="password">Password</label>
        <input id="password" type="password" autoComplete="current-password" required value={form.password}
               onChange={(e) => setForm({ ...form, password: e.target.value })} />
        <button className="btn btn--primary" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      </form>
    </div>
  );
}
