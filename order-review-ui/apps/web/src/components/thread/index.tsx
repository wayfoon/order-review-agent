/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-03
 */

import { v4 as uuidv4 } from "uuid";
import { ReactNode, useEffect, useRef } from "react";
import { motion } from "framer-motion";
import { cn } from "@/lib/utils";
import { useStreamContext } from "@/providers/Stream";
import { useState, FormEvent, DragEvent } from "react";
import { Button } from "../ui/button";
import { Checkpoint, Message } from "@langchain/langgraph-sdk";
import { AssistantMessage, AssistantMessageLoading } from "./messages/ai";
import { HumanMessage } from "./messages/human";
import { MaterialList } from "./material-list";
import { UserMenu } from "./auth/user-menu";
import { authFetch } from "@/lib/auth";
import {
  DO_NOT_RENDER_ID_PREFIX,
  ensureToolCallsHaveResponses,
} from "@/lib/ensure-tool-responses";
import { LangGraphLogoSVG } from "../icons/langgraph";
import {
  ArrowDown,
  ExternalLink,
  FileText,
  LoaderCircle,
  PanelRightOpen,
  PanelRightClose,
  Paperclip,
  Send,
  Square,
  UploadCloud,
  X,
} from "lucide-react";
import { useQueryState, parseAsBoolean, parseAsString } from "nuqs";
import { StickToBottom, useStickToBottomContext } from "use-stick-to-bottom";
import ThreadHistory from "./history";
import { toast } from "sonner";
import { useMediaQuery } from "@/hooks/useMediaQuery";
import { Label } from "../ui/label";
import { Switch } from "../ui/switch";
import { OpenInStudioButton } from "./agent-inbox/components/open-in-studio-button";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "../ui/tooltip";

function StickyToBottomContent(props: {
  content: ReactNode;
  footer?: ReactNode;
  className?: string;
  contentClassName?: string;
}) {
  const context = useStickToBottomContext();
  return (
    <div
      ref={context.scrollRef}
      style={{ width: "100%", height: "100%" }}
      className={props.className}
    >
      <div ref={context.contentRef} className={props.contentClassName}>
        {props.content}
      </div>

      {props.footer}
    </div>
  );
}

function ScrollToBottom(props: { className?: string }) {
  const { isAtBottom, scrollToBottom } = useStickToBottomContext();

  if (isAtBottom) return null;
  return (
    <Button
      variant="outline"
      className={cn(
        "gap-1.5 rounded-full border-[#DADCE0] bg-white/90 text-[#353841] shadow-sm backdrop-blur-sm hover:bg-[#E8F0FE] hover:text-[#1452CC]",
        props.className,
      )}
      onClick={() => scrollToBottom()}
    >
      <ArrowDown className="h-4 w-4" />
      <span className="text-xs">回到底部</span>
    </Button>
  );
}

