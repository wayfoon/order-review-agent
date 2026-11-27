/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-06-15
 */

import { AIMessage, ToolMessage } from "@langchain/langgraph-sdk";
import { useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { ChevronDown, ChevronUp } from "lucide-react";

function isComplexValue(value: any): boolean {
  return Array.isArray(value) || (typeof value === "object" && value !== null);
}

export function ToolCalls({
  toolCalls,
}: {
  toolCalls: AIMessage["tool_calls"];
}) {
  if (!toolCalls || toolCalls.length === 0) return null;

  return (
    <div className="space-y-4 w-full max-w-4xl">
      {toolCalls.map((tc, idx) => {
        const args = tc.args as Record<string, any>;
        const hasArgs = Object.keys(args).length > 0;
        return (
          <div
            key={idx}
            className="overflow-hidden rounded-xl border border-[#DADCE0]"
          >
            <div className="border-b border-[#DADCE0] bg-[#E8F0FE] px-4 py-2">
              <h3 className="font-medium text-[#1452CC]">
                {tc.name}
                {tc.id && (
                  <code className="ml-2 rounded bg-[#1A73E8]/10 px-2 py-1 text-sm text-[#1452CC]">
                    {tc.id}
                  </code>
                )}
              </h3>
            </div>
            {hasArgs ? (
              <table className="min-w-full divide-y divide-[#E8EAED]">
                <tbody className="divide-y divide-[#E8EAED]">
                  {Object.entries(args).map(([key, value], argIdx) => (
                    <tr key={argIdx}>
                      <td className="whitespace-nowrap px-4 py-2 text-sm font-medium text-[#1A1A1A]">
                        {key}
                      </td>
                      <td className="px-4 py-2 text-sm text-[#353841]">
                        {isComplexValue(value) ? (
                          <code className="break-all rounded bg-[#F4F8FD] px-2 py-1 font-mono text-sm">
                            {JSON.stringify(value, null, 2)}
                          </code>
                        ) : (
                          String(value)
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <code className="block p-3 text-sm">{"{}"}</code>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function ToolResult({ message }: { message: ToolMessage }) {
  const [isExpanded, setIsExpanded] = useState(false);

  let parsedContent: any;
  let isJsonContent = false;

  try {
    if (typeof message.content === "string") {
      parsedContent = JSON.parse(message.content);
      isJsonContent = true;
    }
  } catch {
    // Content is not JSON, use as is
    parsedContent = message.content;
  }

  const contentStr = isJsonContent
    ? JSON.stringify(parsedContent, null, 2)
    : String(message.content);
  const contentLines = contentStr.split("\n");
  const shouldTruncate = contentLines.length > 4 || contentStr.length > 500;
  const displayedContent =
    shouldTruncate && !isExpanded
      ? contentStr.length > 500
        ? contentStr.slice(0, 500) + "..."
        : contentLines.slice(0, 4).join("\n") + "\n..."
      : contentStr;

  return (
    <div className="overflow-hidden rounded-xl border border-[#DADCE0]">
      <div className="border-b border-[#DADCE0] bg-[#E8F0FE] px-4 py-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          {message.name ? (
            <h3 className="font-medium text-[#1452CC]">
              Tool Result:{" "}
              <code className="rounded bg-[#1A73E8]/10 px-2 py-1">
                {message.name}
              </code>
            </h3>
          ) : (
            <h3 className="font-medium text-[#1452CC]">Tool Result</h3>
          )}
          {message.tool_call_id && (
            <code className="ml-2 rounded bg-[#1A73E8]/10 px-2 py-1 text-sm text-[#1452CC]">
              {message.tool_call_id}
            </code>
          )}
        </div>
      </div>
      <motion.div
        className="min-w-full bg-[#F4F8FD]"
        initial={false}
        animate={{ height: "auto" }}
        transition={{ duration: 0.3 }}
      >
        <div className="p-3">
          <AnimatePresence mode="wait" initial={false}>
            <motion.div
              key={isExpanded ? "expanded" : "collapsed"}
              initial={{ opacity: 0, y: 20 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -20 }}
              transition={{ duration: 0.2 }}
            >
              {isJsonContent ? (
                <table className="min-w-full divide-y divide-[#E8EAED]">
                  <tbody className="divide-y divide-[#E8EAED]">
                    {(Array.isArray(parsedContent)
                      ? isExpanded
                        ? parsedContent
                        : parsedContent.slice(0, 5)
                      : Object.entries(parsedContent)
                    ).map((item, argIdx) => {
                      const [key, value] = Array.isArray(parsedContent)
                        ? [argIdx, item]
                        : [item[0], item[1]];
                      return (
                        <tr key={argIdx}>
                          <td className="whitespace-nowrap px-4 py-2 text-sm font-medium text-[#1A1A1A]">
                            {key}
                          </td>
                          <td className="px-4 py-2 text-sm text-[#353841]">
                            {isComplexValue(value) ? (
                              <code className="break-all rounded bg-white px-2 py-1 font-mono text-sm">
                                {JSON.stringify(value, null, 2)}
                              </code>
                            ) : (
                              String(value)
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              ) : (
                <code className="block text-sm">{displayedContent}</code>
              )}
            </motion.div>
          </AnimatePresence>
        </div>
        {((shouldTruncate && !isJsonContent) ||
          (isJsonContent &&
            Array.isArray(parsedContent) &&
            parsedContent.length > 5)) && (
          <motion.button
            onClick={() => setIsExpanded(!isExpanded)}
            className="flex w-full cursor-pointer items-center justify-center border-t-[1px] border-[#DADCE0] py-2 text-[#5F6368] transition-all ease-in-out duration-200 hover:bg-[#E8F0FE] hover:text-[#1452CC]"
            initial={{ scale: 1 }}
            whileHover={{ scale: 1.02 }}
            whileTap={{ scale: 0.98 }}
          >
            {isExpanded ? <ChevronUp /> : <ChevronDown />}
          </motion.button>
        )}
      </motion.div>
    </div>
  );
}
