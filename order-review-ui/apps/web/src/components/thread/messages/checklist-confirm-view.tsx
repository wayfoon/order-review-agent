/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-08-04
 */

import { HumanInterrupt } from "@langchain/langgraph/prebuilt";
import { Button } from "@/components/ui/button";
import useInterruptedActions from "../agent-inbox/hooks/use-interrupted-actions";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  Files,
  Info,
  Layers3,
  ListChecks,
  MinusCircle,
  X,
  XCircle,
} from "lucide-react";
import { useState } from "react";

/**
 * 蓝白商务配色（源自 blue-white-ppt-style 设计系统）
 * 主色 #1A73E8，点缀色按语义取，正文一律 #353841。
 * 一页只 1 主色 + ≤2 点缀：蓝为主，绿/橙/红仅用于状态语义。
 */
const STATUS_STYLE: Record<string, string> = {
  齐套: "bg-[#E6F4EA] text-[#34A853] ring-[#34A853]/25",
  缺失: "bg-[#FCE8E6] text-[#DC3535] ring-[#DC3535]/25",
  无效: "bg-[#FCE8E6] text-[#DC3535] ring-[#DC3535]/25",
  待确认: "bg-[#FEF3E0] text-[#E87400] ring-[#E87400]/25",
  不适用: "bg-[#F5F5F5] text-[#5F6368] ring-[#5F6368]/25",
};

// 结论图标与后端 Markdown 的 ✅/❌/⚠️/➖ 同义：绿勾=齐套、红叉=缺失/无效、
// 橙警=待定、减号=不适用。图标随徽标文字色，不另调色。
const STATUS_ICON: Record<string, React.ReactNode> = {
  齐套: <CheckCircle2 className="size-3" />,
  缺失: <XCircle className="size-3" />,
  无效: <XCircle className="size-3" />,
  待确认: <AlertTriangle className="size-3" />,
  不适用: <MinusCircle className="size-3" />,
};

