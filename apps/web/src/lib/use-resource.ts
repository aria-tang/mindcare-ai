/** 统一数据加载：把「加载中 / 空 / 错误」三态收敛到一个 Hook。 */

import { useCallback, useEffect, useRef, useState } from "react";

import { normalizeError, type NormalizedError } from "./errors";

export type Resource<T> = {
  data: T | null;
  loading: boolean;
  error: NormalizedError | null;
  reload: () => Promise<void>;
  setData: (next: T | null) => void;
};

/**
 * `loader` 只在显式 `reload` 或 `deps` 变化时执行；
 * 传入的 `deps` 需保持长度稳定（与 useEffect 要求一致）。
 */
export function useResource<T>(loader: () => Promise<T>, deps: unknown[] = []): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<NormalizedError | null>(null);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await loaderRef.current());
    } catch (err) {
      setError(normalizeError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload, ...deps]);

  return { data, loading, error, reload, setData };
}
