/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-08-05
 */

import { HumanInterrupt } from "@langchain/langgraph/prebuilt";
import { Button } from "@/components/ui/button";
import useInterruptedActions from "../agent-inbox/hooks/use-interrupted-actions";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  CheckCircle2,
  Landmark,
  ListChecks,
  PenLine,
  ScrollText,
  ShieldCheck,
  X,
  XCircle,
} from "lucide-react";

/**
 * 蓝白商务配色（源自 blue-white-ppt-style 设计系统）
 * 主色 #1A73E8；结论徽标按语义取绿/红/橙，其余一律蓝白灰。
 */
const VERDICT_STYLE: Record<string, string> = {
  PASS: "bg-[#E6F4EA] text-[#34A853] ring-[#34A853]/25",
  FAIL: "bg-[#FCE8E6] text-[#DC3535] ring-[#DC3535]/25",
  UNREVIEWED: "bg-[#FEF3E0] text-[#E87400] ring-[#E87400]/25",
};

// 结论图标：绿勾=通过、红叉=驳回、橙警=未审结（未审 ≠ 通过，绝不用绿色）。
// 与后端 Markdown 的 ✅ / ❌ / ⚠️ 一一对应。
const VERDICT_ICON: Record<string, React.ReactNode> = {
  PASS: <CheckCircle2 className="size-3.5" />,
  FAIL: <XCircle className="size-3.5" />,
  UNREVIEWED: <AlertTriangle className="size-3.5" />,
};

function Chip({
  icon,
  label,
  value,
  valueClass,
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  valueClass?: string;
}) {
  return (
    <div className="flex items-center gap-2 rounded-lg border border-[#DADCE0] bg-white px-3 py-2">
      <span className="text-[#1A73E8]">{icon}</span>
      <div className="min-w-0">
        <p className="text-[11px] leading-4 text-[#5F6368]">{label}</p>
        <p
          className={`truncate text-sm font-medium ${valueClass || "text-[#1A1A1A]"}`}
        >
          {value}
        </p>
      </div>
    </div>
  );
}

/** 审批门专用卡片：写操作放行确认。
 *  不再走通用 ThreadView（80vh 面板 + 英文按钮 + 参数 JSON 铺陈），
 *  这里按「结论 → 写操作 → 规则依据 → 关键要素」四层把要核的东西摊开。 */
