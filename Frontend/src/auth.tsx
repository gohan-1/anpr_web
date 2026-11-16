import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { Navigate, useLocation } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { api, getToken, setToken } from "./api.js";

type LoginResponse = { token: string; username: string };
type MeResponse = { username: string };

type AuthContextValue = {
  username: string | null;
  checking: boolean;
  login: (user: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [username, setUsername] = useState<string | null>(null);
  const [checking, setChecking] = useState(Boolean(getToken()));
  const queryClient = useQueryClient();

  // If a token was saved from last time, ask Django who it belongs to.
  useEffect(() => {
    if (!getToken()) return;
    api<MeResponse>("/auth/me/")
      .then((me) => setUsername(me.username))
      .catch(() => setToken(null))
      .finally(() => setChecking(false));
  }, []);

  // api.js fires this when Django says the token is no longer valid.
  useEffect(() => {
    const onExpired = () => setUsername(null);
    window.addEventListener("auth:expired", onExpired);
    return () => window.removeEventListener("auth:expired", onExpired);
  }, []);

  const login = useCallback(async (user: string, password: string) => {
    const data = await api<LoginResponse>("/auth/login/", { method: "POST", body: { username: user, password } });
    setToken(data.token);
    setUsername(data.username);
  }, []);

  const logout = useCallback(async () => {
    try { await api("/auth/logout/", { method: "POST" }); } catch { /* token may already be gone */ }
    setToken(null);
    setUsername(null);
    queryClient.clear(); // forget cached data from this user
  }, [queryClient]);

  return (
    <AuthContext.Provider value={{ username, checking, login, logout }}>{children}</AuthContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}

// Wrap pages that need a logged-in user.
export function RequireAuth({ children }: { children: ReactNode }) {
  const { username, checking } = useAuth();
  const location = useLocation();
  if (checking) return <p className="page muted">Loading…</p>;
  if (!username) return <Navigate to="/login" replace state={{ from: location }} />;
  return children;
}
