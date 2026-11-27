/**
 * 锋卫 AI 审单系统
 * 作者：锋卫
 * 创建日期：2026-07-08
 */

import { Client } from "@langchain/langgraph-sdk";

export function createClient(apiUrl: string, apiKey: string | undefined) {
  return new Client({
    apiKey,
    apiUrl,
  });
}
