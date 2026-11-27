"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-04
 */

/**
 * 本单材料面板：列出该任务已登记的材料，支持**人工纠正类型**与**单份重解析**。
 *
 * 为什么需要它：分类判「待确认」时，审单结论只提示「材料分类待确认，需人工指定类型」，
 * 但此前既没有改类型的接口，界面上也没有入口——用户除了改名重传无路可走。
 * 后端已提供 `PATCH /perception/materials/{id}` 与 `POST .../reparse`，
 * 这个面板就是那两个接口的操作面。
 *
 * 三个刻意的设计：
 *   1. **任务号靠探测，不靠猜**。上传时任务号存在 `activeTaskId`；但历史会话重开后它是空的，
 *      图状态里的 `run_id` 才是权威值；而没上传附件直接发消息时任务号又等于 `threadId`。
 *      **有显式任务号时只认它**：新任务刚建、尚未上传材料时查到空是正确结果，
 *      绝不能回退到旧任务的 run_id/threadId，否则会把上一单的清单又显示出来。
 *      只有任务号为空（历史会话还没恢复）时才按「图状态 run_id → threadId」探测。
 *   2. **默认收起**，只显示「材料 N 份 · M 份待确认」。它常驻在输入框上方，
 *      展开着会长期占屏；有「待确认」时才用橙色提醒，让人知道要点开处理。
 *   3. 改类型后**自动重解析**（状态不是「已上传」时）。类型变了，旧要素按旧规则抽的，
 *      必须作废重抽，否则理解层会拿到两套字段。
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ChevronDown,
  ChevronRight,
  FileText,
  LoaderCircle,
  RefreshCw,
} from "lucide-react";

import { cn } from "@/lib/utils";
import { authFetch } from "@/lib/auth";

type MaterialItem = {
  material_id: string;
  filename: string;
  material_type?: string | null;
  status: string;
  confidence?: number | null;
  parse_attempts?: { channel?: string; ok?: boolean; error?: string; try?: number }[];
};

// 与后端材料类型编码一致（顺序按清单模板 sort_no）
const TYPE_OPTIONS: { value: string; label: string }[] = [
  { value: "contract", label: "合同" },
  { value: "invoice", label: "发票" },
  { value: "oa_approval", label: "OA审批单" },
  { value: "confirmation", label: "确权函" },
  { value: "zhongdeng", label: "中登查询结果" },
  { value: "credit_report", label: "企业征信报告" },
  { value: "customs", label: "报关单" },
  { value: "logistics", label: "物流单" },
];

const STATUS_STYLE: Record<string, string> = {
  已解析: "bg-[#E6F4EA] text-[#34A853]",
  已分类: "bg-[#E8F0FE] text-[#1452CC]",
  已上传: "bg-[#F5F5F5] text-[#5F6368]",
  待确认: "bg-[#FEF3E0] text-[#E87400]",
  解析失败: "bg-[#FCE8E6] text-[#DC3535]",
  已失效: "bg-[#F5F5F5] text-[#5F6368]",
};

function failHint(item: MaterialItem): string {
  const attempts = item.parse_attempts ?? [];
  const last = [...attempts].reverse().find((a) => a && !a.ok && a.error);
  return last?.error ?? "";
}

export function MaterialList({
  taskId,
  threadId,
  apiUrl,
}: {
  taskId: string | null;
  threadId?: string | null;
  apiUrl: string;
}) {
  const base = (apiUrl || "").replace(/\/+$/, "");
  const [items, setItems] = useState<MaterialItem[]>([]);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string>("");
  // 探测出材料的那个任务号。后续改类型/重解析都认它，避免三条候选来回切。
  const [resolvedTask, setResolvedTask] = useState<string>("");

  /** 探测任务号：有显式 taskId 时只认它；为空才回退到图状态 / threadId。 */
  const probe = useCallback(async (): Promise<{ id: string; list: MaterialItem[] }> => {
    if (!base) return { id: "", list: [] };

    // 显式任务号是权威值：查到空就是「这笔申请还没有材料」，不回退。
    // 回退会把同 thread 上一单的材料重新显示出来（已归档清单再次出现）。
    if (taskId) {
      try {
        const res = await authFetch(
          `${base}/perception/tasks/${encodeURIComponent(taskId)}/materials`);
        if (!res.ok) return { id: "", list: [] };
        const data = await res.json();
        return { id: taskId, list: data?.items ?? [] };
      } catch {
        return { id: "", list: [] };
      }
    }

    const cands: string[] = [];
    const push = (v: unknown) => {
      if (typeof v === "string" && v && !cands.includes(v)) cands.push(v);
    };
    if (threadId) {
      // 历史会话没有 activeTaskId，图状态里的 run_id 才是权威任务号
      try {
        const res = await authFetch(`${base}/threads/${encodeURIComponent(threadId)}/state`);
        if (res.ok) {
          const data = await res.json();
          push((data?.values as Record<string, unknown> | undefined)?.run_id);
        }
      } catch {
        /* 反查失败只是少一条候选，继续试 threadId */
      }
      push(threadId);
    }
    for (const id of cands) {
      try {
        const res = await authFetch(`${base}/perception/tasks/${encodeURIComponent(id)}/materials`);
        if (!res.ok) continue;
        const data = await res.json();
        const list: MaterialItem[] = data?.items ?? [];
        if (list.length > 0) return { id, list };
      } catch {
        /* 这个候选不通就试下一个 */
      }
    }
    return { id: "", list: [] };
  }, [taskId, threadId, base]);

  const refresh = useCallback(async () => {
    if (!resolvedTask || !base) return;
    try {
      const res = await authFetch(
        `${base}/perception/tasks/${encodeURIComponent(resolvedTask)}/materials`,
      );
      if (!res.ok) return;
      const data = await res.json();
      setItems(data?.items ?? []);
    } catch {
      /* 材料面板拉不到不影响主流程，静默降级 */
    }
  }, [resolvedTask, base]);

  useEffect(() => {
    let alive = true;
    (async () => {
      const hit = await probe();
      if (!alive) return;
      setResolvedTask(hit.id);
      setItems(hit.list);
    })();
    return () => {
      alive = false;
    };
  }, [probe]);

  const patchType = async (item: MaterialItem, value: string) => {
    if (!base || !resolvedTask || !value || value === item.material_type) return;
    setBusy(item.material_id);
    setErr("");
    try {
      const res = await authFetch(
        `${base}/perception/materials/${encodeURIComponent(item.material_id)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ material_type: value, operator: "界面标注" }),
        },
      );
      const data = await res.json();
      if (!res.ok || data?.ok === false) {
        setErr(data?.error || `改类型失败（${res.status}）`);
        return;
      }
      // 类型改了 → 旧要素作废，立刻重解析一次，省掉用户再点一下。
      // 不能排除「待确认」：那正是最需要人指定类型后重新解析的状态。
      if (item.status !== "已失效") {
        await authFetch(
          `${base}/perception/materials/${encodeURIComponent(item.material_id)}/reparse`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ operator: "界面标注" }),
          },
        );
      }
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "网络错误");
    } finally {
      setBusy(null);
    }
  };

  const reparse = async (item: MaterialItem) => {
    if (!base) return;
    setBusy(item.material_id);
    setErr("");
    try {
      const res = await authFetch(
        `${base}/perception/materials/${encodeURIComponent(item.material_id)}/reparse`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ operator: "界面标注" }),
        },
      );
      const data = await res.json();
      if (!res.ok || data?.ok === false) setErr(data?.error || `重解析失败（${res.status}）`);
      await refresh();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "网络错误");
    } finally {
      setBusy(null);
    }
  };

  const pending = useMemo(
    () => items.filter((m) => !m.material_type || m.material_type === "待确认").length,
    [items],
  );
  const failed = useMemo(() => items.filter((m) => m.status === "解析失败").length, [items]);

  if (items.length === 0) return null;

  return (
    <div className="border-b border-[#E8EAED] bg-white px-3 py-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center gap-1.5 text-left text-[11px] text-[#5F6368]"
      >
        {open ? (
          <ChevronDown className="size-3 shrink-0 text-[#9AA0A6]" />
        ) : (
          <ChevronRight className="size-3 shrink-0 text-[#9AA0A6]" />
        )}
        <span className="shrink-0 font-medium text-[#353841]">
          本单材料 <span className="tabular-nums text-[#1A73E8]">{items.length}</span> 份
        </span>
        {pending > 0 && (
          <span className="shrink-0 rounded-full bg-[#FEF3E0] px-1.5 py-0.5 font-medium text-[#E87400]">
            {pending} 份类型待确认
          </span>
        )}
        {failed > 0 && (
          <span className="shrink-0 rounded-full bg-[#FCE8E6] px-1.5 py-0.5 font-medium text-[#DC3535]">
            {failed} 份解析失败
          </span>
        )}
        {pending === 0 && failed === 0 && (
          <span className="shrink-0 text-[#9AA0A6]">类型与解析均正常</span>
        )}
      </button>

      {open && (
        <div className="mt-2 max-h-[188px] overflow-y-auto">
          {err && (
            <p className="mb-1.5 rounded-md bg-[#FCE8E6] px-2 py-1 text-[11px] text-[#DC3535]">
              {err}
            </p>
          )}
          <div className="flex flex-col gap-1">
            {items.map((m) => {
              const st = m.status || "已上传";
              const hint = st === "解析失败" ? failHint(m) : "";
              const disabled = busy === m.material_id;
              return (
                <div
                  key={m.material_id}
                  className="flex items-center gap-2 rounded-md border border-transparent px-1 py-1 hover:border-[#E3E8EF] hover:bg-[#F7FAFF]"
                >
                  <FileText className="size-3 shrink-0 text-[#1A73E8]" />
                  <span
                    className="min-w-0 flex-1 truncate text-[11px] text-[#353841]"
                    title={hint ? `${m.filename}\n${hint}` : m.filename}
                  >
                    {m.filename}
                  </span>

                  <select
                    value={m.material_type ?? ""}
                    disabled={disabled || st === "已失效"}
                    onChange={(e) => void patchType(m, e.target.value)}
                    className={cn(
                      "shrink-0 rounded border bg-white px-1 py-0.5 text-[10px] outline-none",
                      m.material_type
                        ? "border-[#DADCE0] text-[#353841]"
                        : "border-[#E8A33D] text-[#E87400]",
                    )}
                  >
                    <option value="">待确认</option>
                    {TYPE_OPTIONS.map((t) => (
                      <option key={t.value} value={t.value}>
                        {t.label}
                      </option>
                    ))}
                  </select>

                  <span
                    className={cn(
                      "shrink-0 rounded px-1 py-0.5 text-[10px]",
                      STATUS_STYLE[st] ?? "bg-[#F5F5F5] text-[#5F6368]",
                    )}
                  >
                    {st}
                  </span>

                  <button
                    type="button"
                    disabled={disabled || !m.material_type || st === "已失效"}
                    onClick={() => void reparse(m)}
                    title={hint || "重新解析（走通道降级链）"}
                    className="grid size-4 shrink-0 place-items-center rounded text-[#9AA0A6] hover:bg-[#E8F0FE] hover:text-[#1452CC] disabled:opacity-30"
                  >
                    {disabled ? (
                      <LoaderCircle className="size-3 animate-spin" />
                    ) : (
                      <RefreshCw className="size-3" />
                    )}
                  </button>
                </div>
              );
            })}
          </div>
          <p className="mt-1.5 text-[10px] leading-4 text-[#9AA0A6]">
            改类型会作废旧要素并自动重解析；解析结果下次审单生效，如需按新材料重判，
            请重新发送「开始审单」。
          </p>
        </div>
      )}
    </div>
  );
}
