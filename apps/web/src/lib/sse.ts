/**
 * SSE 客户端（总文档 §20.7）。
 *
 * 后端事件格式：`id: {sequence}` / `event: {type}` / `data: {json}`。
 * 前端只把结构化事件交给调用方渲染，不从文本里推断权限或安全指令。
 */

import {
  apiBaseUrl,
  buildHeaders,
  getAccessToken,
  getRefreshToken,
  setTokens,
  type RequestOptions,
} from "./api/client";

export type SseEvent = {
  id: string | null;
  event: string;
  data: Record<string, unknown>;
};

type StreamOptions = RequestOptions & {
  onEvent: (event: SseEvent) => void;
  signal?: AbortSignal;
};

type TokenPair = { access_token: string; refresh_token: string };

async function refreshOnce(): Promise<boolean> {
  const refresh = getRefreshToken();
  if (!refresh) return false;
  const response = await fetch(`${apiBaseUrl}/api/v1/auth/refresh`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: refresh }),
  });
  if (!response.ok) return false;
  const body = (await response.json()) as { data: TokenPair };
  setTokens(body.data.access_token, body.data.refresh_token);
  return true;
}

function parseBlock(block: string): SseEvent | null {
  let id: string | null = null;
  let event = "message";
  const dataLines: string[] = [];
  for (const line of block.split("\n")) {
    if (line.startsWith("id:")) id = line.slice(3).trim();
    else if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
  }
  if (dataLines.length === 0) return null;
  try {
    const data = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
    return { id, event, data };
  } catch {
    return null;
  }
}

/** 以 POST 发起流式请求；返回时表示流已结束（正常或中断）。 */
export async function streamPost(
  path: string,
  options: StreamOptions,
): Promise<void> {
  const send = async (): Promise<Response> =>
    fetch(`${apiBaseUrl}${path}`, {
      method: options.method ?? "POST",
      headers: buildHeaders({ ...options, auth: true }, { Accept: "text/event-stream" }),
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
    });

  let response = await send();
  if (response.status === 401 && (await refreshOnce())) {
    response = await send();
  }

  if (!response.ok) {
    const text = await response.text();
    let message = `请求失败（HTTP ${response.status}）`;
    let code = "request_failed";
    try {
      const body = JSON.parse(text) as {
        error?: { code?: string; message?: string };
        detail?: { code?: string; message?: string };
      };
      const source = body.error ?? body.detail;
      if (source?.code) code = source.code;
      if (source?.message) message = source.message;
    } catch {
      /* 保留默认文案 */
    }
    throw { status: response.status, code, message } satisfies {
      status: number;
      code: string;
      message: string;
    };
  }

  if (!response.body) throw new Error("当前浏览器不支持流式响应");
  if (!getAccessToken()) throw new Error("登录状态已失效，请重新登录");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let index = buffer.indexOf("\n\n");
    while (index >= 0) {
      const block = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      const parsed = parseBlock(block);
      if (parsed) options.onEvent(parsed);
      index = buffer.indexOf("\n\n");
    }
  }
}
