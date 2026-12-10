"use client";

import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";
import type { AuthSession } from "./types";

const STORAGE_KEY = "chatbotify_auth_session";

export function getStoredSession(): AuthSession | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as AuthSession;
    if (!parsed?.access || !parsed?.user?.email) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function setStoredSession(session: AuthSession | null): void {
  if (typeof window === "undefined") {
    return;
  }
  if (!session) {
    window.localStorage.removeItem(STORAGE_KEY);
  } else {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
  }
  window.dispatchEvent(new Event("chatbotify-auth-changed"));
}

interface AuthContextValue {
  session: AuthSession | null;
  hydrated: boolean;
  setSession: (session: AuthSession | null) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue>({
  session: null,
  hydrated: false,
  setSession: () => {},
  logout: () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [session, setSessionState] = useState<AuthSession | null>(null);
  const [hydrated, setHydrated] = useState(false);

  useEffect(() => {
    setSessionState(getStoredSession());
    setHydrated(true);

    const sync = () => setSessionState(getStoredSession());
    window.addEventListener("storage", sync);
    window.addEventListener("chatbotify-auth-changed", sync);
    return () => {
      window.removeEventListener("storage", sync);
      window.removeEventListener("chatbotify-auth-changed", sync);
    };
  }, []);

  const setSession = useCallback((next: AuthSession | null) => {
    setStoredSession(next);
    setSessionState(next);
  }, []);

  const logout = useCallback(() => {
    setStoredSession(null);
    setSessionState(null);
  }, []);

  return (
    <AuthContext.Provider value={{ session, hydrated, setSession, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  return useContext(AuthContext);
}
