"use client";

/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-05
 */

import "./markdown-styles.css";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import rehypeKatex from "rehype-katex";
import remarkMath from "remark-math";
import { FC, memo, useState, useMemo } from "react";
import {
  CheckIcon,
  CopyIcon,
  CircleCheck,
  CircleX,
  CircleAlert,
  CircleMinus,
  CircleDashed,
} from "lucide-react";
import { useQueryState, parseAsString } from "nuqs";
import { SyntaxHighlighter } from "@/components/thread/syntax-highlighter";

import { TooltipIconButton } from "@/components/thread/tooltip-icon-button";
import { cn } from "@/lib/utils";

import "katex/dist/katex.min.css";

interface CodeHeaderProps {
  language?: string;
  code: string;
}

const useCopyToClipboard = ({
  copiedDuration = 3000,
}: {
  copiedDuration?: number;
} = {}) => {
  const [isCopied, setIsCopied] = useState<boolean>(false);

  const copyToClipboard = (value: string) => {
    if (!value) return;

    navigator.clipboard.writeText(value).then(() => {
      setIsCopied(true);
      setTimeout(() => setIsCopied(false), copiedDuration);
    });
  };

  return { isCopied, copyToClipboard };
};

const CodeHeader: FC<CodeHeaderProps> = ({ language, code }) => {
  const { isCopied, copyToClipboard } = useCopyToClipboard();
  const onCopy = () => {
    if (!code || isCopied) return;
    copyToClipboard(code);
  };

  return (
    <div className="flex items-center justify-between gap-4 rounded-t-lg bg-zinc-900 px-4 py-2 text-sm font-semibold text-white">
      <span className="lowercase [&>span]:text-xs">{language}</span>
      <TooltipIconButton tooltip="Copy" onClick={onCopy}>
        {!isCopied && <CopyIcon />}
        {isCopied && <CheckIcon />}
      </TooltipIconButton>
    </div>
  );
};

// 齐套清单「结论」列：结论词 → 图标 + 配色（与输入框卡片同一套语义色）。
// 只在单元格文本**精确等于**结论词时才渲染，避免误伤其他 Markdown 表格。
const CONCLUSION_ICON = {
  齐套: { Icon: CircleCheck, cls: "text-emerald-600" },
  缺失: { Icon: CircleX, cls: "text-red-600" },
  无效: { Icon: CircleX, cls: "text-red-600" },
  待确认: { Icon: CircleAlert, cls: "text-amber-600" },
  未校验: { Icon: CircleDashed, cls: "text-muted-foreground" },
  不适用: { Icon: CircleMinus, cls: "text-muted-foreground/60" },
} as const;

// 从 td 的 children 里取纯文本（react-markdown 传字符串或字符串数组）
const cellText = (node: unknown): string => {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(cellText).join("");
  return "";
};

