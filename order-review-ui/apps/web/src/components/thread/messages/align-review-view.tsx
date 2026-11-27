/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-08-03
 */

import { HumanInterrupt } from "@langchain/langgraph/prebuilt";
import { Button } from "@/components/ui/button";
import useInterruptedActions from "../agent-inbox/hooks/use-interrupted-actions";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  GitMerge,
  ShieldAlert,
  Users,
  X,
} from "lucide-react";

/**
 * 蓝白商务配色（源自 blue-white-ppt-style 设计系统）
 * 主色 #1A73E8；冲突徽标按语义取橙/红，其余一律蓝白灰。
 */

// 冲突类型 → 中文标签 + 语义色。
// 自融（出让人=债务人）是最高危的一类，用红；其余冲突用橙。
const CONFLICT_STYLE: Record<string, { label: string; cls: string }> = {
  self_financing: {
    label: "自融嫌疑",
    cls: "bg-[#FCE8E6] text-[#DC3535] ring-[#DC3535]/25",
  },
  role_conflict: {
    label: "角色冲突",
    cls: "bg-[#FEF3E0] text-[#E87400] ring-[#E87400]/25",
  },
  entity_mismatch: {
    label: "主体不符",
    cls: "bg-[#FEF3E0] text-[#E87400] ring-[#E87400]/25",
  },
  low_confidence: {
    label: "置信偏低",
    cls: "bg-[#F5F5F5] text-[#5F6368] ring-[#5F6368]/25",
  },
};

function Chip({
  icon,
  label,
  value,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
}) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-[#DADCE0] bg-white px-3 py-2">
      <span className="text-[#1A73E8]">{icon}</span>
      <div className="min-w-0">
        <p className="text-[11px] leading-4 text-[#5F6368]">{label}</p>
        <p className="truncate text-sm font-medium text-[#1A1A1A]">{value}</p>
      </div>
    </div>
  );
}

/** 理解层专用卡片：跨单据语义对齐复核。
 *
 *  理解层不判断业务对错，只回答「各单据说的是不是同一件事、差在哪里」。
 *  这里让人核对的是**主体归属与角色分配**，不是金额日期那些业务要素。 */
