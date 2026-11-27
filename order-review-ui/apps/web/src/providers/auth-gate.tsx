"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-07-06
 */

/**
 * 登录闸门：包在 StreamSession 外面。
 *
 * 决策顺序：
 *   1. `GET /auth/mode` 问后端要不要登录（local=false 直接放行，保持免登录演示）；
 *   2. 要登录时，拿本地缓存的令牌调 `/auth/me` 校验——有效就进，无效弹登录页；
 *   3. 登录成功把 token+user 写进 localStorage（键复用 SDK 的 `lg:chat:apiKey`）。
 *
 * mode 接口拉不到时**放行**而不是拦死：后端没起或旧版本没有 /auth 时，
 * 界面行为与接入鉴权之前完全一致，不因为闸门自己坏掉而堵死整页。
 */

import { useCallback, useEffect, useState } from "react";
import { LoaderCircle } from "lucide-react";

import { LoginScreen } from "@/components/thread/auth/login-screen";
import { getToken, getUser, type AuthUser } from "@/lib/auth";

type Phase = "checking" | "login" | "ready";

export function AuthGate({
  apiUrl,
  children,
}: {
  apiUrl: string;
  children: React.ReactNode;
}) {
  const [phase, setPhase] = useState<Phase>("checking");

  const check = useCallback(async () => {
    const base = apiUrl.replace(/\/+$/, "");
    try {
      const res = await fetch(`${base}/auth/mode`);
      const data = await res.json();
      if (!data?.ok || !data?.login_required) {
        setPhase("ready");
        return;
      }
    } catch {
      setPhase("ready");                       // 后端没起/旧版本：不因闸门堵死整页
      return;
    }
    const token = getToken();
    if (!token || !getUser()) {
      setPhase("login");
      return;
    }
    try {
      const res = await fetch(`${base}/auth/me`, {
        headers: { "X-Api-Key": token },
      });
      setPhase(res.ok ? "ready" : "login");
    } catch {
      setPhase("login");
    }
  }, [apiUrl]);

  useEffect(() => {
    void check();
  }, [check]);

  if (phase === "checking") {
    return (
      <div className="flex min-h-screen w-full items-center justify-center bg-[#F4F8FD]">
        <LoaderCircle className="size-6 animate-spin text-[#1A73E8]" />
      </div>
    );
  }

  if (phase === "login") {
    return (
      <LoginScreen
        apiUrl={apiUrl}
        onSuccess={(_user: AuthUser) => setPhase("ready")}
      />
    );
  }

  return <>{children}</>;
}