function OpenGitHubRepo() {
  return (
    <TooltipProvider>
      <Tooltip>
        <TooltipTrigger asChild>
          <a
            href="https://gitee.com/wayfoon/order-review-agent"
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center justify-center text-[#5F6368] hover:text-[#1A73E8]"
          >
            <ExternalLink width={20} height={20} />
          </a>
        </TooltipTrigger>
        <TooltipContent side="left">
          <p>项目源码（Gitee）</p>
        </TooltipContent>
      </Tooltip>
    </TooltipProvider>
  );
}

type UploadItem = {
  // 后端 upload 接口原样返回；主图靠 task_id 把审单结论挂到同一个审批任务，
  // 靠 sha256 + storage_path 找到落库原件。四个字段都不能在前端被剥掉。
  material_id: string;
  task_id?: string;
  sha256?: string;
  storage_path?: string;
  filename: string;
  size: number;
  material_type?: string | null;
  status?: string;
  duplicate?: boolean;
};

// 材料类型编码 → 中文，与后端 MATERIAL_LABELS 同一套（编码即齐套清单 item）
const MATERIAL_LABELS: Record<string, string> = {
  contract: "合同",
  invoice: "发票",
  oa_approval: "OA审批单",
  confirmation: "确权函",
  zhongdeng: "中登查询结果",
  credit_report: "企业征信报告",
  customs: "报关单",
  logistics: "物流单",
};

// /perception/tasks/{taskId}/check-results 的返回：最新一轮校验结果
type CheckItem = {
  item: string;
  label: string;
  required_kind?: string; // must / optional / conditional
  conclusion: string; // 齐套 / 缺失 / 无效 / 待确认 / 不适用 / 未校验
  filename?: string | null;
  reason?: string;
  suggest?: string;
  trigger_reason?: string;
};
type CheckResult = {
  status: string;
  round_no: number;
  checklist_version: string;
  summary?: Record<string, number>;
  items: CheckItem[];
};

export function Thread() {
  const [threadId, setThreadId] = useQueryState("threadId");
  const [chatHistoryOpen, setChatHistoryOpen] = useQueryState(
    "chatHistoryOpen",
    parseAsBoolean.withDefault(false),
  );
  const [hideToolCalls, setHideToolCalls] = useQueryState(
    "hideToolCalls",
    parseAsBoolean.withDefault(false),
  );
  const [apiUrl] = useQueryState(
    "apiUrl",
    parseAsString.withDefault(process.env.NEXT_PUBLIC_API_URL ?? ""),
  );
  const [assistantId] = useQueryState(
    "assistantId",
    parseAsString.withDefault(process.env.NEXT_PUBLIC_ASSISTANT_ID ?? ""),
  );
  // 只改审单图的品牌名；原始对话 Agent 页面保持脚手架原样
  const displayTitle = assistantId === "order_review" ? "锋卫审单Agent" : "Agent Chat";
  const [input, setInput] = useState("");
  // 登记上传：拖进输入框即上传，提交时把登记结果一并送进图状态（state.uploads）
  const [pendingUploads, setPendingUploads] = useState<UploadItem[]>([]);
  const [uploading, setUploading] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  // 齐套清单：上传成功即拉一次（此时多为「未校验」），审单结束再刷新一次拿结论
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  // 显式新任务号：点「发起新申请」时生成，随提交送进图状态。
  // 后端靠它与 checkpoint 里的 run_id 比对判定「同 thread 开新任务」并全量 reset。
  const [requestedTaskId, setRequestedTaskId] = useState<string | null>(null);
  const [checkResult, setCheckResult] = useState<CheckResult | null>(null);
  const [checkLoading, setCheckLoading] = useState(false);
  const [firstTokenReceived, setFirstTokenReceived] = useState(false);
  const isLargeScreen = useMediaQuery("(min-width: 1024px)");

  const stream = useStreamContext();
  const messages = stream.messages;
  const isLoading = stream.isLoading;
  // 材料面板要看任务号：上传时记在 activeTaskId，但重开会话后它是空的，
  // 所以再从图状态里兜一次 run_id——否则历史会话里没法给「待确认」的材料改类型。
  const stateRunId = (stream.values as Record<string, unknown> | undefined)?.run_id;
  const materialTaskId =
    activeTaskId ?? (typeof stateRunId === "string" && stateRunId ? stateRunId : null);
  // 归档轮只读：归档消息带 fw_task_id，命中的任务不再渲染材料面板。
  // 同 thread 发起新申请后 materialTaskId 会变成新号，MaterialList 只认这个新号：
  // 还没上传材料时查到空即不显示，绝不回退到上一单的清单。
  const archivedTaskId = (() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      const kwargs = (
        messages[i] as { additional_kwargs?: Record<string, unknown> }
      )?.additional_kwargs;
      if (kwargs?.fw_kind === "archive") {
        return typeof kwargs.fw_task_id === "string" ? kwargs.fw_task_id : null;
      }
    }
    return null;
  })();

  const lastError = useRef<string | undefined>(undefined);
  const wasLoading = useRef(false);

  // 审单流结束（isLoading true→false）后刷新清单：上传时查到的多是「未校验」，
  // 感知层校验落库后才能拿到齐套/缺失结论。taskId 与上传时保持同一个。
  useEffect(() => {
    if (wasLoading.current && !isLoading && activeTaskId && apiUrl) {
      void fetchCheckResult(activeTaskId, apiUrl.replace(/\/+$/, ""));
    }
    wasLoading.current = isLoading;
  }, [isLoading, activeTaskId, apiUrl]);

  // 切换会话：只要「之前的 threadId 非空且发生了变化」就重置本会话状态。
  // 必须覆盖两条路径：
  //   ① 旧id → 新id（直接切会话）
  //   ② 旧id → null（点新建会话，threadId 先清空）——漏掉这条会让 activeTaskId
  //      停在旧任务，新任务上传被算到旧单、清单也显示旧单，出现「只传1份却三项齐套」。
  // 首轮 null→uuid 是新会话诞生，before 为空 → 不重置，activeTaskId 保持上传任务号，
  // 否则补件落到另一个 taskId（验收用例3 的坑）。
  const prevThreadId = useRef<string | null>(threadId);
  useEffect(() => {
    const before = prevThreadId.current;
    prevThreadId.current = threadId;
    if (before && before !== threadId) {
      setActiveTaskId(null);
      setRequestedTaskId(null);
      setCheckResult(null);
      setPendingUploads([]);
    }
  }, [threadId]);

  // 历史会话：从图状态里的 run_id 恢复任务号（材料面板要靠它查清单）。
  // 绝不再用 threadId 兜底——thread 可承载多个任务，那个号不是任务号。
  useEffect(() => {
    const restored =
      typeof stateRunId === "string" && stateRunId ? stateRunId : null;
    if (!activeTaskId && !requestedTaskId && restored && apiUrl) {
      setActiveTaskId(restored);
      void fetchCheckResult(restored, apiUrl.replace(/\/+$/, ""));
    }
  }, [stateRunId, activeTaskId, requestedTaskId, apiUrl]);

  useEffect(() => {
    if (!stream.error) {
      lastError.current = undefined;
      return;
    }
    try {
      const message = (stream.error as any).message;
      if (!message || lastError.current === message) {
        // Message has already been logged. do not modify ref, return early.
        return;
      }

      // Message is defined, and it has not been logged yet. Save it, and send the error
      lastError.current = message;
      toast.error("An error occurred. Please try again.", {
        description: (
          <p>
            <strong>Error:</strong> <code>{message}</code>
          </p>
        ),
        richColors: true,
        closeButton: true,
      });
    } catch {
      // no-op
    }
  }, [stream.error]);

  // TODO: this should be part of the useStream hook
  const prevMessageLength = useRef(0);
  useEffect(() => {
    if (
      messages.length !== prevMessageLength.current &&
      messages?.length &&
      messages[messages.length - 1].type === "ai"
    ) {
      setFirstTokenReceived(true);
    }

    prevMessageLength.current = messages.length;
  }, [messages]);

  // 查最新校验结果：上传后先看「哪些必传/未校验」，审单结束再刷新拿结论
  const fetchCheckResult = async (taskId: string, base: string) => {
    if (!taskId) return;
    try {
      setCheckLoading(true);
      const res = await authFetch(
        `${base}/perception/tasks/${encodeURIComponent(taskId)}/check-results`,
      );
      const json = await res.json();
      if (json.ok) setCheckResult(json as CheckResult);
    } catch {
      // 清单是辅助信息，拉取失败不阻断上传/审单
    } finally {
      setCheckLoading(false);
    }
  };

  const uploadFiles = async (files: File[]) => {
    if (!files.length) return;
    const base = (apiUrl || "").replace(/\/+$/, "");
    if (!base) {
      toast.error("未配置后端地址", {
        description: "请检查 NEXT_PUBLIC_API_URL 或 URL 上的 apiUrl 参数",
      });
      return;
    }
    setUploading(true);
    const fd = new FormData();
    // thread 只是会话容器，不再当任务号。优先用「发起新申请」指定的号，
    // 其次沿用当前任务（补件），最后才生成新号——绝不用 threadId 兜底。
    const stateRunIdValue =
      typeof stateRunId === "string" && stateRunId ? stateRunId : null;
    const taskId =
      requestedTaskId ?? activeTaskId ?? stateRunIdValue ?? `TASK-${uuidv4().slice(0, 8)}`;
    setActiveTaskId(taskId);
    setRequestedTaskId(null);          // 新任务号已被消费，本次上传后归位
    fd.append("task_id", taskId);
    files.forEach((f) => fd.append("files", f));
    try {
      const res = await authFetch(`${base}/perception/upload`, {
        method: "POST",
        body: fd,
      });
      const json = await res.json();
      if (!json.ok) throw new Error(json.error ?? "上传失败");
      const items: UploadItem[] = json.items ?? [];
      setPendingUploads((prev) => [...prev, ...items]);
      void fetchCheckResult(taskId, base);
      if (json.skipped?.length) {
        toast.warning(`${json.skipped.length} 个文件未接收`, {
          description: json.skipped
            .map((s: { filename: string; reason: string }) => `${s.filename}: ${s.reason}`)
            .join("；"),
        });
      }
      const dup = items.filter((i) => i.duplicate).length;
      if (dup) {
        toast.info(`${dup} 份材料内容重复，已按同一份登记`);
      }
    } catch (e) {
      toast.error("登记失败", {
        description: e instanceof Error ? e.message : "请确认后端已启动（2024 端口）",
      });
    } finally {
      setUploading(false);
    }
  };

  const handleDrop = (e: DragEvent) => {
    e.preventDefault();
    setIsDragging(false);
    void uploadFiles(Array.from(e.dataTransfer.files ?? []));
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    const hasFiles = pendingUploads.length > 0;
    if ((!input.trim() && !hasFiles) || isLoading) return;
    setFirstTokenReceived(false);

    const content =
      input.trim() || `上传材料 ${pendingUploads.length} 份，请登记并核验齐套性`;
    const newHumanMessage: Message = {
      id: uuidv4(),
      type: "human",
      content,
    };

    const toolMessages = ensureToolCallsHaveResponses(stream.messages);
    stream.submit(
      {
        messages: [...toolMessages, newHumanMessage],
        // 只有带了上传才写 uploads，避免把上一轮的残留又送一遍
        ...(hasFiles ? { uploads: pendingUploads } : {}),
        // 显式新任务号：同 thread 内点「发起新申请」后带上，后端据此全量 reset
        ...(requestedTaskId ? { requested_task_id: requestedTaskId } : {}),
      },
      {
        streamMode: ["values"],
        optimisticValues: (prev) => ({
          ...prev,
          messages: [
            ...(prev.messages ?? []),
            ...toolMessages,
            newHumanMessage,
          ],
        }),
      },
    );

    setInput("");
    setPendingUploads([]);
    setRequestedTaskId(null);          // 已随本次提交送出，消费掉
  };

  // 同一会话内发起新申请：不换 thread，只生成一个新任务号，下次提交时带给后端。
  const handleNewTask = () => {
    if (isLoading) return;
    const newId = `TASK-${uuidv4().slice(0, 8)}`;
    setRequestedTaskId(newId);
    setActiveTaskId(newId);
    setPendingUploads([]);
    setCheckResult(null);
    setInput("");
    toast.info("已发起新申请", {
      description: `任务号 ${newId}；上传材料后开始审单`,
    });
  };

  const handleRegenerate = (
    parentCheckpoint: Checkpoint | null | undefined,
  ) => {
    // Do this so the loading state is correct
    prevMessageLength.current = prevMessageLength.current - 1;
    setFirstTokenReceived(false);
    stream.submit(undefined, {
      checkpoint: parentCheckpoint,
      streamMode: ["values"],
    });
  };

  const chatStarted = !!threadId || !!messages.length;
  const hasNoAIOrToolMessages = !messages.find(
    (m) => m.type === "ai" || m.type === "tool",
  );

  return (
    <div className="flex w-full h-screen overflow-hidden">
      <div className="relative lg:flex hidden">
        <motion.div
          className="absolute h-full border-r bg-white overflow-hidden z-20"
          style={{ width: 300 }}
          animate={
            isLargeScreen
              ? { x: chatHistoryOpen ? 0 : -300 }
              : { x: chatHistoryOpen ? 0 : -300 }
          }
          initial={{ x: -300 }}
          transition={
            isLargeScreen
              ? { type: "spring", stiffness: 300, damping: 30 }
              : { duration: 0 }
          }
        >
          <div className="relative h-full" style={{ width: 300 }}>
            <ThreadHistory />
          </div>
        </motion.div>
      </div>
      <motion.div
        className={cn(
          "flex-1 flex flex-col min-w-0 overflow-hidden relative",
          !chatStarted && "grid-rows-[1fr]",
        )}
        layout={isLargeScreen}
        animate={{
          marginLeft: chatHistoryOpen ? (isLargeScreen ? 300 : 0) : 0,
          width: chatHistoryOpen
            ? isLargeScreen
              ? "calc(100% - 300px)"
              : "100%"
            : "100%",
        }}
        transition={
          isLargeScreen
            ? { type: "spring", stiffness: 300, damping: 30 }
            : { duration: 0 }
        }
      >
        {!chatStarted && (
          <div className="absolute top-0 left-0 w-full flex items-center justify-between gap-3 p-2 pl-4 z-10">
            <div>
              {(!chatHistoryOpen || !isLargeScreen) && (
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
              )}
            </div>
            <div className="absolute top-2 right-4 flex items-center gap-2">
              {/* 登录后欢迎页也要能看到身份与账号管理——不能等开聊才出现 */}
              <UserMenu apiUrl={(apiUrl || "").replace(/\/+$/, "")} />
              <OpenGitHubRepo />
            </div>
          </div>
        )}
        {chatStarted && (
          <div className="flex items-center justify-between gap-3 p-2 z-10 relative">
            <div className="flex items-center justify-start gap-2 relative">
              <div className="absolute left-0 z-10">
                {(!chatHistoryOpen || !isLargeScreen) && (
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
                )}
              </div>
              <motion.button
                className="flex gap-2 items-center cursor-pointer"
                onClick={() => setThreadId(null)}
                animate={{
                  marginLeft: !chatHistoryOpen ? 48 : 0,
                }}
                transition={{
                  type: "spring",
                  stiffness: 300,
                  damping: 30,
                }}
              >
                <LangGraphLogoSVG width={32} height={32} />
                <span className="text-xl font-semibold tracking-tight">
                  {displayTitle}
                </span>
              </motion.button>
            </div>

            <div className="flex items-center gap-4">
              <UserMenu apiUrl={(apiUrl || "").replace(/\/+$/, "")} />
              <OpenInStudioButton
                variant="ghost"
                size="sm"
                className="gap-1 text-gray-600"
              >
                <ExternalLink className="size-4" />
                Studio
              </OpenInStudioButton>
              <div className="flex items-center">
                <OpenGitHubRepo />
              </div>
            </div>

            <div className="absolute inset-x-0 top-full h-5 bg-gradient-to-b from-background to-background/0" />
          </div>
        )}

        <StickToBottom className="relative flex-1 overflow-hidden">
          <StickyToBottomContent
            className={cn(
              "absolute px-4 inset-0 overflow-y-scroll [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-300 [&::-webkit-scrollbar-track]:bg-transparent",
              !chatStarted && "flex flex-col items-stretch mt-[25vh]",
              chatStarted && "grid grid-rows-[1fr_auto]",
            )}
            contentClassName="pt-8 pb-16  max-w-3xl mx-auto flex flex-col gap-4 w-full"
            content={
              <>
                {messages
                  .filter((m) => !m.id?.startsWith(DO_NOT_RENDER_ID_PREFIX))
                  .map((message, index) =>
                    message.type === "human" ? (
                      <HumanMessage
                        key={message.id || `${message.type}-${index}`}
                        message={message}
                        isLoading={isLoading}
                      />
                    ) : (
                      <AssistantMessage
                        key={message.id || `${message.type}-${index}`}
                        message={message}
                        isLoading={isLoading}
                        handleRegenerate={handleRegenerate}
                        onNewTask={handleNewTask}
                      />
                    ),
                  )}
                {/* Special rendering case where there are no AI/tool messages, but there is an interrupt.
                    We need to render it outside of the messages list, since there are no messages to render */}
                {hasNoAIOrToolMessages && !!stream.interrupt && (
                  <AssistantMessage
                    key="interrupt-msg"
                    message={undefined}
                    isLoading={isLoading}
                    handleRegenerate={handleRegenerate}
                    onNewTask={handleNewTask}
                  />
                )}
                {isLoading && !firstTokenReceived && (
                  <AssistantMessageLoading />
                )}
              </>
            }
            footer={
              <div className="sticky flex flex-col items-center gap-8 bottom-0 bg-white">
                {!chatStarted && (
                  <div className="flex flex-col items-center gap-2">
                    <div className="flex items-center gap-3">
                      <LangGraphLogoSVG className="h-8 flex-shrink-0" />
                      <h1 className="text-2xl font-semibold tracking-tight text-[#1A1A1A]">
                        {displayTitle}
                      </h1>
                    </div>
                    <p className="text-center text-sm text-[#5F6368]">
                      {assistantId === "order_review"
                        ? "把合同、发票等材料拖进下方输入框，或点「上传材料」开始审单"
                        : "输入消息开始对话"}
                    </p>
                  </div>
                )}

                <ScrollToBottom className="absolute bottom-full left-1/2 -translate-x-1/2 mb-4 animate-in fade-in-0 zoom-in-95" />

                <div
                  onDragOver={(e) => {
                    e.preventDefault();
                    if (!isDragging) setIsDragging(true);
                  }}
                  onDragLeave={() => setIsDragging(false)}
                  onDrop={handleDrop}
                  className={cn(
                    "relative z-10 mx-auto mb-8 w-full max-w-3xl overflow-hidden rounded-2xl border border-[#DADCE0] bg-white shadow-[0_1px_2px_rgba(16,24,40,0.04),0_12px_30px_-20px_rgba(26,115,232,0.35)] transition-all",
                    "focus-within:border-[#1A73E8]/50 focus-within:ring-4 focus-within:ring-[#1A73E8]/10",
                    isDragging && "border-[#1A73E8] ring-4 ring-[#1A73E8]/15",
                  )}
                >
                  {isDragging && (
                    <div className="pointer-events-none absolute inset-0 z-20 flex flex-col items-center justify-center gap-1 rounded-2xl bg-white/95 backdrop-blur-sm">
                      <div className="flex size-10 items-center justify-center rounded-xl bg-[#E8F0FE] text-[#1A73E8]">
                        <UploadCloud className="size-5" />
                      </div>
                      <p className="text-sm font-medium text-[#1452CC]">
                        松开即登记到本次审单
                      </p>
                      <p className="text-xs text-[#5F6368]">
                        PDF / OFD / XML / 图片 / Office，单份不超过 20 MB
                      </p>
                    </div>
                  )}

                  <form
                    onSubmit={handleSubmit}
                    className="grid grid-rows-[auto_1fr_auto]"
                  >
                    {/* 待提交附件：逐份显示文件名与识别类型，可单份移除，不再只给一个数字 */}
                    {pendingUploads.length > 0 && (
                      <div className="border-b border-[#E8EAED] bg-[#F7FAFF] px-3 pt-2.5 pb-2">
                        <div className="mb-1.5 flex items-center justify-between gap-2">
                          <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-[#5F6368]">
                            <span className="shrink-0 font-medium">
                              本次材料{" "}
                              <span className="tabular-nums text-[#1A73E8]">
                                {pendingUploads.length}
                              </span>{" "}
                              份
                            </span>
                            {checkLoading && (
                              <LoaderCircle className="size-3 shrink-0 animate-spin text-[#1A73E8]" />
                            )}
                            {checkResult && (
                              <span
                                className={cn(
                                  "inline-flex shrink-0 items-center rounded-full px-1.5 py-0.5 font-medium",
                                  checkResult.status === "齐套"
                                    ? "bg-[#E6F4EA] text-[#34A853]"
                                    : checkResult.status === "未校验"
                                      ? "bg-[#F5F5F5] text-[#5F6368]"
                                      : "bg-[#FEF3E0] text-[#E87400]",
                                )}
                              >
                                {checkResult.status}
                              </span>
                            )}
                          </div>
                          <button
                            type="button"
                            onClick={() => setPendingUploads([])}
                            className="shrink-0 text-[11px] text-[#5F6368] underline-offset-2 hover:text-[#1452CC] hover:underline"
                          >
                            全部清空
                          </button>
                        </div>
                        <div className="flex max-h-[96px] flex-wrap gap-1.5 overflow-y-auto">
                          {pendingUploads.map((f, i) => (
                            <span
                              key={f.material_id || `${f.filename}-${i}`}
                              title={`${f.filename}${
                                MATERIAL_LABELS[f.material_type ?? ""]
                                  ? ` · ${MATERIAL_LABELS[f.material_type ?? ""]}`
                                  : ""
                              }`}
                              className={cn(
                                "group inline-flex max-w-[260px] items-center gap-1 rounded-full border border-[#E3E8EF] bg-white py-1 pr-1 pl-2 text-[11px] text-[#353841] transition-colors hover:border-[#C9D8F2]",
                              )}
                            >
                              <FileText className="size-3 shrink-0 text-[#1A73E8]" />
                              <span className="truncate">{f.filename}</span>
                              {MATERIAL_LABELS[f.material_type ?? ""] && (
                                <span className="shrink-0 rounded bg-[#E8F0FE] px-1 py-0.5 text-[10px] font-medium text-[#1452CC]">
                                  {MATERIAL_LABELS[f.material_type ?? ""]}
                                </span>
                              )}
                              {f.duplicate && (
                                <span className="shrink-0 rounded bg-[#FEF3E0] px-1 py-0.5 text-[10px] text-[#E87400]">
                                  重复
                                </span>
                              )}
                              <button
                                type="button"
                                aria-label="从本次提交中移除"
                                title="从本次提交中移除（原件已落库，保留审计）"
                                onClick={() =>
                                  setPendingUploads((prev) =>
                                    prev.filter((_, idx) => idx !== i),
                                  )
                                }
                                className="grid size-4 shrink-0 place-items-center rounded-full text-[#9AA0A6] transition-colors hover:bg-[#FCE8E6] hover:text-[#DC3535]"
                              >
                                <X className="size-3" />
                              </button>
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {/* 已登记材料：改类型 / 单份重解析。待提交附件在下面单独一块，
                        两者不同时出现，避免同一份文件在界面上显示两遍 */}
                    {pendingUploads.length === 0
                      && !(archivedTaskId && archivedTaskId === materialTaskId) && (
                      <MaterialList
                        taskId={materialTaskId}
                        threadId={threadId}
                        apiUrl={apiUrl}
                      />
                    )}

                    <textarea
                      value={input}
                      onChange={(e) => setInput(e.target.value)}
                      onKeyDown={(e) => {
                        if (
                          e.key === "Enter" &&
                          !e.shiftKey &&
                          !e.metaKey &&
                          !e.nativeEvent.isComposing
                        ) {
                          e.preventDefault();
                          const el = e.target as HTMLElement | undefined;
                          const form = el?.closest("form");
                          form?.requestSubmit();
                        }
                      }}
                      placeholder="输入消息，或把材料拖进来…"
                      className="max-h-56 min-h-[52px] w-full resize-none field-sizing-content border-none bg-transparent px-4 pt-3.5 pb-0 text-[15px] leading-6 text-[#353841] shadow-none ring-0 outline-none placeholder:text-[#9AA0A6] focus:outline-none focus:ring-0"
                    />

                    <div className="flex flex-wrap items-center justify-between gap-2 px-3 pt-2 pb-2.5">
                      <div className="flex min-w-0 flex-wrap items-center gap-2">
                        {/* 上传材料：蓝色胶囊快捷入口，右侧徽标是待提交份数 */}
                        <label
                          className={cn(
                            "inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-[#D6E4FB] bg-[#E8F0FE] px-3 py-1.5 text-xs font-medium text-[#1452CC] transition-colors",
                            "hover:border-[#1A73E8]/40 hover:bg-[#DCE8FC]",
                            uploading && "pointer-events-none opacity-70",
                          )}
                        >
                          {uploading ? (
                            <LoaderCircle className="size-3.5 animate-spin" />
                          ) : (
                            <Paperclip className="size-3.5" />
                          )}
                          {uploading ? "上传中…" : "上传材料"}
                          <input
                            type="file"
                            multiple
                            className="hidden"
                            onChange={(e) => {
                              void uploadFiles(Array.from(e.target.files ?? []));
                              e.target.value = "";
                            }}
                          />
                        </label>

                        <div className="flex items-center gap-1.5">
                          <span className="mr-0.5 h-4 w-px bg-[#E8EAED]" />
                          <Switch
                            id="render-tool-calls"
                            checked={hideToolCalls ?? false}
                            onCheckedChange={setHideToolCalls}
                            className="scale-90"
                          />
                          <Label
                            htmlFor="render-tool-calls"
                            className="cursor-pointer text-[11px] font-normal text-[#5F6368]"
                          >
                            隐藏工具调用
                          </Label>
                        </div>
                      </div>

                      {stream.isLoading ? (
                        <Button
                          key="stop"
                          variant="outline"
                          onClick={() => stream.stop()}
                          className="gap-1.5 rounded-full border-[#DADCE0] text-[#353841] hover:bg-[#E8F0FE] hover:text-[#1452CC]"
                        >
                          <Square className="size-3.5 fill-current" />
                          停止生成
                        </Button>
                      ) : (
                        <Button
                          type="submit"
                          variant="brand"
                          className="gap-1.5 rounded-full px-4"
                          disabled={
                            isLoading ||
                            (!input.trim() && pendingUploads.length === 0) ||
                            uploading
                          }
                        >
                          <Send className="size-4" />
                          发送
                        </Button>
                      )}
                    </div>
                  </form>
                </div>
              </div>
            }
          />
        </StickToBottom>
      </motion.div>
    </div>
  );
}
