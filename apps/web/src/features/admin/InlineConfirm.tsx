/** 高危操作的行内二次确认：先展开确认区，再执行，失败就地展示错误。 */

import { useState } from "react";

import { normalizeError } from "../../lib/errors";
import { dangerButton, subtleButton } from "../../components/states";

export function InlineConfirm({
  label,
  confirmLabel,
  description,
  disabled,
  onConfirm,
}: {
  label: string;
  confirmLabel: string;
  description: string;
  disabled?: boolean;
  onConfirm: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!open) {
    return (
      <button type="button" className={dangerButton} disabled={disabled} onClick={() => setOpen(true)}>
        {label}
      </button>
    );
  }

  return (
    <span className="flex flex-wrap items-center gap-2">
      <span className="text-xs text-muted">{description}</span>
      <button
        type="button"
        className={dangerButton}
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            await onConfirm();
            setOpen(false);
          } catch (cause) {
            setError(normalizeError(cause).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        {busy ? "处理中…" : confirmLabel}
      </button>
      <button
        type="button"
        className={subtleButton}
        disabled={busy}
        onClick={() => {
          setOpen(false);
          setError(null);
        }}
      >
        取消
      </button>
      {error ? <span className="text-xs text-red-600">{error}</span> : null}
    </span>
  );
}
