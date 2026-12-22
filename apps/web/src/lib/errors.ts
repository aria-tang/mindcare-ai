/** 错误呈现：保留后端错误码，页面可按码映射文案。 */

export type NormalizedError = { code: string; message: string; status?: number };

export function normalizeError(error: unknown): NormalizedError {
  if (error && typeof error === "object") {
    const record = error as Record<string, unknown>;
    if (typeof record.message === "string") {
      return {
        code: typeof record.code === "string" ? record.code : "unknown_error",
        message: record.message,
        status: typeof record.status === "number" ? record.status : undefined,
      };
    }
  }
  return { code: "unknown_error", message: "网络异常，请稍后重试" };
}
