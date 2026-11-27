"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-07-02
 */

/**
 * 账号管理面板（仅 admin 可见）：建号 / 停用启用 / 重置口令。
 *
 * 两条铁律在这份代码里落成行为：
 *   1. 明文口令只在服务端生成后的**当次响应**里出现一次，界面高亮展示并给复制
 *      按钮，此后任何接口都不再回传（库里只存 sha256）。
 *   2. 重置口令 = 立刻发新令牌，旧令牌当场作废（sha256 被覆盖）。
 */

import { useCallback, useEffect, useState } from "react";
import {
  Copy,
  LoaderCircle,
  Plus,
  RefreshCw,
  ShieldCheck,
  UserRoundCheck,
  UserRoundX,
} from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { authFetch, type AuthUser } from "@/lib/auth";
import { cn } from "@/lib/utils";

type UserRow = AuthUser & { disabled: boolean };

const ROLE_LABELS: Record<string, string> = {
  admin: "管理员",
  reviewer: "审单员",
};

export function AdminUsersSheet({
  apiUrl,
  open,
  onOpenChange,
}: {
  apiUrl: string;
  open: boolean;
  onOpenChange: (v: boolean) => void;
}) {
  const base = apiUrl.replace(/\/+$/, "");
  const [items, setItems] = useState<UserRow[]>([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  // 明文口令只在这里展示一次；切走面板就丢（要求管理员当场转交）
  const [freshToken, setFreshToken] = useState<{ user: string; token: string } | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr("");
    try {
      const res = await authFetch(`${base}/auth/users`);
      const data = await res.json();
      if (!res.ok || !data?.ok) {
        setErr(data?.error || `加载失败（${res.status}）`);
        return;
      }
      setItems(data.items ?? []);
    } catch {
      setErr("网络错误");
    } finally {
      setLoading(false);
    }
  }, [base]);

  useEffect(() => {
    if (open) void load();
  }, [open, load]);

  const createUser = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const fd = new FormData(e.currentTarget);
    setErr("");
    try {
      const res = await authFetch(`${base}/auth/users/create`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: (fd.get("user_id") as string || "").trim(),
          name: (fd.get("name") as string || "").trim(),
          role: (fd.get("role") as string) || "reviewer",
          token: (fd.get("token") as string || "").trim() || undefined,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data?.ok) {
        setErr(data?.error || `建号失败（${res.status}）`);
        return;
      }
      setFreshToken({ user: data.user.name || data.user.user_id, token: data.token });
      (e.target as HTMLFormElement).reset();
      await load();
    } catch {
      setErr("网络错误");
    }
  };

  const patchUser = async (
    user: UserRow,
    body: Record<string, unknown>,
    doneMsg: string,
  ) => {
    setErr("");
    try {
      const res = await authFetch(`${base}/auth/users/${encodeURIComponent(user.user_id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json();
      if (!res.ok || !data?.ok) {
        setErr(data?.error || `操作失败（${res.status}）`);
        return;
      }
      if (data.token) {
        setFreshToken({ user: user.name || user.user_id, token: data.token });
      }
      toast.success(doneMsg);
      await load();
    } catch {
      setErr("网络错误");
    }
  };

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="flex w-[480px] flex-col gap-0 overflow-y-auto p-0 sm:max-w-[480px]">
        <div className="h-1 shrink-0 bg-[#2568FF]" />
        <SheetHeader className="gap-1 border-b border-[#E8EAED] p-4">
          <SheetTitle className="flex items-center gap-2 text-[#1A1A1A]">
            <ShieldCheck className="size-4 text-[#1A73E8]" />
            账号管理
          </SheetTitle>
          <SheetDescription className="text-xs text-[#5F6368]">
            建号后把令牌发给本人；停用立即生效，重置口令会使旧令牌作废。
          </SheetDescription>
        </SheetHeader>

        <div className="flex flex-col gap-3 p-4">
          {freshToken && (
            <div className="rounded-md border border-[#E8A33D] bg-[#FEF3E0] p-3">
              <p className="text-xs font-medium text-[#E87400]">
                {freshToken.user} 的新令牌（只显示这一次，请立即复制转交）：
              </p>
              <div className="mt-1.5 flex items-center gap-2">
                <code className="min-w-0 flex-1 truncate rounded bg-white px-2 py-1 text-xs text-[#353841]">
                  {freshToken.token}
                </code>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 shrink-0 gap-1 border-[#DADCE0] text-xs"
                  onClick={() => {
                    void navigator.clipboard.writeText(freshToken.token);
                    toast.success("已复制");
                  }}
                >
                  <Copy className="size-3" />
                  复制
                </Button>
              </div>
            </div>
          )}

          {/* 建号 */}
          <form
            onSubmit={createUser}
            className="flex flex-col gap-2 rounded-lg border border-[#DADCE0] bg-[#F4F8FD] p-3"
          >
            <p className="flex items-center gap-1.5 text-xs font-medium text-[#353841]">
              <Plus className="size-3.5 text-[#1A73E8]" />
              新建账号
            </p>
            <div className="grid grid-cols-2 gap-2">
              <div className="flex flex-col gap-1">
                <Label className="text-[11px] text-[#5F6368]">账号（必填）</Label>
                <Input name="user_id" required placeholder="u-wang" className="h-8 border-[#DADCE0] bg-white text-xs" />
              </div>
              <div className="flex flex-col gap-1">
                <Label className="text-[11px] text-[#5F6368]">姓名</Label>
                <Input name="name" placeholder="王审" className="h-8 border-[#DADCE0] bg-white text-xs" />
              </div>
              <div className="flex flex-col gap-1">
                <Label className="text-[11px] text-[#5F6368]">角色</Label>
                <select
                  name="role"
                  defaultValue="reviewer"
                  className="h-8 rounded-md border border-[#DADCE0] bg-white px-2 text-xs text-[#353841] outline-none"
                >
                  <option value="reviewer">审单员</option>
                  <option value="admin">管理员</option>
                </select>
              </div>
              <div className="flex flex-col gap-1">
                <Label className="text-[11px] text-[#5F6368]">令牌（留空自动生成）</Label>
                <Input name="token" placeholder="自动生成" className="h-8 border-[#DADCE0] bg-white text-xs" />
              </div>
            </div>
            <Button
              type="submit"
              size="sm"
              className="mt-1 h-8 w-fit bg-[#1A73E8] text-white hover:bg-[#1452CC]"
            >
              创建
            </Button>
          </form>

          {err && (
            <p className="rounded-md bg-[#FCE8E6] px-2 py-1 text-xs text-[#DC3535]">{err}</p>
          )}

          {/* 账号列表 */}
          <div className="overflow-hidden rounded-lg border border-[#DADCE0]">
            <table className="w-full border-collapse text-left text-xs">
              <thead>
                <tr className="bg-[#1A73E8] text-white">
                  <th className="px-2.5 py-1.5 font-medium">账号</th>
                  <th className="px-2.5 py-1.5 font-medium">姓名</th>
                  <th className="px-2.5 py-1.5 font-medium">角色</th>
                  <th className="px-2.5 py-1.5 font-medium">状态</th>
                  <th className="px-2.5 py-1.5 font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                {loading ? (
                  <tr>
                    <td colSpan={5} className="px-2.5 py-4 text-center text-[#5F6368]">
                      <LoaderCircle className="mx-auto size-4 animate-spin" />
                    </td>
                  </tr>
                ) : items.length === 0 ? (
                  <tr>
                    <td colSpan={5} className="px-2.5 py-4 text-center text-[#9AA0A6]">
                      暂无账号
                    </td>
                  </tr>
                ) : (
                  items.map((u, i) => (
                    <tr key={u.user_id} className={cn("border-t border-[#E8EAED]", i % 2 === 1 && "bg-[#F4F8FD]")}>
                      <td className="px-2.5 py-1.5 font-mono text-[11px] text-[#353841]">{u.user_id}</td>
                      <td className="px-2.5 py-1.5 text-[#353841]">{u.name}</td>
                      <td className="px-2.5 py-1.5 text-[#353841]">{ROLE_LABELS[u.role] ?? u.role}</td>
                      <td className="px-2.5 py-1.5">
                        <span className={cn(
                          "rounded px-1 py-0.5 text-[10px]",
                          u.disabled ? "bg-[#F5F5F5] text-[#5F6368]" : "bg-[#E6F4EA] text-[#34A853]",
                        )}>
                          {u.disabled ? "已停用" : "启用"}
                        </span>
                      </td>
                      <td className="px-2.5 py-1.5">
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            title={u.disabled ? "启用" : "停用（立即生效）"}
                            disabled={u.user_id === "u-admin"}
                            onClick={() =>
                              void patchUser(u, { disabled: !u.disabled },
                                u.disabled ? "已启用" : "已停用")
                            }
                            className="grid size-6 place-items-center rounded text-[#9AA0A6] hover:bg-[#E8F0FE] hover:text-[#1452CC] disabled:opacity-30"
                          >
                            {u.disabled ? (
                              <UserRoundCheck className="size-3.5" />
                            ) : (
                              <UserRoundX className="size-3.5" />
                            )}
                          </button>
                          <button
                            type="button"
                            title="重置口令（旧令牌作废）"
                            onClick={() =>
                              void patchUser(u, { reset_token: true }, "口令已重置")
                            }
                            className="grid size-6 place-items-center rounded text-[#9AA0A6] hover:bg-[#E8F0FE] hover:text-[#1452CC]"
                          >
                            <RefreshCw className="size-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}
