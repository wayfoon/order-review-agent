"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-07-03
 */

/**
 * 顶栏身份区：当前用户名 +（admin）账号管理入口 + 退出。
 *
 * 只在「有身份」时渲染——local 免登录模式下没有 user，什么都不显示，
 * 界面维持脚手架原样；strict 登录后这里就是身份的唯一切换点。
 */

import { useState } from "react";
import { LogOut, ShieldCheck } from "lucide-react";

import { Button } from "@/components/ui/button";
import { AdminUsersSheet } from "@/components/thread/auth/admin-users-sheet";
import { clearAuth, getUser, type AuthUser } from "@/lib/auth";

export function UserMenu({ apiUrl }: { apiUrl: string }) {
  const [user] = useState<AuthUser | null>(() => getUser());
  const [adminOpen, setAdminOpen] = useState(false);

  if (!user) return null;

  return (
    <>
      {user.role === "admin" && (
        <Button
          variant="ghost"
          size="sm"
          className="gap-1.5 font-semibold text-[#1452CC] hover:bg-[#E8F0FE] hover:text-[#0F3FA8]"
          onClick={() => setAdminOpen(true)}
        >
          <ShieldCheck className="size-4" />
          账号管理
        </Button>
      )}
      <span className="flex items-center gap-1.5 rounded-full bg-[#E8F0FE] px-2.5 py-1 text-xs font-medium text-[#1452CC]">
        {user.name}
        <span className="text-[10px] font-normal text-[#5F6368]">
          {user.role === "admin" ? "管理员" : "审单员"}
        </span>
      </span>
      <Button
        variant="ghost"
        size="sm"
        className="gap-1 text-[#5F6368]"
        title="退出登录（清除本机令牌）"
        onClick={() => {
          clearAuth();
          // 退出直接刷新，让登录闸门重新走一遍校验
          window.location.reload();
        }}
      >
        <LogOut className="size-4" />
        退出
      </Button>

      <AdminUsersSheet apiUrl={apiUrl} open={adminOpen} onOpenChange={setAdminOpen} />
    </>
  );
}
