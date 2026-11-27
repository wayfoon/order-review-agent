/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-08-07
 */

/**
 * 前端身份：token 存取 + 带 X-Api-Key 的 fetch。
 *
 * token 存在 localStorage 的 `lg:chat:apiKey`——这是脚手架已有的键，
 * LangGraph SDK 的 Client 传 apiKey 时会自动带 `X-Api-Key` 头，
 * 复用它意味着 SDK 路由（会话列表/发消息/审批 Respond）不用改一行代码。
 * 我们自己写的 fetch（上传、材料面板、账号管理）统一走 authFetch。
 */

import { getApiKey } from "@/lib/api-key";

export type AuthUser = {
  user_id: string;
  name: string;
  role: "admin" | "reviewer";
  disabled?: boolean;
};

const USER_KEY = "fw:auth:user";

export function getToken(): string {
  return getApiKey() ?? "";
}

export function getUser(): AuthUser | null {
  try {
    if (typeof window === "undefined") return null;
    const raw = window.localStorage.getItem(USER_KEY);
    if (!raw) return null;
    const user = JSON.parse(raw) as AuthUser;
    return user?.user_id ? user : null;
  } catch {
    return null;
  }
}

/** 登录/登出后广播一次，让 StreamProvider 这类「挂载时读一次」的组件跟着刷新。 */
export const AUTH_CHANGED_EVENT = "fw:auth-changed";

export function saveAuth(token: string, user: AuthUser): void {
  window.localStorage.setItem("lg:chat:apiKey", token);
  window.localStorage.setItem(USER_KEY, JSON.stringify(user));
  window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
}

export function clearAuth(): void {
  window.localStorage.removeItem("lg:chat:apiKey");
  window.localStorage.removeItem(USER_KEY);
  window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
}

/**
 * 带身份头的 fetch。失败时不自动弹窗——调用方各自决定怎么提示；
 * 401 由登录闸门统一处理（清身份回登录页）。
 */
export async function authFetch(
  input: string,
  init?: RequestInit,
): Promise<Response> {
  const token = getToken();
  const headers = new Headers(init?.headers);
  if (token) headers.set("X-Api-Key", token);
  return fetch(input, { ...init, headers });
}