const defaultComponents: any = {
  h1: ({ className, ...props }: { className?: string }) => (
    <h1
      className={cn(
        "mb-8 scroll-m-20 text-4xl font-extrabold tracking-tight last:mb-0",
        className,
      )}
      {...props}
    />
  ),
  h2: ({ className, ...props }: { className?: string }) => (
    <h2
      className={cn(
        "mb-4 mt-8 scroll-m-20 text-3xl font-semibold tracking-tight first:mt-0 last:mb-0",
        className,
      )}
      {...props}
    />
  ),
  h3: ({ className, ...props }: { className?: string }) => (
    <h3
      className={cn(
        "mb-4 mt-6 scroll-m-20 text-2xl font-semibold tracking-tight first:mt-0 last:mb-0",
        className,
      )}
      {...props}
    />
  ),
  h4: ({ className, ...props }: { className?: string }) => (
    <h4
      className={cn(
        "mb-4 mt-6 scroll-m-20 text-xl font-semibold tracking-tight first:mt-0 last:mb-0",
        className,
      )}
      {...props}
    />
  ),
  h5: ({ className, ...props }: { className?: string }) => (
    <h5
      className={cn(
        "my-4 text-lg font-semibold first:mt-0 last:mb-0",
        className,
      )}
      {...props}
    />
  ),
  h6: ({ className, ...props }: { className?: string }) => (
    <h6
      className={cn("my-4 font-semibold first:mt-0 last:mb-0", className)}
      {...props}
    />
  ),
  p: ({ className, ...props }: { className?: string }) => (
    <p
      className={cn("mb-5 mt-5 leading-7 first:mt-0 last:mb-0", className)}
      {...props}
    />
  ),
  a: ({ className, ...props }: { className?: string }) => (
    <a
      className={cn(
        "text-primary font-medium underline underline-offset-4",
        className,
      )}
      {...props}
    />
  ),
  blockquote: ({ className, ...props }: { className?: string }) => (
    <blockquote className={cn("border-l-2 pl-6", className)} {...props} />
  ),
  ul: ({ className, ...props }: { className?: string }) => (
    <ul
      className={cn("my-5 ml-6 list-disc [&>li]:mt-2", className)}
      {...props}
    />
  ),
  ol: ({ className, ...props }: { className?: string }) => (
    <ol
      className={cn("my-5 ml-6 list-decimal [&>li]:mt-2", className)}
      {...props}
    />
  ),
  hr: ({ className, ...props }: { className?: string }) => (
    <hr className={cn("my-5 border-b", className)} {...props} />
  ),
  // 表格：外层容器负责圆角、描边与横向滚动；表头/斑马纹等配色
  // 统一由 markdown-styles.css 定义（那里是唯一权威来源）。
  table: ({ className, node, ...props }: any) => (
    <div className="my-5 w-full overflow-hidden rounded-xl border border-[#DADCE0]">
      <div className="w-full overflow-x-auto">
        <table
          className={cn("w-full border-separate border-spacing-0", className)}
          {...props}
        />
      </div>
    </div>
  ),
  th: ({ className, ...props }: { className?: string }) => (
    <th className={cn(className)} {...props} />
  ),
  td: ({
    className,
    children,
    ...props
  }: {
    className?: string;
    children?: React.ReactNode;
  }) => {
    const text = cellText(children).trim();
    const meta = CONCLUSION_ICON[text as keyof typeof CONCLUSION_ICON];
    return (
      <td
        className={cn(
          "px-4 py-2 text-left [&[align=center]]:text-center [&[align=right]]:text-right",
          className,
        )}
        {...props}
      >
        {meta ? (
          <span className="inline-flex items-center gap-1.5 whitespace-nowrap font-medium">
            <meta.Icon className={cn("size-4 shrink-0", meta.cls)} />
            {children}
          </span>
        ) : (
          children
        )}
      </td>
    );
  },
  tr: ({ className, ...props }: { className?: string }) => (
    <tr className={cn("m-0 p-0", className)} {...props} />
  ),
  sup: ({ className, ...props }: { className?: string }) => (
    <sup
      className={cn("[&>a]:text-xs [&>a]:no-underline", className)}
      {...props}
    />
  ),
  pre: ({ className, ...props }: { className?: string }) => (
    <pre
      className={cn(
        "overflow-x-auto rounded-lg bg-black text-white max-w-4xl",
        className,
      )}
      {...props}
    />
  ),
  code: ({
    className,
    children,
    ...props
  }: {
    className?: string;
    children: React.ReactNode;
  }) => {
    const match = /language-(\w+)/.exec(className || "");

    if (match) {
      const language = match[1];
      const code = String(children).replace(/\n$/, "");

      return (
        <>
          <CodeHeader language={language} code={code} />
          <SyntaxHighlighter language={language} className={className}>
            {code}
          </SyntaxHighlighter>
        </>
      );
    }

    return (
      <code className={cn("rounded font-semibold", className)} {...props}>
        {children}
      </code>
    );
  },
};

const MarkdownTextImpl: FC<{ children: string }> = ({ children }) => {
  // 附件链接补全：后端在消息里返回的是 /perception/files/{id} 相对路径
  //（后端端口可变，把 base 交给前端拼更可靠）。不补的话点开只会命中
  // 前端自己的 404，因为浏览器会相对当前域名（3000）解析。
  const [apiUrl] = useQueryState(
    "apiUrl",
    parseAsString.withDefault(process.env.NEXT_PUBLIC_API_URL ?? ""),
  );

  const components = useMemo(() => {
    const base = (apiUrl || "").replace(/\/+$/, "");
    return {
      ...defaultComponents,
      a: ({
        className,
        href,
        children,
        node: _node,
        ...props
      }: {
        className?: string;
        href?: string;
        children?: React.ReactNode;
        node?: unknown;
      }) => {
        // 节点行尾时间：后端用 [YYYY-MM-DD HH:MM:SS](#fw-time) 承载，
        // 前端渲染成灰色小字，不显示为链接、不触发跳转。正文其他链接不受影响。
        if (href?.startsWith("#fw-time")) {
          return (
            <span
              className={cn(
                "ml-2 inline-block whitespace-nowrap align-baseline text-[12px] font-normal leading-5 tabular-nums text-[#9AA0A6]",
                className,
              )}
            >
              {children}
            </span>
          );
        }
        const url =
          href && href.startsWith("/perception/") && base ? `${base}${href}` : href;
        const external = Boolean(url && url.startsWith("http"));
        return (
          <a
            href={url}
            target={external ? "_blank" : undefined}
            rel={external ? "noreferrer noopener" : undefined}
            className={cn(
              "text-primary font-medium underline underline-offset-4",
              className,
            )}
            {...props}
          >
            {children}
          </a>
        );
      },
    };
  }, [apiUrl]);

  return (
    <div className="markdown-content">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={components}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
};

export const MarkdownText = memo(MarkdownTextImpl);