export function WriteApprovalView({
  interrupt,
}: {
  interrupt: HumanInterrupt;
}) {
  const { handleSubmit, handleIgnore, loading, streaming } =
    useInterruptedActions({ interrupt });
  const args = (interrupt.action_request?.args || {}) as Record<string, any>;
  const disabled = loading || streaming;

  const verdict = String(args.verdict || "UNREVIEWED");
  const verdictLabel = String(args.verdict_label || verdict);
  const writeAction = String(args.write_action || "");
  const writeLabel = String(args.write_action_label || writeAction);

  const ruleTrace: Array<{ rule_id?: string; level?: string; desc?: string }> =
    Array.isArray(args.rule_trace) ? args.rule_trace : [];
  const elements: Array<{
    label?: string;
    value?: string;
    confidence?: string;
    evidence?: string;
  }> = Array.isArray(args.elements) ? args.elements : [];
  const actions: Array<{
    type?: string;
    label?: string;
    detail?: string;
    is_write?: boolean;
  }> = Array.isArray(args.actions) ? args.actions : [];

  return (
    <div className="w-full max-w-3xl overflow-hidden rounded-2xl border border-[#DADCE0] bg-white font-sans">
      {/* 页眉装饰条：蓝白商务风的固定识别元素 */}
      <div className="h-1 w-full bg-[#2568FF]" />

      <div className="bg-[#F4F8FD] px-5 pt-4 pb-3">
        <div className="flex items-start gap-3">
          <div className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-[#E8F0FE] text-[#1A73E8]">
            <ShieldCheck className="size-5" />
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold text-[#1A1A1A]">
                ⑦ 审批门 · 写操作放行
              </h3>
              <span
                className={`inline-flex items-center gap-1 rounded-md px-2 py-0.5 text-[11px] font-medium ring-1 ring-inset ${
                  VERDICT_STYLE[verdict] ??
                  "bg-[#F5F5F5] text-[#5F6368] ring-[#5F6368]/25"
                }`}
              >
                {VERDICT_ICON[verdict]}
                {verdictLabel}
              </span>
            </div>
            <p className="mt-0.5 text-sm text-[#5F6368]">
              规则引擎已给出结论，写操作执行前需要人工放行；拒绝则本单按未审归档。
            </p>
          </div>
        </div>
      </div>

      <div className="px-5 pb-5">
        <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-3">
          <Chip
            icon={<PenLine className="size-4" />}
            label="待放行写操作"
            value={writeLabel || "-"}
          />
          <Chip
            icon={<Landmark className="size-4" />}
            label="调用渠道"
            value={String(args.channel || "API")}
          />
          <Chip
            icon={<ListChecks className="size-4" />}
            label="命中规则"
            value={ruleTrace.length ? `${ruleTrace.length} 条` : "无"}
          />
        </div>

        {ruleTrace.length > 0 && (
          <div className="mt-4 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              规则依据
            </p>
            <ul className="divide-y divide-[#DADCE0]">
              {ruleTrace.map((r, i) => (
                <li
                  key={`${r.rule_id}-${i}`}
                  className="flex items-start gap-2 bg-white px-3 py-2"
                >
                  <span className="mt-0.5 rounded bg-[#E8F0FE] px-1.5 py-0.5 text-[11px] font-medium text-[#1452CC]">
                    {r.rule_id}
                  </span>
                  <span className="min-w-0 flex-1 text-xs text-[#353841]">
                    {r.level ? (
                      <span className="mr-1 text-[#5F6368]">[{r.level}]</span>
                    ) : null}
                    {r.desc}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {elements.length > 0 && (
          <div className="mt-3 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              关键要素
            </p>
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="bg-[#1A73E8] text-[11px] text-white">
                    <th className="px-3 py-1.5 font-medium">要素</th>
                    <th className="px-3 py-1.5 font-medium">取值</th>
                    <th className="w-16 px-3 py-1.5 font-medium">置信度</th>
                    <th className="px-3 py-1.5 font-medium">证据</th>
                  </tr>
                </thead>
                <tbody>
                  {elements.map((e, i) => (
                    <tr
                      key={`${e.label}-${i}`}
                      className={`border-t border-[#E8EAED] ${
                        i % 2 === 1 ? "bg-[#F4F8FD]" : "bg-white"
                      }`}
                    >
                      <td className="px-3 py-2 font-medium text-[#1A1A1A]">
                        {e.label}
                      </td>
                      <td className="px-3 py-2 text-[#353841]">{e.value}</td>
                      <td className="px-3 py-2 tabular-nums text-[#5F6368]">
                        {e.confidence}
                      </td>
                      <td className="px-3 py-2 text-[#5F6368]">{e.evidence}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {actions.length > 0 && (
          <div className="mt-3 overflow-hidden rounded-xl border border-[#DADCE0]">
            <p className="border-b border-[#DADCE0] bg-[#E8F0FE] px-3 py-2 text-xs font-medium text-[#1452CC]">
              放行后执行的动作
            </p>
            <ul className="divide-y divide-[#DADCE0]">
              {actions.map((a, i) => (
                <li
                  key={`${a.type}-${i}`}
                  className="flex items-center gap-2 bg-white px-3 py-2 text-xs"
                >
                  <ScrollText className="size-3.5 shrink-0 text-[#5F6368]" />
                  <span className="font-medium text-[#1A1A1A]">{a.label}</span>
                  <span className="text-[#5F6368]">{a.detail}</span>
                  {a.is_write ? (
                    <span className="ml-auto rounded bg-[#FEF3E0] px-1.5 py-0.5 text-[11px] font-medium text-[#E87400]">
                      写操作
                    </span>
                  ) : (
                    <span className="ml-auto rounded bg-[#F5F5F5] px-1.5 py-0.5 text-[11px] text-[#5F6368]">
                      只读/移交
                    </span>
                  )}
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="mt-4 flex items-start gap-2 rounded-lg bg-[#FEF3E0] px-3 py-2 text-sm text-[#353841]">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-[#E87400]" />
          <span>{args.ask || "请确认是否放行写操作"}</span>
        </div>

        <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button
            variant="outline"
            onClick={handleIgnore}
            disabled={disabled}
            className="gap-1.5 border-[#DADCE0] text-[#353841] hover:bg-[#E8F0FE] hover:text-[#1452CC]"
          >
            <X className="size-4" />
            拒绝 · 按未审归档
          </Button>
          <Button
            variant="brand"
            onClick={handleSubmit}
            disabled={disabled}
            className="gap-1.5"
          >
            <Check className="size-4" />
            放行 · 执行写操作
            <ArrowRight className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  );
}
