import { useCallback, useEffect, useRef, useState } from "react";
import { ApiFailure } from "./api";

export interface Async<T> { data: T | undefined; error: ApiFailure | undefined; loading: boolean; reload: () => void }

/** Loads data, exposes loading / error state and optional polling (stops when `poll` returns false). */
export function useAsync<T>(fn: () => Promise<T>, deps: unknown[], opts?: { poll?: (d: T | undefined) => number | false }): Async<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<ApiFailure>();
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);
  // The deps the current `data` belongs to. Between a deps change and the effect that starts the new fetch there is one render
  // where `loading` would still be false and `data` stale/undefined; treat that render as loading so pages never see it.
  const [settled, setSettled] = useState<unknown[]>(deps);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const pollRef = useRef(opts?.poll);
  pollRef.current = opts?.poll;
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async (first: boolean) => {
      if (first) setLoading(true);
      try {
        const d = await fnRef.current();
        if (!alive) return;
        setData(d);
        setError(undefined);
        setSettled(deps);
        const next = pollRef.current?.(d);
        if (next) timer = setTimeout(() => run(false), next);
      } catch (e) {
        if (!alive) return;
        setSettled(deps);
        setError(e instanceof ApiFailure ? e : new ApiFailure(0, "error", String(e)));
        const next = pollRef.current?.(undefined);
        if (next) timer = setTimeout(() => run(false), next * 2);
      } finally {
        if (alive && first) setLoading(false);
      }
    };
    run(true);
    return () => { alive = false; if (timer) clearTimeout(timer); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  const stale = settled.length !== deps.length || settled.some((v, i) => !Object.is(v, deps[i]));
  return { data, error, loading: loading || stale, reload };
}

export function useLocalStorage<T>(key: string, initial: T): [T, (v: T) => void] {
  const [v, setV] = useState<T>(() => {
    try { const s = localStorage.getItem(key); return s ? (JSON.parse(s) as T) : initial; } catch { return initial; }
  });
  const set = (n: T) => { setV(n); try { localStorage.setItem(key, JSON.stringify(n)); } catch { /* storage unavailable */ } };
  return [v, set];
}
