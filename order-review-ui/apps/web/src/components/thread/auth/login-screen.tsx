"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-07-01
 */

/**
 * 登录页：strict 模式下没有有效令牌时的全屏闸门。
 *
 * 为什么不做成弹窗：没有身份时整页业务都不可用（会话列表 401、发消息 401），
 * 弹窗底下是一屏报错没有意义，不如直接给一张干净的登录卡。
 * local（免登录）模式下这个组件根本不会被挂载。
 */

import { useState, FormEvent } from "react";
import { LoaderCircle, LogIn, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PasswordInput } from "@/components/ui/password-input";
import { LangGraphLogoSVG } from "@/components/icons/langgraph";
import { saveAuth, type AuthUser } from "@/lib/auth";

export function LoginScreen({
  apiUrl,
  onSuccess,
}: {
  apiUrl: string;
  onSuccess: (user: AuthUser) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const submit = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const form = e.currentTarget;
    const token = (new FormData(form).get("token") as string || "").trim();
    if (!token) {
      setErr("请输入访问令牌");
      return;
    }
    setBusy(true);
    setErr("");
    try {
      const res = await fetch(`${apiUrl.replace(/\/+$/, "")}/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      const data = await res.json();
      if (!res.ok || !data?.ok) {
        setErr(data?.error || `登录失败（${res.status}）`);
        return;
      }
      saveAuth(token, data.user as AuthUser);
      onSuccess(data.user as AuthUser);
    } catch {
      setErr("无法连接后端，请确认服务已启动");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex min-h-screen w-full items-center justify-center bg-[#F4F8FD] p-4">
      <div className="w-full max-w-sm overflow-hidden rounded-xl border border-[#DADCE0] bg-white">
        <div className="h-1 bg-[#2568FF]" />
        <form onSubmit={submit} className="flex flex-col gap-4 p-6">
          <div className="flex items-center gap-2">
            <LangGraphLogoSVG width={28} height={28} />
            <h1 className="text-lg font-semibold tracking-tight text-[#1A1A1A]">
              锋卫审单Agent
            </h1>
          </div>
          <p className="text-sm leading-5 text-[#5F6368]">
            请输入管理员发放的访问令牌登录。
          </p>

          <div className="flex flex-col gap-1.5">
            <Label htmlFor="token" className="text-[#353841]">
              访问令牌
            </Label>
            <PasswordInput
              id="token"
              name="token"
              autoFocus
              required
              placeholder="Bearer 令牌"
              className="border-[#DADCE0] bg-white"
            />
          </div>

          {err && (
            <p className="rounded-md bg-[#FCE8E6] px-2.5 py-1.5 text-xs text-[#DC3535]">
              {err}
            </p>
          )}

          <Button
            type="submit"
            disabled={busy}
            className="w-full bg-[#1A73E8] text-white hover:bg-[#1452CC]"
          >
            {busy ? (
              <LoaderCircle className="size-4 animate-spin" />
            ) : (
              <LogIn className="size-4" />
            )}
            登录
          </Button>

          <p className="flex items-center gap-1.5 text-[11px] leading-4 text-[#9AA0A6]">
            <ShieldCheck className="size-3.5 shrink-0" />
            会话按账号隔离，审批留痕记录真实操作人。
          </p>
        </form>
      </div>
    </div>
  );
}