export function AlignReviewView({
  interrupt,
}: {
  interrupt: HumanInterrupt;
}) {
  const { handleSubmit, handleIgnore, loading, streaming } =
    useInterruptedActions({ interrupt });
  const args = (interrupt.action_request?.args || {}) as Record<string, any>;
  const disabled = loading || streaming;

  const conflicts: Array<{
    type?: string;
    subject?: string;
    detail?: string;
    sources?: string;
  }> = Array.isArray(args.conflicts) ? args.conflicts : [];
  const pending: Array<{
    subject?: string;
    role?: string;
    reason?: string;
  }> = Array.isArray(args.pending) ? args.pending : [];
  const entities: Array<{
    name?: string;
    roles?: string;
    confidence?: string;
    occurrences?: number;
  }> = Array.isArray(args.entities) ? args.entities : [];

  return (
    <div className="w-full max-w-3xl overflow-hidden rounded-2xl border border-[#DADCE0] bg-white font-sans">
      {/* 页眉装饰条：蓝白商务风的固定识别元素 */}
      <div className="h-1 w-full bg-[#2568FF]" />

      <div className="bg-[#F4F8FD] px-5 pt-4 pb-3">
        <div className="flex items-start gap-3">
          <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-[#E8F0FE] text-[#1A73E8]">
            <GitMerge className="size-5" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold text-[#1A1A1A]">
                ③ 理解 · 语义对齐复核
              </h3>
              {conflicts.length > 0 && (
                <span className="inline-flex items-center gap-1 rounded-md bg-[#FCE8E6] px-2 py-0.5 text-[11px] font-medium text-[#DC3535] ring-1 ring-inset ring-[#DC3535]/25">
                  <ShieldAlert className="size-3.5" />
                  {conflicts.length} 项冲突
                </span>
              )}
            </div>
            <p className="mt-0.5 text-sm text-[#5F6368]">
              各单据的主体与角色对不齐，需人工确认归属；确认后本单继续做风险审核。
            </p>
          </div>
        </div>
      </div>

      <div className="px-5 pb-5">
        <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-3">
          <Chip
            icon={<ShieldAlert className="size-4" />}
            label="语义冲突"
            value={conflicts.length ? `${conflicts.length} 项` : "无"}
          />
          <Chip
            icon={<AlertTriangle className="size-4" />}
            label="归属待确认"
            value={pending.length ? `${pending.length} 项` : "无"}
          />
          <Chip
            icon={<Users className="size-4" />}
            label="识别主体"
            value={entities.length ? `${entities.length} 个` : "无"}
          />
        </div>

        {conflicts.length > 0 && (
          <div className="mt-4 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              冲突清单
            </p>
            <ul className="divide-y divide-[#DADCE0]">
              {conflicts.map((c, i) => {
                const style = CONFLICT_STYLE[c.type || ""] ?? {
                  label: c.type || "冲突",
                  cls: "bg-[#F5F5F5] text-[#5F6368] ring-[#5F6368]/25",
                };
                return (
                  <li key={`${c.subject}-${i}`} className="bg-white px-3 py-2.5">
                    <div className="flex items-center gap-2">
                      <span
                        className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${style.cls}`}
                      >
                        {style.label}
                      </span>
                      <span className="min-w-0 flex-1 text-xs font-medium text-[#1A1A1A]">
                        {c.subject}
                      </span>
                      {c.sources && c.sources !== "—" && (
                        <span className="shrink-0 text-[11px] text-[#5F6368]">
                          证据 {c.sources}
                        </span>
                      )}
                    </div>
                    {c.detail && (
                      <p className="mt-1 text-xs leading-5 text-[#353841]">
                        {c.detail}
                      </p>
                    )}
                  </li>
                );
              })}
            </ul>
          </div>
        )}

        {pending.length > 0 && (
          <div className="mt-3 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              归属待确认
            </p>
            <ul className="divide-y divide-[#DADCE0]">
              {pending.map((p, i) => (
                <li
                  key={`${p.subject}-${i}`}
                  className="flex items-start gap-2 bg-white px-3 py-2 text-xs"
                >
                  <span className="font-medium text-[#1A1A1A]">
                    {p.subject || "-"}
                  </span>
                  <span className="text-[#5F6368]">{p.role}</span>
                  <span className="ml-auto text-[#5F6368]">{p.reason}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {entities.length > 0 && (
          <div className="mt-3 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              主体对照
            </p>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="bg-[#1A73E8] text-[11px] text-white">
                    <th className="px-3 py-1.5 font-medium">主体</th>
                    <th className="px-3 py-1.5 font-medium">角色</th>
                    <th className="w-16 px-3 py-1.5 font-medium">置信度</th>
                    <th className="w-16 px-3 py-1.5 font-medium">出现</th>
                  </tr>
                </thead>
                <tbody>
                  {entities.map((e, i) => (
                    <tr
                      key={`${e.name}-${i}`}
                      className={`border-t border-[#E8EAED] ${
                        i % 2 === 1 ? "bg-[#F4F8FD]" : "bg-white"
                      }`}
                    >
                      <td className="px-3 py-2 font-medium text-[#1A1A1A]">
                        {e.name}
                      </td>
                      <td className="px-3 py-2 text-[#353841]">{e.roles}</td>
                      <td className="px-3 py-2 tabular-nums text-[#5F6368]">
                        {e.confidence}
                      </td>
                      <td className="px-3 py-2 tabular-nums text-[#5F6368]">
                        {e.occurrences}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        <div className="mt-4 flex items-start gap-2 rounded-lg bg-[#FEF3E0] px-3 py-2 text-sm text-[#353841]">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-[#E87400]" />
          <span>
            {args.ask ||
              "请确认各主体归属与角色分配是否正确；未确认则本单按未审归档，不做风险审核。"}
          </span>
        </div>

        <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button
            variant="outline"
            onClick={handleIgnore}
            disabled={disabled}
            className="gap-1.5 border-[#DADCE0] text-[#353841] hover:bg-[#E8F0FE] hover:text-[#1452CC]"
          >
            <X className="size-4" />
            未确认 · 按未审归档
          </Button>
          <Button
            variant="brand"
            onClick={handleSubmit}
            disabled={disabled}
            className="gap-1.5"
          >
            <Check className="size-4" />
            确认归属 · 继续审核
            <ArrowRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
