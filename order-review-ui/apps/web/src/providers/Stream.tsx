/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-08-06
 */

import React, {
  createContext,
  useContext,
  ReactNode,
  useRef,
  useState,
  useEffect,
} from "react";
import { useStream } from "@langchain/langgraph-sdk/react";
import { type Message } from "@langchain/langgraph-sdk";
import {
  uiMessageReducer,
  type UIMessage,
  type RemoveUIMessage,
} from "@langchain/langgraph-sdk/react-ui";
import { useQueryState } from "nuqs";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { LangGraphLogoSVG } from "@/components/icons/langgraph";
import { Label } from "@/components/ui/label";
import { ArrowRight, FileQuestion, Plus } from "lucide-react";
import { PasswordInput } from "@/components/ui/password-input";
import { getApiKey } from "@/lib/api-key";
import { AUTH_CHANGED_EVENT } from "@/lib/auth";
import { AuthGate } from "./auth-gate";
import { useThreads } from "./Thread";
import { toast } from "sonner";

export type StateType = { messages: Message[]; ui?: UIMessage[] };

const useTypedStream = useStream<
  StateType,
  {
    UpdateType: {
      messages?: Message[] | Message | string;
      ui?: (UIMessage | RemoveUIMessage)[] | UIMessage | RemoveUIMessage;
    };
    CustomEventType: UIMessage | RemoveUIMessage;
  }
>;

type StreamContextType = ReturnType<typeof useTypedStream>;
const StreamContext = createContext<StreamContextType | undefined>(undefined);

async function sleep(ms = 4000) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function checkGraphStatus(
  apiUrl: string,
  apiKey: string | null,
): Promise<boolean> {
  try {
    const res = await fetch(`${apiUrl}/info`, {
      ...(apiKey && {
        headers: {
          "X-Api-Key": apiKey,
        },
      }),
    });

    return res.ok;
  } catch (e) {
    console.error(e);
    return false;
  }
}

const StreamInner = ({
  children,
  apiKey,
  apiUrl,
  assistantId,
  threadId,
  setThreadId,
}: {
  children: ReactNode;
  apiKey: string | null;
  apiUrl: string;
  assistantId: string;
  threadId: string | null;
  setThreadId: (id: string | null) => void;
}) => {
  const { getThreads, setThreads } = useThreads();
  const streamValue = useTypedStream({
    apiUrl,
    apiKey: apiKey ?? undefined,
    assistantId,
    threadId: threadId ?? null,
    onCustomEvent: (event, options) => {
      options.mutate((prev) => {
        const ui = uiMessageReducer(prev.ui ?? [], event);
        return { ...prev, ui };
      });
    },
    onThreadId: (id) => {
      setThreadId(id);
      // Refetch threads list when thread ID changes.
      // Wait for some seconds before fetching so we're able to get the new thread that was created.
      sleep().then(() => getThreads().then(setThreads).catch(console.error));
    },
  });

  useEffect(() => {
    checkGraphStatus(apiUrl, apiKey).then((ok) => {
      if (!ok) {
        toast.error("Failed to connect to LangGraph server", {
          description: () => (
            <p>
              Please ensure your graph is running at <code>{apiUrl}</code> and
              your API key is correctly set (if connecting to a deployed graph).
            </p>
          ),
          duration: 10000,
          richColors: true,
          closeButton: true,
        });
      }
    });
  }, [apiKey, apiUrl]);

  return (
    <StreamContext.Provider value={streamValue}>
      {children}
    </StreamContext.Provider>
  );
};

/**
 * 会话存在性预检。
 *
 * 本地 `langgraph dev` 的 checkpoint 存在内存里，靠后台线程定时 pickle 落盘
 * （`.langgraph_api/.langgraph_checkpoint.*.pckl`）。进程被强杀、或落盘线程被
 * reload 停掉后，旧 threadId 就会从后端消失。此时 useStream 会拿 URL 里的 id
 * 去拉历史，404 直接抛成整页 Runtime Error，看起来像崩了。
 *
 * 所以挂载数据流之前先探一次：探不到就给一张可点的提示卡，顺手清掉 URL 里的死 id。
 */
