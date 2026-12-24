/**
 * 统一 API Client（总文档 §20.6）。
 *
 * 约定：
 *  - 后端统一信封 `{data, meta}`，错误 `{error:{code,message,request_id}}`；
 *  - Access Token 由本模块管理，401 时用 Refresh Token 静默续期一次后重试；
 *  - 页面禁止直接 fetch，必须经此处，便于统一错误与追踪处理。
 *
 * 用户端与管理端使用两套互不干扰的 token（localStorage key 与 refresh 端点都不同），
 * 因此这里暴露 `createApiClient` 工厂；下方具名导出是用户端实例的兼容绑定。
 */

const BASE_URL: string = import.meta.env.VITE_API_BASE_URL ?? "";

/** 供 SSE 等非 JSON 请求复用同一基地址。 */
export const apiBaseUrl: string = BASE_URL;

export type ApiError = {
  status: number;
  code: string;
  message: string;
  requestId?: string;
};

export type ApiEnvelope<T> = {
  data: T;
  meta?: { request_id?: string; [key: string]: unknown };
};

export type RequestOptions = Omit<RequestInit, "body"> & {
  body?: unknown;
  auth?: boolean;
  rawPath?: boolean;
};

export type ApiClientConfig = {
  /** Access Token 的 localStorage key。 */
  accessKey: string;
  /** Refresh Token 的 localStorage key。 */
  refreshKey: string;
  /** 该端对应的续期端点（如 `/api/v1/auth/refresh`）。 */
  refreshPath: string;
};

function parseError(status: number, body: unknown, headerRequestId: string | null): ApiError {
  const requestId = headerRequestId ?? undefined;
  if (body && typeof body === "object") {
    const record = body as Record<string, unknown>;
    const error = record.error as Record<string, unknown> | undefined;
    if (error && typeof error.code === "string") {
      return {
        status,
        code: error.code,
        message: typeof error.message === "string" ? error.message : "请求失败",
        requestId: typeof error.request_id === "string" ? error.request_id : requestId,
      };
    }
    const detail = record.detail;
    if (detail && typeof detail === "object" && !Array.isArray(detail)) {
      const item = detail as Record<string, unknown>;
      return {
        status,
        code: typeof item.code === "string" ? item.code : "request_failed",
        message: typeof item.message === "string" ? item.message : "请求失败",
        requestId,
      };
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as Record<string, unknown>;
      const message = typeof first.msg === "string" ? first.msg : "请求参数不合法";
      return { status, code: "validation_error", message, requestId };
    }
  }
  return { status, code: "request_failed", message: `请求失败（HTTP ${status}）`, requestId };
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

export function createApiClient(config: ApiClientConfig) {
  let refreshing: Promise<boolean> | null = null;

  function getAccessToken(): string | null {
    return localStorage.getItem(config.accessKey);
  }

  function getRefreshToken(): string | null {
    return localStorage.getItem(config.refreshKey);
  }

  function setTokens(access: string, refresh: string): void {
    localStorage.setItem(config.accessKey, access);
    localStorage.setItem(config.refreshKey, refresh);
  }

  function clearTokens(): void {
    localStorage.removeItem(config.accessKey);
    localStorage.removeItem(config.refreshKey);
  }

  async function refreshTokens(): Promise<boolean> {
    const refresh = getRefreshToken();
    if (!refresh) return false;
    try {
      const response = await fetch(`${BASE_URL}${config.refreshPath}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refresh }),
      });
      if (!response.ok) {
        clearTokens();
        return false;
      }
      const body = (await response.json()) as ApiEnvelope<{
        access_token: string;
        refresh_token: string;
      }>;
      setTokens(body.data.access_token, body.data.refresh_token);
      return true;
    } catch {
      clearTokens();
      return false;
    }
  }

  function ensureRefresh(): Promise<boolean> {
    if (!refreshing) {
      refreshing = refreshTokens().finally(() => {
        refreshing = null;
      });
    }
    return refreshing;
  }

  function buildHeaders(options: RequestOptions, extra?: HeadersInit): Headers {
    const headers = new Headers(options.headers);
    if (options.body !== undefined && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    if (options.auth !== false) {
      const token = getAccessToken();
      if (token) headers.set("Authorization", `Bearer ${token}`);
    }
    if (extra) {
      new Headers(extra).forEach((value, key) => headers.set(key, value));
    }
    return headers;
  }

  async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
    const doFetch = (): Promise<Response> =>
      fetch(`${BASE_URL}${path}`, {
        ...options,
        headers: buildHeaders(options),
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
      });

    let response = await doFetch();
    if (response.status === 401 && options.auth !== false) {
      const refreshed = await ensureRefresh();
      if (refreshed) response = await doFetch();
    }
    const body = await readJson(response);
    if (!response.ok) {
      throw parseError(response.status, body, response.headers.get("x-request-id"));
    }
    if (response.status === 204 || body === null) return undefined as T;
    const envelope = body as ApiEnvelope<T>;
    return Object.prototype.hasOwnProperty.call(envelope, "data") ? envelope.data : (body as T);
  }

  return { getAccessToken, getRefreshToken, setTokens, clearTokens, buildHeaders, request };
}

export type ApiClient = ReturnType<typeof createApiClient>;

/** 用户端实例：与既有调用点保持同一 token key 与续期路径。 */
const userClient = createApiClient({
  accessKey: "mindcare.access_token",
  refreshKey: "mindcare.refresh_token",
  refreshPath: "/api/v1/auth/refresh",
});

export const getAccessToken = userClient.getAccessToken;
export const getRefreshToken = userClient.getRefreshToken;
export const setTokens = userClient.setTokens;
export const clearTokens = userClient.clearTokens;
export const buildHeaders = userClient.buildHeaders;

export function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return userClient.request<T>(path, options);
}
