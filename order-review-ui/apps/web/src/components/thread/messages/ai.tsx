/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-10
 */

import { parsePartialJson } from "@langchain/core/output_parsers";
import { useStreamContext } from "@/providers/Stream";
import { AIMessage, Checkpoint, Message } from "@langchain/langgraph-sdk";
import { getContentString } from "../utils";
import { BranchSwitcher, CommandBar } from "./shared";
import { MarkdownText } from "../markdown-text";
import { LoadExternalComponent } from "@langchain/langgraph-sdk/react-ui";
import { cn } from "@/lib/utils";
import { ToolCalls, ToolResult } from "./tool-calls";
import { MessageContentComplex } from "@langchain/core/messages";
import { Fragment } from "react/jsx-runtime";
import { isAgentInboxInterruptSchema } from "@/lib/agent-inbox-interrupt";
import { ThreadView } from "../agent-inbox";
import { useQueryState, parseAsBoolean } from "nuqs";
import { GenericInterruptView } from "./generic-interrupt";
import { ChecklistConfirmView } from "./checklist-confirm-view";
import { WriteApprovalView } from "./write-approval-view";
import { AlignReviewView } from "./align-review-view";
import { HumanInterrupt } from "@langchain/langgraph/prebuilt";
import { Button } from "@/components/ui/button";
import { FilePlus2 } from "lucide-react";

function interruptAction(value: unknown): string | undefined {
  const obj = Array.isArray(value) ? value[0] : value;
  return (obj as HumanInterrupt | undefined)?.action_request?.action;
}

function isChecklistConfirm(value: unknown): value is HumanInterrupt {
  return interruptAction(value) === "confirm_checklist";
}

function isWriteApproval(value: unknown): value is HumanInterrupt {
  return interruptAction(value) === "approve_write";
}

/** 理解层语义对齐复核卡口（align_review）。
 *  主体归属与角色分配对不齐时挂起，人确认后本单继续做风险审核。 */
function isAlignReview(value: unknown): value is HumanInterrupt {
  return interruptAction(value) === "align_review";
}

/** 归档消息：后端在 archive 节点的 AIMessage 上打 fw_kind=archive 标记。
 *  只有归档消息就地渲染「发起新申请」按钮——避免顶部常驻按钮诱导审单员
 *  在原会话续办已归档任务。 */
function isArchiveMessage(message: Message | undefined): boolean {
  const kwargs = (message as AIMessage | undefined)?.additional_kwargs;
  return kwargs?.fw_kind === "archive";
}

function CustomComponent({
  message,
  thread,
}: {
  message: Message;
  thread: ReturnType<typeof useStreamContext>;
}) {
  const { values } = useStreamContext();
  const customComponents = values.ui?.filter(
    (ui) => ui.metadata?.message_id === message.id,
  );

  if (!customComponents?.length) return null;
  return (
    <Fragment key={message.id}>
      {customComponents.map((customComponent) => (
        <LoadExternalComponent
          key={customComponent.id}
          stream={thread}
          message={customComponent}
          meta={{ ui: customComponent }}
        />
      ))}
    </Fragment>
  );
}

function parseAnthropicStreamedToolCalls(
  content: MessageContentComplex[],
): AIMessage["tool_calls"] {
  const toolCallContents = content.filter((c) => c.type === "tool_use" && c.id);

  return toolCallContents.map((tc) => {
    const toolCall = tc as Record<string, any>;
    let json: Record<string, any> = {};
    if (toolCall?.input) {
      try {
        json = parsePartialJson(toolCall.input) ?? {};
      } catch {
        // Pass
      }
    }
    return {
      name: toolCall.name ?? "",
      id: toolCall.id ?? "",
      args: json,
      type: "tool_call",
    };
  });
}

