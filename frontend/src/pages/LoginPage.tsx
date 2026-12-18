import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Navigate } from "react-router-dom";
import { api, ApiError } from "../api/client";
import { useAuth } from "../auth/AuthContext";

export function LoginPage() {
  const { login, acceptToken, user } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  // Back from the identity provider: the token (or an error) arrives in the URL fragment, never in the query.
  const [returned] = useState(() => {
    const params = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    return { token: params.get("sso_token"), error: params.get("sso_error") };
  });
  const [error, setError] = useState<string | null>(returned.error);
  const [busy, setBusy] = useState(false);
  const sso = useQuery({ queryKey: ["sso-config"], queryFn: api.ssoConfig, retry: false });

  useEffect(() => {
    if (returned.token || returned.error) window.history.replaceState(null, "", window.location.pathname);
    if (returned.token) acceptToken(returned.token);
  }, [returned, acceptToken]);

  if (user) return <Navigate to="/" replace />;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true); setError(null);
    try { await login(email, password); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Sign-in failed"); }
    finally { setBusy(false); }
  };

  return (
    <div className="login">
      <form onSubmit={submit} className="card">
        <h1>AI Engineering Command Center</h1>
        <label>Email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus /></label>
        <label>Password<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {error && <p role="alert" className="error">{error}</p>}
        <button type="submit" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        {sso.data?.enabled && (
          <a className="button secondary sso" href="/api/v1/auth/oidc/login">Sign in with {sso.data.provider}</a>
        )}
      </form>
    </div>
  );
}