function InfoChip({
  icon,
  label,
  value,
  valueClass,
}: {
  icon: React.ReactNode;
  label: string;
  value: React.ReactNode;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-[#DADCE0] bg-white px-3 py-2">
      <span className="text-[#1A73E8]">{icon}</span>
      <div className="min-w-0">
        <p className="text-[11px] leading-4 text-[#5F6368]">{label}</p>
        <p
          className={`flex items-center gap-1 truncate text-sm font-medium ${
            valueClass || "text-[#1A1A1A]"
          }`}
        >
          {value}
        </p>
      </div>
    </div>
  );
}

/** 齐套清单确认专用卡片：紧凑、中文、无 JSON 铺陈。
 *
 *  清单默认展开：确认卡是唯一能逐项核对的地方（子图挂起期会话里还没有清单），
 *  收起来等于让人盲签。给了 max-h 内的滚动，不会把输入框顶出屏幕。 */
export function ChecklistConfirmView({
  interrupt,
}: {
  interrupt: HumanInterrupt;
}) {
  const { handleSubmit, handleIgnore, loading, streaming } =
    useInterruptedActions({ interrupt });
  const [expanded, setExpanded] = useState(true);   // 默认展开：确认前必须能逐项核对
  const args = (interrupt.action_request?.args || {}) as Record<string, any>;
  const disabled = loading || streaming;

  const checklist: Array<{
    no: number;
    label: string;
    status: string;
    reason: string;
    action: string;
  }> = Array.isArray(args.checklist) ? args.checklist : [];

  const summary: Record<string, number> = args.summary || {};
  const summaryText = Object.entries(summary)
    .filter(([, n]) => n > 0)
    .map(([k, n]) => `${k} ${n}`)
    .join(" · ");

  return (
    <div className="w-full max-w-3xl overflow-hidden rounded-2xl border border-[#DADCE0] bg-white font-sans">
      {/* 页眉装饰条：蓝白商务风的固定识别元素 */}
      <div className="h-1 w-full bg-[#2568FF]" />

      <div className="bg-[#F4F8FD] px-5 pt-4 pb-3">
        <div className="flex items-start gap-3">
          <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-[#E8F0FE] text-[#1A73E8]">
            <ClipboardCheck className="size-5" />
          </div>
          <div className="min-w-0 flex-1">
            <h3 className="text-base font-semibold text-[#1A1A1A]">
              ② 感知 · 齐套确认
            </h3>
            <p className="mt-0.5 text-sm text-[#5F6368]">
              感知层已完成材料核对，逐项清单在本卡片内，展开可对照；确认后清单与齐套结论输出到会话。
            </p>
          </div>
        </div>
      </div>

      <div className="px-5 pb-5">
        <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-3">
          <InfoChip
            icon={<Layers3 className="size-4" />}
            label="清单版本"
            value={String(args.checklist_version || "-")}
          />
          <InfoChip
            icon={<ListChecks className="size-4" />}
            label="齐套状态"
            value={
              <>
                {String(args.completeness) === "齐套" ? (
                  <CheckCircle2 className="size-3.5 text-[#34A853]" />
                ) : (
                  <AlertTriangle className="size-3.5 text-[#E87400]" />
                )}
                {String(args.completeness || "-")}
              </>
            }
          />
          <InfoChip
            icon={<Files className="size-4" />}
            label="已登记材料"
            value={`${args.registered ?? 0} 份`}
          />
        </div>

        {checklist.length > 0 && (
          <div className="mt-4 overflow-hidden rounded-xl border border-[#DADCE0]">
            <button
              type="button"
              onClick={() => setExpanded((v) => !v)}
              className="flex w-full items-center justify-between gap-3 border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-left hover:bg-[#DCE8FC]"
            >
              <span className="text-xs font-medium text-[#1452CC]">
                齐套清单（共 {checklist.length} 项）· 核对无误后点下方同意
              </span>
              <span className="flex shrink-0 items-center gap-2">
                {summaryText && (
                  <span className="text-[11px] text-[#5F6368]">{summaryText}</span>
                )}
                {expanded ? (
                  <ChevronUp className="size-4 text-[#1452CC]" />
                ) : (
                  <ChevronDown className="size-4 text-[#1452CC]" />
                )}
              </span>
            </button>
            {expanded && (
              <div className="max-h-[340px] overflow-auto">
                {/* 表体限高滚动：清单项多时不把确认按钮顶出屏幕；表头 sticky 保持列义
                    列宽固定：材料/结论不换行，原因与建议吃掉剩余宽度，
                    避免「可选项，本单未上传（不影响齐套）」这类短句被挤成两行 */}
                <table className="w-full min-w-[700px] table-fixed border-collapse text-left text-xs">
                  <colgroup>
                    <col className="w-12" />
                    <col className="w-[150px]" />
                    <col className="w-[88px]" />
                    <col />
                  </colgroup>
                  <thead>
                    <tr className="bg-[#1A73E8] text-[11px] text-white">
                      <th className="sticky top-0 z-10 bg-[#1A73E8] px-3 py-1.5 font-medium">序号</th>
                      <th className="sticky top-0 z-10 bg-[#1A73E8] px-3 py-1.5 font-medium">材料</th>
                      <th className="sticky top-0 z-10 bg-[#1A73E8] px-3 py-1.5 font-medium">结论</th>
                      <th className="sticky top-0 z-10 bg-[#1A73E8] px-3 py-1.5 font-medium">原因 / 建议</th>
                    </tr>
                  </thead>
                  <tbody>
                    {checklist.map((row, i) => (
                      <tr
                        key={`${row.no}-${i}`}
                        className={`border-t border-[#E8EAED] align-top ${
                          i % 2 === 1 ? "bg-[#F4F8FD]" : "bg-white"
                        }`}
                      >
                        <td className="px-3 py-2 tabular-nums text-[#5F6368]">
                          {row.no ?? i + 1}
                        </td>
                        <td className="px-3 py-2 font-medium whitespace-nowrap text-[#1A1A1A]">
                          {row.label}
                        </td>
                        <td className="px-3 py-2 whitespace-nowrap">
                          <span
                            className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${
                              STATUS_STYLE[row.status] ??
                              "bg-[#F5F5F5] text-[#5F6368] ring-[#5F6368]/25"
                            }`}
                          >
                            {STATUS_ICON[row.status]}
                            {row.status}
                          </span>
                        </td>
                        <td className="px-3 py-2 break-words text-[#353841]">
                          {row.reason && row.reason !== "—" ? (
                            <span>{row.reason}</span>
                          ) : (
                            <span className="text-[#5F6368]">—</span>
                          )}
                          {row.action && row.action !== "—" && (
                            <span className="ml-1 text-[#5F6368]">
                              · {row.action}
                            </span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}

        <div className="mt-4 flex items-start gap-2 rounded-lg bg-[#FEF3E0] px-3 py-2 text-sm text-[#353841]">
          <Info className="mt-0.5 size-4 shrink-0 text-[#E87400]" />
          <span>{args.ask || "请核对齐套清单后确认"}</span>
        </div>

        <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button
            variant="outline"
            onClick={handleIgnore}
            disabled={disabled}
            className="gap-1.5 border-[#DADCE0] text-[#353841] hover:bg-[#E8F0FE] hover:text-[#1452CC]"
          >
            <X className="size-4" />
            忽略 · 按未审归档
          </Button>
          <Button
            variant="brand"
            onClick={handleSubmit}
            disabled={disabled}
            className="gap-1.5"
          >
            <Check className="size-4" />
            确认齐套 · 进入理解
            <ArrowRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