const StreamSession = ({
  children,
  apiKey,
  apiUrl,
  assistantId,
}: {
  children: ReactNode;
  apiKey: string | null;
  apiUrl: string;
  assistantId: string;
}) => {
  const [threadId, setThreadId] = useQueryState("threadId");
  // 只校验「首次进入页面时 URL 带来的 id」。后续新建会话、切换会话交给 useStream，
  // 否则新建那一刻 threadId 从 null 变成 id 会被误判成切换、把正在跑的流卸掉。
  const initialThreadId = useRef<string | null>(threadId ?? null);
  const [gate, setGate] = useState<"idle" | "checking" | "ok" | "missing">(
    initialThreadId.current ? "checking" : "idle",
  );

  useEffect(() => {
    const id = initialThreadId.current;
    if (!id) return;
    let cancelled = false;
    fetch(`${apiUrl}/threads/${id}`, {
      headers: apiKey ? { "X-Api-Key": apiKey } : undefined,
    })
      .then((res) => {
        if (!cancelled) setGate(res.ok ? "ok" : "missing");
      })
      .catch(() => {
        // 网络不通不在这里拦，交给原有的「连接失败」提示
        if (!cancelled) setGate("ok");
      });
    return () => {
      cancelled = true;
    };
  }, [apiUrl, apiKey]);

  if (gate === "checking") {
    return (
      <div className="flex min-h-screen w-full items-center justify-center">
        <p className="text-sm text-[#5F6368]">正在打开会话…</p>
      </div>
    );
  }

  if (gate === "missing") {
    return (
      <div className="flex min-h-screen w-full items-center justify-center p-4">
        <div className="w-full max-w-md overflow-hidden rounded-xl border border-[#DADCE0] bg-white">
          <div className="h-1 w-full bg-[#2568FF]" />
          <div className="flex flex-col gap-4 p-6">
            <div className="flex items-start gap-3">
              <span className="mt-0.5 flex size-9 shrink-0 items-center justify-center rounded-lg bg-[#E8F0FE] text-[#1A73E8]">
                <FileQuestion className="size-5" />
              </span>
              <div>
                <h2 className="text-base font-semibold text-[#1A1A1A]">
                  这个会话不存在
                </h2>
                <p className="mt-1 text-sm leading-6 text-[#5F6368]">
                  它可能已被清理，或后端在本地开发中重启过（未落盘的会话会丢失）。
                </p>
              </div>
            </div>
            <p className="flex flex-wrap items-center gap-1.5 rounded-lg bg-[#F4F8FD] px-3 py-2 text-[11px] text-[#5F6368]">
              会话号
              <code className="font-mono text-[#353841]">
                {initialThreadId.current}
              </code>
            </p>
            <div className="flex justify-end gap-2">
              <Button
                variant="outline"
                onClick={() => setGate("ok")}
                className="border-[#DADCE0]"
              >
                仍然打开
              </Button>
              <Button
                variant="brand"
                onClick={() => {
                  initialThreadId.current = null;
                  setThreadId(null);
                  setGate("idle");
                }}
              >
                <Plus className="size-4" />
                新建会话
              </Button>
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <StreamInner
      apiKey={apiKey}
      apiUrl={apiUrl}
      assistantId={assistantId}
      threadId={threadId ?? null}
      setThreadId={setThreadId}
    >
      {children}
    </StreamInner>
  );
};

// Default values for the form
const DEFAULT_API_URL = "http://localhost:2024";
const DEFAULT_ASSISTANT_ID = "agent";

export const StreamProvider: React.FC<{ children: ReactNode }> = ({
  children,
}) => {
  // Get environment variables
  const envApiUrl: string | undefined = process.env.NEXT_PUBLIC_API_URL;
  const envAssistantId: string | undefined =
    process.env.NEXT_PUBLIC_ASSISTANT_ID;
  const envApiKey: string | undefined =
    process.env.NEXT_PUBLIC_LANGSMITH_API_KEY;

  // Use URL params with env var fallbacks
  const [apiUrl, setApiUrl] = useQueryState("apiUrl", {
    defaultValue: envApiUrl || "",
  });
  const [assistantId, setAssistantId] = useQueryState("assistantId", {
    defaultValue: envAssistantId || "",
  });

  // For API key, use localStorage with env var fallback
  const [apiKey, _setApiKey] = useState(() => {
    const storedKey = getApiKey();
    return storedKey || envApiKey || "";
  });

  // 登录/登出发生在 AuthGate 里（写的是同一个 localStorage 键），但这个组件
  // 不会因此重渲染——不监听身份变化，登录后的 SDK 请求会一直裸奔 401。
  useEffect(() => {
    const sync = () => _setApiKey(getApiKey() || envApiKey || "");
    window.addEventListener(AUTH_CHANGED_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(AUTH_CHANGED_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, [envApiKey]);

  const setApiKey = (key: string) => {
    window.localStorage.setItem("lg:chat:apiKey", key);
    _setApiKey(key);
  };

  // Determine final values to use, prioritizing URL params then env vars
  const finalApiUrl = apiUrl || envApiUrl;
  const finalAssistantId = assistantId || envAssistantId;

  // 审单图用产品名，原始对话 Agent 维持脚手架原名，避免两条产品线互相串文案
  const isReviewAssistant = finalAssistantId === "order_review";
  const displayTitle = isReviewAssistant ? "锋卫审单Agent" : "Agent Chat";

  // If we're missing any required values, show the form
  if (!finalApiUrl || !finalAssistantId) {
    return (
      <div className="flex items-center justify-center min-h-screen w-full p-4">
        <div className="animate-in fade-in-0 zoom-in-95 flex flex-col border bg-background shadow-lg rounded-lg max-w-3xl">
          <div className="flex flex-col gap-2 mt-14 p-6 border-b">
            <div className="flex items-start flex-col gap-2">
              <LangGraphLogoSVG className="h-7" />
              <h1 className="text-xl font-semibold tracking-tight">
                {displayTitle}
              </h1>
            </div>
            <p className="text-muted-foreground">
              {isReviewAssistant
                ? "欢迎使用锋卫审单Agent！开始前请先填写部署地址与图 ID。"
                : "Welcome to Agent Chat! Before you get started, you need to enter the URL of the deployment and the assistant / graph ID."}
            </p>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();

              const form = e.target as HTMLFormElement;
              const formData = new FormData(form);
              const apiUrl = formData.get("apiUrl") as string;
              const assistantId = formData.get("assistantId") as string;
              const apiKey = formData.get("apiKey") as string;

              setApiUrl(apiUrl);
              setApiKey(apiKey);
              setAssistantId(assistantId);

              form.reset();
            }}
            className="flex flex-col gap-6 p-6 bg-muted/50"
          >
            <div className="flex flex-col gap-2">
              <Label htmlFor="apiUrl">
                Deployment URL<span className="text-rose-500">*</span>
              </Label>
              <p className="text-muted-foreground text-sm">
                This is the URL of your LangGraph deployment. Can be a local, or
                production deployment.
              </p>
              <Input
                id="apiUrl"
                name="apiUrl"
                className="bg-background"
                defaultValue={apiUrl || DEFAULT_API_URL}
                required
              />
            </div>

            <div className="flex flex-col gap-2">
              <Label htmlFor="assistantId">
                Assistant / Graph ID<span className="text-rose-500">*</span>
              </Label>
              <p className="text-muted-foreground text-sm">
                This is the ID of the graph (can be the graph name), or
                assistant to fetch threads from, and invoke when actions are
                taken.
              </p>
              <Input
                id="assistantId"
                name="assistantId"
                className="bg-background"
                defaultValue={assistantId || DEFAULT_ASSISTANT_ID}
                required
              />
            </div>

            <div className="flex flex-col gap-2">
              <Label htmlFor="apiKey">LangSmith API Key</Label>
              <p className="text-muted-foreground text-sm">
                This is <strong>NOT</strong> required if using a local LangGraph
                server. This value is stored in your browser's local storage and
                is only used to authenticate requests sent to your LangGraph
                server.
              </p>
              <PasswordInput
                id="apiKey"
                name="apiKey"
                defaultValue={apiKey ?? ""}
                className="bg-background"
                placeholder="lsv2_pt_..."
              />
            </div>

            <div className="flex justify-end mt-2">
              <Button type="submit" size="lg">
                Continue
                <ArrowRight className="size-5" />
              </Button>
            </div>
          </form>
        </div>
      </div>
    );
  }

  return (
    <AuthGate apiUrl={finalApiUrl}>
      <StreamSession apiKey={apiKey} apiUrl={apiUrl} assistantId={assistantId}>
        {children}
      </StreamSession>
    </AuthGate>
  );
};

// Create a custom hook to use the context
export const useStreamContext = (): StreamContextType => {
  const context = useContext(StreamContext);
  if (context === undefined) {
    throw new Error("useStreamContext must be used within a StreamProvider");
  }
  return context;
};

export default StreamContext;
