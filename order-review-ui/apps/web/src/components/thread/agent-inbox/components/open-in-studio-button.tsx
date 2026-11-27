"use client";

import {
  type MouseEvent as ReactMouseEvent,
  ReactNode,
  useEffect,
  useState,
} from "react";
import { useQueryState } from "nuqs";
import { toast } from "sonner";
import { Button, type ButtonProps } from "@/components/ui/button";
import { authFetch } from "@/lib/auth";
import { constructOpenInStudioURL } from "../utils";

interface OpenInStudioButtonProps
  extends Omit<ButtonProps, "children" | "onClick"> {
  /** Explicit thread to open. Falls back to the `threadId` URL query param. */
  threadId?: string | null;
  /**
   * 调用方已知该 thread 的 assistant UUID / graph_id 时直接传入，避免再查一次。
   * 历史会话列表从 thread.metadata 里取——这是最权威的来源。
   */
  assistantId?: string | null;
  graphId?: string | null;
  children?: ReactNode;
}

const nonEmpty = (v: unknown): string | null =>
  typeof v === "string" && v.trim() ? v.trim() : null;

/**
 * A persistent "Open in LangSmith Studio" entry point.
 *
 * Unlike the original button inside the approval card (ThreadActionsView),
 * this component does NOT depend on `stream.interrupt`. It therefore stays
 * available for finished runs and historical threads alike.
 *
 * 图必须按 thread 自身解析：双图注册（agent / order_review）时，URL 上的
 * assistantId 只是当前界面选中的图，历史会话可能属于另一张图。若用它去查
 * assistant UUID，Studio 会打开错图，表现为「审单图看不到」。
 */
export function OpenInStudioButton({
  threadId: threadIdProp,
  assistantId: assistantIdProp,
  graphId: graphIdProp,
  children,
  variant = "outline",
  size = "sm",
  className,
  ...buttonProps
}: OpenInStudioButtonProps) {
  const [threadIdFromUrl] = useQueryState("threadId");
  const [apiUrl] = useQueryState("apiUrl", {
    defaultValue: process.env.NEXT_PUBLIC_API_URL || "",
  });
  const [assistantId] = useQueryState("assistantId", {
    defaultValue: process.env.NEXT_PUBLIC_ASSISTANT_ID || "",
  });
  const [authVersion, setAuthVersion] = useState(0);
  const threadId = threadIdProp ?? threadIdFromUrl;

  // 登录后 StreamProvider 会换 apiKey；重新解析一次，避免登录前查失败就一直用兜底值。
  useEffect(() => {
    if (typeof window === "undefined") return;
    const onChange = () => setAuthVersion((v) => v + 1);
    window.addEventListener("fw:auth-changed", onChange);
    return () => window.removeEventListener("fw:auth-changed", onChange);
  }, []);

  // Studio 深链需要 assistant UUID（不是 order_review 这种 graph_id 名）。
  // 异步解析后存 state，保证点击处理函数里 window.open 仍是同步调用。
  const [resolvedAssistantId, setResolvedAssistantId] = useState<string>();
  useEffect(() => {
    if (!apiUrl) return;
    let cancelled = false;
    setResolvedAssistantId(undefined);

    const lookupByGraph = async (graphId: string): Promise<string | null> => {
      try {
        const res = await authFetch(`${apiUrl}/assistants/search`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ graph_id: graphId }),
        });
        if (!res.ok) return null;
        const list = (await res.json()) as Array<{ assistant_id?: string }>;
        return Array.isArray(list) ? nonEmpty(list[0]?.assistant_id) : null;
      } catch {
        return null;
      }
    };

    const resolve = async (): Promise<string | null> => {
      // 1) 调用方直接给了 UUID（历史列表已有 thread.metadata）
      const explicit = nonEmpty(assistantIdProp);
      if (explicit) return explicit;

      const graph = nonEmpty(graphIdProp);
      if (graph) {
        const found = await lookupByGraph(graph);
        if (found) return found;
      }

      // 2) 以 thread 自身为准：先读 metadata.assistant_id，再按 graph_id 查。
      if (threadId) {
        try {
          const res = await authFetch(
            `${apiUrl}/threads/${encodeURIComponent(threadId)}`,
          );
          if (res.ok) {
            const thread = (await res.json()) as {
              metadata?: Record<string, unknown>;
            };
            const meta = thread.metadata ?? {};
            const fromMeta = nonEmpty(meta.assistant_id);
            if (fromMeta) return fromMeta;
            const metaGraph = nonEmpty(meta.graph_id);
            if (metaGraph) {
              const found = await lookupByGraph(metaGraph);
              if (found) return found;
            }
          }
        } catch {
          // 查不到就走兜底
        }
      }

      // 3) 没有 thread（全新会话）才用 URL 上的 assistantId。
      //    已有 thread 但解析失败时不能乱传——那会把 Studio 指向 agent 图。
      if (!threadId && assistantId) return lookupByGraph(assistantId);
      return null;
    };

    resolve().then((id) => {
      if (!cancelled && id) setResolvedAssistantId(id);
    });
    return () => {
      cancelled = true;
    };
  }, [apiUrl, threadId, assistantIdProp, graphIdProp, assistantId, authVersion]);

  const handleOpenInStudio = (e: ReactMouseEvent<HTMLButtonElement>) => {
    // The button also lives inside history rows; don't trigger row selection.
    e.preventDefault();
    e.stopPropagation();

    if (!apiUrl) {
      toast.error("Error", {
        description: "Please set the LangGraph deployment URL in settings.",
        duration: 5000,
        richColors: true,
        closeButton: true,
      });
      return;
    }

    const resolved = nonEmpty(assistantIdProp) ?? resolvedAssistantId;
    // 没有 thread 时才允许 URL 上的 assistantId 参与兜底。
    const effectiveId = resolved ?? (threadId ? undefined : nonEmpty(assistantId) ?? undefined);

    const studioUrl = constructOpenInStudioURL(
      apiUrl,
      threadId ?? undefined,
      effectiveId,
    );
    window.open(studioUrl, "_blank");
  };

  // No deployment URL -> nothing useful to link to.
  if (!apiUrl) return null;

  return (
    <Button
      variant={variant}
      size={size}
      className={className}
      onClick={handleOpenInStudio}
      {...buttonProps}
    >
      {children ?? "Studio"}
    </Button>
  );
}
