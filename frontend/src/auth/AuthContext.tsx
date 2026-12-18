import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api, auth } from "../api/client";
import type { User } from "../api/types";

interface AuthState {
  user: User | null;
  token: string | null;
  loading: boolean;
  login: (email: string, password: string) => Promise<void>;
  /** Use a platform token issued by single sign-on (from the URL fragment after the provider redirect). */
  acceptToken: (token: string) => void;
  logout: () => void;
}

const Ctx = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(auth.token);
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState<boolean>(!!auth.token);

  const logout = useCallback(() => { auth.set(null); setToken(null); setUser(null); }, []);

  useEffect(() => { auth.onUnauthorized(logout); }, [logout]);

  useEffect(() => {
    if (!token) return;
    let cancelled = false;
    api.me()
      .then((u) => { if (!cancelled) setUser(u); })
      .catch(() => { if (!cancelled) logout(); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [token, logout]);

  const login = useCallback(async (email: string, password: string) => {
    const res = await api.login(email, password);
    auth.set(res.access_token);
    setLoading(true);
    setToken(res.access_token);
  }, []);

  const acceptToken = useCallback((t: string) => {
    auth.set(t);
    setLoading(true);
    setToken(t);
  }, []);

  const value = useMemo(
    () => ({ user, token, loading, login, acceptToken, logout }),
    [user, token, loading, login, acceptToken, logout],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth(): AuthState {
  const v = useContext(Ctx);
  if (!v) throw new Error("useAuth outside AuthProvider");
  return v;
}
