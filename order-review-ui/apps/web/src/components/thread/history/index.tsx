/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-08
 */

import { Button } from "@/components/ui/button";
import { useThreads } from "@/providers/Thread";
import { Thread } from "@langchain/langgraph-sdk";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { getContentString } from "../utils";
import { OpenInStudioButton } from "../agent-inbox/components/open-in-studio-button";
import { useQueryState, parseAsBoolean } from "nuqs";
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Archive,
  ArchiveRestore,
  ExternalLink,
  MoreHorizontal,
  PanelRightOpen,
  PanelRightClose,
  Pencil,
  Trash2,
  LoaderCircle,
  Plus,
  House,
} from "lucide-react";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { toast } from "sonner";

/** 会话行右侧日期：今天/昨天/M月D日，跨年带年份。 */
function formatThreadDate(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const now = new Date();
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86400000);
  if (days === 0) return "今天";
  if (days === 1) return "昨天";
  if (d.getFullYear() === now.getFullYear()) return `${d.getMonth() + 1}月${d.getDate()}日`;
  return `${d.getFullYear()}/${d.getMonth() + 1}/${d.getDate()}`;
}

/** 列表标题只显示纯文本：去掉节点时间轴标记与常见 Markdown 符号。 */
function plainPreview(md: string): string {
  return md
    .replace(/\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\]\(#fw-time\)\s*/g, "")
    .replace(/[*_`#>]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/** 标题优先取用户重命名写入的 metadata.title，否则取首条消息。 */
function getThreadTitle(t: Thread): string {
  const custom = (t.metadata as Record<string, unknown> | undefined)?.title;
  if (typeof custom === "string" && custom.trim()) return custom;
  if (
    typeof t.values === "object" &&
    t.values &&
    "messages" in t.values &&
    Array.isArray(t.values.messages) &&
    t.values.messages?.length > 0
  ) {
    return plainPreview(getContentString(t.values.messages[0].content)) || t.thread_id;
  }
  return t.thread_id;
}

function isArchived(t: Thread): boolean {
  return (t.metadata as Record<string, unknown> | undefined)?.archived === true;
}

/** Studio 深链要用该会话自己的 assistant UUID / graph_id，不能用 URL 上当前选中的图。 */
function threadAssistantId(t: Thread): string | null {
  const v = (t.metadata as Record<string, unknown> | undefined)?.assistant_id;
  return typeof v === "string" && v.trim() ? v : null;
}
function threadGraphId(t: Thread): string | null {
  const v = (t.metadata as Record<string, unknown> | undefined)?.graph_id;
  return typeof v === "string" && v.trim() ? v : null;
}

/**
 * 三点菜单：fixed 定位 + portal，避免被会话列表的 overflow-y-scroll 裁剪。
 * 点击外部或 Esc 关闭。
 */
function ThreadMenu({
  anchor,
  thread,
  onClose,
  onRename,
  onArchive,
  onDelete,
  busy,
}: {
  anchor: DOMRect;
  thread: Thread;
  onClose: () => void;
  onRename: () => void;
  onArchive: () => void;
  onDelete: () => void;
  busy: boolean;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [onClose]);

  const archived = isArchived(thread);
  // 右边界不越出视口；下方空间不够就往上翻
  const left = Math.min(anchor.right - 176, window.innerWidth - 188);
  const top = Math.min(anchor.bottom + 4, window.innerHeight - 190);
  const item =
    "flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-[13px] text-[#353841] hover:bg-[#F4F8FD] disabled:opacity-50";

  return createPortal(
    <div
      ref={ref}
      style={{ position: "fixed", left: Math.max(8, left), top: Math.max(8, top), width: 176 }}
      className="z-[100] rounded-lg border border-[#E8EAED] bg-white p-1.5 shadow-lg"
    >
      <button type="button" disabled={busy} className={item} onClick={onRename}>
        <Pencil className="size-4 shrink-0 text-[#5F6368]" />
        重命名
      </button>
      <button type="button" disabled={busy} className={item} onClick={onArchive}>
        {archived ? (
          <ArchiveRestore className="size-4 shrink-0 text-[#5F6368]" />
        ) : (
          <Archive className="size-4 shrink-0 text-[#5F6368]" />
        )}
        {archived ? "取消归档" : "归档"}
      </button>
      <div className="my-1 h-px bg-[#E8EAED]" />
      <button
        type="button"
        disabled={busy}
        className="flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-[13px] text-[#DC3535] hover:bg-[#FCE8E6] disabled:opacity-50"
        onClick={onDelete}
      >
        <Trash2 className="size-4 shrink-0" />
        删除会话
      </button>
    </div>,
    document.body,
  );
}

function ThreadList({
  threads,
  onThreadClick,
}: {
  threads: Thread[];
  onThreadClick?: (threadId: string) => void;
}) {
  const [threadId, setThreadId] = useQueryState("threadId");
  const { deleteThread, updateThread, setThreads } = useThreads();
  const [menuFor, setMenuFor] = useState<{ id: string; rect: DOMRect } | null>(null);
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [draftTitle, setDraftTitle] = useState("");
  const [busyId, setBusyId] = useState<string | null>(null);

  const patchMeta = async (t: Thread, extra: Record<string, unknown>) => {
    // metadata 必须整体带上：threads.update 是替换语义，只传 title 会丢掉
    // graph_id / owner，会话会从按 graph_id 过滤的列表里消失。
    await updateThread(t.thread_id, { ...(t.metadata ?? {}), ...extra });
    setThreads((prev) =>
      prev.map((x) =>
        x.thread_id === t.thread_id
          ? { ...x, metadata: { ...(x.metadata ?? {}), ...extra } }
          : x,
      ),
    );
  };

  const handleDelete = async (targetId: string) => {
    setBusyId(targetId);
    try {
      await deleteThread(targetId);
      setThreads((prev) => prev.filter((x) => x.thread_id !== targetId));
      toast.success("会话已删除");
      if (targetId === threadId) setThreadId(null);
      setConfirmId(null);
      setMenuFor(null);
    } catch {
      toast.error("删除失败，请重试");
    } finally {
      setBusyId(null);
    }
  };

  const commitRename = async (t: Thread) => {
    const title = draftTitle.trim();
    setEditingId(null);
    if (!title || title === getThreadTitle(t)) return;
    setBusyId(t.thread_id);
    try {
      await patchMeta(t, { title });
      toast.success("已重命名");
    } catch {
      toast.error("重命名失败，请重试");
    } finally {
      setBusyId(null);
    }
  };

  const handleArchive = async (t: Thread) => {
    const archived = !isArchived(t);
    setBusyId(t.thread_id);
    try {
      await patchMeta(t, { archived });
      setMenuFor(null);
      toast.success(archived ? "会话已归档" : "已取消归档");
      if (archived && t.thread_id === threadId) setThreadId(null);
    } catch {
      toast.error("归档失败，请重试");
    } finally {
      setBusyId(null);
    }
  };

  // 历史会话按创建时间倒序（新的在最上面）；不改变原始数组顺序。
  const sortedThreads = threads
    .filter((t) => !isArchived(t))
    .slice()
    .sort((a, b) => {
      const ta = new Date(a.created_at ?? 0).getTime() || 0;
      const tb = new Date(b.created_at ?? 0).getTime() || 0;
      return tb - ta;
    });

  return (
    <div className="h-full flex flex-col w-full gap-0.5 items-start justify-start overflow-y-scroll [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-300 [&::-webkit-scrollbar-track]:bg-transparent">
      {sortedThreads.map((t) => {
        const itemText = getThreadTitle(t);
        const isEditing = editingId === t.thread_id;
        const isConfirming = confirmId === t.thread_id;
        const isBusy = busyId === t.thread_id;
        return (
          <div
            key={t.thread_id}
            className={`group relative w-full px-2 py-1 flex items-center gap-0.5 rounded-md ${
              t.thread_id === threadId ? "bg-[#E8F0FE]" : "hover:bg-[#F4F8FD]"
            }`}
          >
            {isEditing ? (
              <input
                autoFocus
                value={draftTitle}
                onChange={(e) => setDraftTitle(e.target.value)}
                onBlur={() => commitRename(t)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") commitRename(t);
                  if (e.key === "Escape") setEditingId(null);
                }}
                className="min-w-0 flex-1 rounded border border-[#1A73E8] bg-white px-1.5 py-0.5 text-sm text-[#1A1A1A] outline-none"
              />
            ) : (
              <Button
                variant="ghost"
                className="text-left items-start justify-start font-normal flex-1 min-w-0 h-8"
                onClick={(e) => {
                  e.preventDefault();
                  if (isConfirming) return;
                  onThreadClick?.(t.thread_id);
                  if (t.thread_id === threadId) return;
                  setThreadId(t.thread_id);
                }}
              >
                <p className={`truncate text-ellipsis text-[13px] ${isArchived(t) ? "text-[#5F6368]" : ""}`}>
                  {itemText}
                </p>
              </Button>
            )}

            {isConfirming ? (
              <div className="flex shrink-0 items-center gap-0.5 rounded-md bg-[#FCE8E6] px-1 py-0.5">
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => handleDelete(t.thread_id)}
                  className="rounded px-1.5 py-0.5 text-[11px] font-medium text-[#DC3535] hover:bg-white disabled:opacity-50"
                >
                  {isBusy ? <LoaderCircle className="size-3.5 animate-spin" /> : "删除"}
                </button>
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={() => setConfirmId(null)}
                  className="rounded px-1.5 py-0.5 text-[11px] text-[#5F6368] hover:bg-white"
                >
                  取消
                </button>
              </div>
            ) : (
              <>
                {/* Studio 入口固定在最左，不随日期显隐或 hover 漂移；三点菜单仍只在 hover 出现 */}
                <OpenInStudioButton
                  threadId={t.thread_id}
                  assistantId={threadAssistantId(t)}
                  graphId={threadGraphId(t)}
                  variant="ghost"
                  size="icon"
                  title="Open this thread in LangSmith Studio"
                  className="size-7 shrink-0 text-gray-400 hover:text-gray-800"
                >
                  <ExternalLink className="size-3.5" />
                </OpenInStudioButton>
                {/* 日期与三点共用固定宽度槽位：hover 时只切换可见性，宽度不变，
                    因此左侧 Studio 按钮位置稳定，不会随 hover 漂移。 */}
                <span className="relative inline-flex h-7 w-14 shrink-0 items-center justify-end">
                  <span className="text-[11px] text-[#5F6368] group-hover:invisible">
                    {formatThreadDate(t.created_at)}
                  </span>
                  <div className="absolute inset-0 hidden items-center justify-end group-hover:flex">
                    <Button
                      variant="ghost"
                      size="icon"
                      title="更多操作"
                      disabled={isBusy}
                      onClick={(e) => {
                        e.stopPropagation();
                        const rect = e.currentTarget.getBoundingClientRect();
                        setMenuFor((prev) =>
                          prev?.id === t.thread_id ? null : { id: t.thread_id, rect },
                        );
                        setConfirmId(null);
                      }}
                      className="size-7 text-gray-400 hover:text-gray-800"
                    >
                      <MoreHorizontal className="size-4" />
                    </Button>
                  </div>
                </span>
              </>
            )}

            {menuFor?.id === t.thread_id && (
              <ThreadMenu
                anchor={menuFor.rect}
                thread={t}
                busy={isBusy}
                onClose={() => setMenuFor(null)}
                onRename={() => {
                  setMenuFor(null);
                  setDraftTitle(itemText);
                  setEditingId(t.thread_id);
                }}
                onArchive={() => handleArchive(t)}
                onDelete={() => {
                  setMenuFor(null);
                  setConfirmId(t.thread_id);
                }}
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

function ThreadHistoryLoading() {
  return (
    <div className="h-full flex flex-col w-full gap-2 items-start justify-start overflow-y-scroll [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-300 [&::-webkit-scrollbar-track]:bg-transparent">
      {Array.from({ length: 30 }).map((_, i) => (
        <Skeleton key={`skeleton-${i}`} className="w-[280px] h-10" />
      ))}
    </div>
  );
}

export default function ThreadHistory() {
  const isLargeScreen = useMediaQuery("(min-width: 1024px)");
  const [, setThreadId] = useQueryState("threadId");
  const [chatHistoryOpen, setChatHistoryOpen] = useQueryState(
    "chatHistoryOpen",
    parseAsBoolean.withDefault(false),
  );

  const { getThreads, threads, setThreads, threadsLoading, setThreadsLoading } =
    useThreads();

  const startNewThread = () => {
    setThreadId(null);
    if (!isLargeScreen) setChatHistoryOpen(false);
  };

  // 回到新首页：整页跳转，确保 assistantId / threadId 等 URL 参数全清掉。
  const goHome = () => {
    window.location.href = "/";
  };

  useEffect(() => {
    if (typeof window === "undefined") return;
    setThreadsLoading(true);
    getThreads()
      .then(setThreads)
      .catch(console.error)
      .finally(() => setThreadsLoading(false));
  }, []);

  return (
    <>
      <div className="hidden lg:flex flex-col border-r-[1px] border-slate-300 items-start justify-start gap-6 h-screen w-[300px] shrink-0 shadow-inner-right">
        <div className="flex items-center justify-between w-full pt-1.5 px-4">
          <Button
            className="hover:bg-gray-100"
            variant="ghost"
            title="返回首页"
            onClick={goHome}
          >
            <House className="size-5" />
          </Button>
          <Button
            className="hover:bg-gray-100"
            variant="ghost"
            onClick={() => setChatHistoryOpen((p) => !p)}
          >
            {chatHistoryOpen ? (
              <PanelRightOpen className="size-5" />
            ) : (
              <PanelRightClose className="size-5" />
            )}
          </Button>
          <Button
            variant="brand"
            className="flex-1 justify-center gap-1.5 text-[15px] font-semibold text-white shadow-none"
            title="开启新会话"
            onClick={startNewThread}
          >
            <Plus className="size-4" />
            开启新会话
          </Button>
        </div>
        {threadsLoading ? (
          <ThreadHistoryLoading />
        ) : (
          <ThreadList threads={threads} />
        )}
      </div>
      <div className="lg:hidden">
        <Sheet
          open={!!chatHistoryOpen && !isLargeScreen}
          onOpenChange={(open) => {
            if (isLargeScreen) return;
            setChatHistoryOpen(open);
          }}
        >
          <SheetContent side="left" className="lg:hidden flex">
            <SheetHeader>
              <SheetTitle className="flex items-center justify-between gap-2">
                <span>会话历史</span>
                <Button
                  variant="ghost"
                  size="sm"
                  className="gap-1 text-[#5F6368]"
                  title="返回首页"
                  onClick={goHome}
                >
                  <House className="size-4" />
                  首页
                </Button>
              </SheetTitle>
            </SheetHeader>
            <ThreadList
              threads={threads}
              onThreadClick={() => setChatHistoryOpen((o) => !o)}
            />
          </SheetContent>
        </Sheet>
      </div>
    </>
  );
}
