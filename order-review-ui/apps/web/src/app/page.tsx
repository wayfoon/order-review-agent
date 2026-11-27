"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-02
 * 修改日期：2026-11-27（新增首页分流）
 */

/**
 * 根路径分流：
 *   - 无 assistantId / threadId 参数 → 新首页（选对话 Agent 或审单 Agent）
 *   - 带参数 → 原工作台（保持 README / Studio 深链等旧入口可用）
 *
 * 注意：nuqs 的 defaultValue 会让「读到的值」永远非空，这里必须用
 * 原始 URLSearchParams 判断「URL 里是否真的写了参数」。
 */

import { Thread } from "@/components/thread";
import { Home } from "@/components/home";
import { StreamProvider } from "@/providers/Stream";
import { ThreadProvider } from "@/providers/Thread";
import { Toaster } from "@/components/ui/sonner";
import { useSearchParams } from "next/navigation";
import React from "react";

function Workbench(): React.ReactNode {
  return (
    <ThreadProvider>
      <StreamProvider>
        <Thread />
      </StreamProvider>
    </ThreadProvider>
  );
}

function Router(): React.ReactNode {
  const params = useSearchParams();
  const inWorkbench = params.has("assistantId") || params.has("threadId");
  return inWorkbench ? <Workbench /> : <Home />;
}

export default function Page(): React.ReactNode {
  return (
    <React.Suspense fallback={<div>Loading (layout)...</div>}>
      <Toaster />
      <Router />
    </React.Suspense>
  );
}