export function AssistantMessage({
  message,
  isLoading,
  handleRegenerate,
  onNewTask,
}: {
  message: Message | undefined;
  isLoading: boolean;
  handleRegenerate: (parentCheckpoint: Checkpoint | null | undefined) => void;
  onNewTask?: () => void;
}) {
  const content = message?.content ?? [];
  const contentString = getContentString(content);
  const [hideToolCalls] = useQueryState(
    "hideToolCalls",
    parseAsBoolean.withDefault(false),
  );

  const thread = useStreamContext();
  const isLastMessage =
    thread.messages[thread.messages.length - 1].id === message?.id;
  const hasNoAIOrToolMessages = !thread.messages.find(
    (m) => m.type === "ai" || m.type === "tool",
  );
  const meta = message ? thread.getMessagesMetadata(message) : undefined;
  const threadInterrupt = thread.interrupt;

  const parentCheckpoint = meta?.firstSeenState?.parent_checkpoint;
  const anthropicStreamedToolCalls = Array.isArray(content)
    ? parseAnthropicStreamedToolCalls(content)
    : undefined;

  const hasToolCalls =
    message &&
    "tool_calls" in message &&
    message.tool_calls &&
    message.tool_calls.length > 0;
  const toolCallsHaveContents =
    hasToolCalls &&
    message.tool_calls?.some(
      (tc) => tc.args && Object.keys(tc.args).length > 0,
    );
  const hasAnthropicToolCalls = !!anthropicStreamedToolCalls?.length;
  const isToolResult = message?.type === "tool";

  if (isToolResult && hideToolCalls) {
    return null;
  }

  return (
    <div className="flex items-start mr-auto gap-2 group">
      {isToolResult ? (
        <ToolResult message={message} />
      ) : (
        <div className="flex flex-col gap-2">
          {contentString.length > 0 && (
            <div className="py-1">
              <MarkdownText>{contentString}</MarkdownText>
            </div>
          )}

          {isArchiveMessage(message) && onNewTask && (
            <div className="mt-1 flex flex-col gap-2 rounded-lg border border-[#DADCE0] bg-[#F4F8FD] px-3 py-2.5">
              <span className="text-xs leading-5 text-[#5F6368]">
                本单已归档。继续审下一笔业务，请发起新申请并上传材料。
              </span>
              <Button
                variant="brand"
                size="sm"
                onClick={onNewTask}
                disabled={isLoading}
                className="w-fit gap-1.5"
              >
                <FilePlus2 className="size-4" />
                发起新申请
              </Button>
            </div>
          )}

          {!hideToolCalls && (
            <>
              {(hasToolCalls && toolCallsHaveContents && (
                <ToolCalls toolCalls={message.tool_calls} />
              )) ||
                (hasAnthropicToolCalls && (
                  <ToolCalls toolCalls={anthropicStreamedToolCalls} />
                )) ||
                (hasToolCalls && <ToolCalls toolCalls={message.tool_calls} />)}
            </>
          )}

          {message && <CustomComponent message={message} thread={thread} />}
          {isAgentInboxInterruptSchema(threadInterrupt?.value) &&
            (isLastMessage || hasNoAIOrToolMessages) &&
            (isChecklistConfirm(threadInterrupt.value) ? (
              <ChecklistConfirmView interrupt={threadInterrupt.value as HumanInterrupt} />
            ) : isWriteApproval(threadInterrupt.value) ? (
              <WriteApprovalView interrupt={threadInterrupt.value as HumanInterrupt} />
            ) : isAlignReview(threadInterrupt.value) ? (
              <AlignReviewView interrupt={threadInterrupt.value as HumanInterrupt} />
            ) : (
              <ThreadView interrupt={threadInterrupt.value} />
            ))}
          {threadInterrupt?.value &&
          !isAgentInboxInterruptSchema(threadInterrupt.value) &&
          isLastMessage ? (
            <GenericInterruptView interrupt={threadInterrupt.value} />
          ) : null}
          <div
            className={cn(
              "flex gap-2 items-center mr-auto transition-opacity",
              "opacity-0 group-focus-within:opacity-100 group-hover:opacity-100",
            )}
          >
            <BranchSwitcher
              branch={meta?.branch}
              branchOptions={meta?.branchOptions}
              onSelect={(branch) => thread.setBranch(branch)}
              isLoading={isLoading}
            />
            <CommandBar
              content={contentString}
              isLoading={isLoading}
              isAiMessage={true}
              handleRegenerate={() => handleRegenerate(parentCheckpoint)}
            />
          </div>
        </div>
      )}
    </div>
  );
}

export function AssistantMessageLoading() {
  return (
    <div className="flex items-start mr-auto gap-2">
      <div className="flex items-center gap-1 rounded-2xl bg-muted px-4 py-2 h-8">
        <div className="w-1.5 h-1.5 rounded-full bg-foreground/50 animate-[pulse_1.5s_ease-in-out_infinite]"></div>
        <div className="w-1.5 h-1.5 rounded-full bg-foreground/50 animate-[pulse_1.5s_ease-in-out_0.5s_infinite]"></div>
        <div className="w-1.5 h-1.5 rounded-full bg-foreground/50 animate-[pulse_1.5s_ease-in-out_1s_infinite]"></div>
      </div>
    </div>
  );
}
