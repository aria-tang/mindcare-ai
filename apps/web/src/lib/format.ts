/** 展示层格式化：只处理时间与数字，不做任何情绪/风险推断。 */

/** 后端统一返回 ISO 字符串；无法解析时原样展示，避免出现 Invalid Date。 */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  return parsed.toLocaleDateString("zh-CN");
}

/** datetime-local 输入框需要 `YYYY-MM-DDTHH:mm`（本地时间、无时区后缀）。 */
export function toDateTimeLocal(value: Date = new Date()): string {
  const offset = value.getTimezoneOffset() * 60_000;
  return new Date(value.getTime() - offset).toISOString().slice(0, 16);
}

export function formatMinutes(value: number | null | undefined): string {
  if (value === null || value === undefined) return "时长待补充";
  return `约 ${value} 分钟`;
}
