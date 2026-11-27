"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-11-27
 */

/**
 * 新首页：默认入口，让用户先选「对话 Agent」还是「审单 Agent」。
 * 两张卡片分别把 assistantId 写成 agent / order_review 并清掉 threadId，
 * 由 page.tsx 的分流逻辑把 URL 变成工作台。
 */

import React from "react";
import { ArrowRight, Bot, FileCheck2, ShieldCheck, Sparkles } from "lucide-react";
import { useQueryState } from "nuqs";

type AgentCardProps = {
  assistantId: string;
  title: string;
  subtitle: string;
  description: string;
  points: string[];
  badge: string;
  icon: React.ReactNode;
  primary?: boolean;
  onSelect: (id: string) => void;
};

function AgentCard({
  assistantId,
  title,
  subtitle,
  description,
  points,
  badge,
  icon,
  primary,
  onSelect,
}: AgentCardProps) {
  return (
    <button
      type="button"
      onClick={() => onSelect(assistantId)}
      className="group flex w-full flex-col rounded-xl border border-[#DADCE0] bg-white p-6 text-left transition-colors hover:border-[#1A73E8] hover:bg-[#F4F8FD] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#1A73E8] sm:p-7"
    >
      <div className="flex items-start justify-between gap-3">
        <div
          className={`flex size-12 shrink-0 items-center justify-center rounded-lg ${primary ? "bg-[#1A73E8] text-white" : "bg-[#E8F0FE] text-[#1A73E8]"}`}
        >
          {icon}
        </div>
        <span className="rounded-full border border-[#DADCE0] bg-[#F4F8FD] px-2.5 py-1 font-mono text-[11px] text-[#5F6368]">
          {badge}
        </span>
      </div>

      <h2 className="mt-5 text-xl font-semibold tracking-tight text-[#1A1A1A]">
        {title}
      </h2>
      <p className="mt-1 text-sm font-medium text-[#1A73E8]">{subtitle}</p>
      <p className="mt-3 text-sm leading-6 text-[#5F6368]">{description}</p>

      <ul className="mt-4 flex flex-col gap-2">
        {points.map((point) => (
          <li key={point} className="flex items-start gap-2 text-sm text-[#353841]">
            <ShieldCheck className="mt-0.5 size-4 shrink-0 text-[#34A853]" />
            <span>{point}</span>
          </li>
        ))}
      </ul>

      <div className="mt-6 flex items-center gap-1.5 text-sm font-semibold text-[#1A73E8]">
        进入{title}
        <ArrowRight className="size-4 transition-transform group-hover:translate-x-1" />
      </div>
    </button>
  );
}

export function Home() {
  const [, setAssistantId] = useQueryState("assistantId");
  const [, setThreadId] = useQueryState("threadId");
  const [, setChatHistoryOpen] = useQueryState("chatHistoryOpen");

  const enter = (id: string) => {
    // 清掉 threadId，避免带着上一张图的会话进新图；
    // assistantId 落 URL 后，page.tsx 自动切到工作台。
    setThreadId(null);
    setChatHistoryOpen(null);
    void setAssistantId(id);
  };

  return (
    <div className="min-h-screen bg-gradient-to-b from-[#DCE9F8] via-[#F4F8FD] to-white">
      <header className="mx-auto flex w-full max-w-5xl items-center justify-between px-5 py-6 sm:px-8">
        <div className="flex items-center gap-2.5">
          <div className="flex size-9 items-center justify-center rounded-lg bg-[#1A73E8] text-white">
            <Sparkles className="size-5" />
          </div>
          <div>
            <div className="text-base font-semibold text-[#1A1A1A]">
              锋卫 AI 审单Agent
            </div>
            <div className="text-xs text-[#5F6368]">智能审单 · Agent 工作台</div>
          </div>
        </div>
        <span className="hidden text-xs text-[#5F6368] sm:block">
          请选择一个 Agent 开始
        </span>
      </header>

      <main className="mx-auto w-full max-w-5xl px-5 pb-16 pt-6 sm:px-8 sm:pt-10">
        <div className="text-center">
          <h1 className="text-3xl font-semibold tracking-tight text-[#1A1A1A] sm:text-4xl">
            选择一个 Agent 开始
          </h1>
          <p className="mx-auto mt-3 max-w-2xl text-sm leading-6 text-[#5F6368] sm:text-base">
            对话 Agent 用于日常问答；审单 Agent 走完整的感知 → 理解 → 决策 → 审批门流程。
          </p>
        </div>

        <div className="mt-10 grid gap-5 sm:grid-cols-2 sm:gap-6">
          <AgentCard
            assistantId="agent"
            title="对话 Agent"
            subtitle="通用智能问答"
            description="面向日常咨询与资料问答，支持多轮对话、会话历史与持久化，随时续聊。"
            points={["多轮对话与历史会话", "支持 DeepSeek 模型", "云端 Studio 调试入口"]}
            badge="agent"
            icon={<Bot className="size-6" />}
            onSelect={enter}
          />
          <AgentCard
            assistantId="order_review"
            title="审单 Agent"
            subtitle="供应链金融智能审单"
            description="上传合同、发票等材料，自动齐套核验与要素理解，人工卡口确认后给出审单结论。"
            points={["真实材料上传与解析", "齐套确认 / 语义对齐 / 审批门", "通过 / 驳回 / 未审结结论"]}
            badge="order_review"
            icon={<FileCheck2 className="size-6" />}
            primary
            onSelect={enter}
          />
        </div>

        <p className="mt-8 text-center text-xs text-[#5F6368]">
          也可直接在地址栏使用 <code className="rounded bg-white px-1.5 py-0.5 font-mono">?assistantId=agent</code> 或{" "}
          <code className="rounded bg-white px-1.5 py-0.5 font-mono">?assistantId=order_review</code> 进入对应工作台。
        </p>
      </main>
    </div>
  );
}
