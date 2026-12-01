import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ApiError, api, setCsrfToken } from "./api";
import type { AuthUser } from "./types";

type AuthContextValue = {
  user: AuthUser | null;
  loading: boolean;
  error: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  changePassword: (currentPassword: string, newPassword: string) => Promise<void>;
  refresh: () => Promise<void>;
  retry: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [user, setUser] = useState<AuthUser | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const clear = useCallback(() => {
    setUser(null);
    setCsrfToken("");
    setError(null);
    queryClient.clear();
  }, [queryClient]);

  const refresh = useCallback(async () => {
    try {
      const result = await api.me();
      if (result.user) {
        setUser(result.user);
        setCsrfToken(result.csrf_token);
        setError(null);
      } else {
        clear();
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        clear();
        return;
      }
      setError(err instanceof Error ? err.message : "无法连接服务");
      throw err;
    }
  }, [clear]);

  const retry = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      await refresh();
    } catch {
      // refresh 已写入错误状态
    } finally {
      setLoading(false);
    }
  }, [refresh]);

  useEffect(() => {
    let active = true;
    api
      .me()
      .then((result) => {
        if (!active) return;
        if (result.user) {
          setUser(result.user);
          setCsrfToken(result.csrf_token);
        } else {
          clear();
        }
      })
      .catch((err) => {
        if (!active) return;
        if (err instanceof ApiError && err.status === 401) {
          clear();
        } else {
          setError(err instanceof Error ? err.message : "无法连接服务");
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    const onUnauthorized = () => {
      if (active) clear();
    };
    window.addEventListener("codata:unauthorized", onUnauthorized);
    return () => {
      active = false;
      window.removeEventListener("codata:unauthorized", onUnauthorized);
    };
  }, [clear]);

  const login = useCallback(
    async (username: string, password: string) => {
      const result = await api.login(username, password);
      if (!result.user) throw new Error("登录失败");
      queryClient.clear();
      setUser(result.user);
      setCsrfToken(result.csrf_token);
      setError(null);
    },
    [queryClient],
  );

  const logout = useCallback(async () => {
    try {
      await api.logout();
    } finally {
      clear();
    }
  }, [clear]);

  const changePassword = useCallback(
    async (currentPassword: string, newPassword: string) => {
      await api.changePassword(currentPassword, newPassword);
      await refresh();
    },
    [refresh],
  );

  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      loading,
      error,
      login,
      logout,
      changePassword,
      refresh,
      retry,
    }),
    [user, loading, error, login, logout, changePassword, refresh, retry],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) {
    throw new Error("useAuth must be used inside AuthProvider");
  }
  return value;
}
