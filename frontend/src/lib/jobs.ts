import { useCallback, useEffect, useRef, useState } from "react";
import { ApiFailure, type JobOut, get, post } from "./api";

export const ACTIVE = ["QUEUED", "RUNNING"];

/** Starts a background job (POST returns 202 + job) and polls it until it finishes. */
export function useJob(onFinished?: (j: JobOut) => void) {
  const [job, setJob] = useState<JobOut>();
  const [error, setError] = useState<ApiFailure>();
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const cb = useRef(onFinished);
  cb.current = onFinished;
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current); }, []);

  const poll = useCallback((id: string) => {
    get<JobOut>(`/jobs/${id}`).then((j) => {
      setJob(j);
      if (ACTIVE.includes(j.status)) timer.current = setTimeout(() => poll(id), 1000);
      else cb.current?.(j);
    }).catch((e) => setError(e instanceof ApiFailure ? e : new ApiFailure(0, "error", String(e))));
  }, []);

  const start = useCallback(async (path: string, body?: unknown) => {
    setError(undefined);
    try {
      const j = await post<JobOut>(path, body);
      setJob(j);
      poll(j.id);
      return j;
    } catch (e) {
      setError(e instanceof ApiFailure ? e : new ApiFailure(0, "error", String(e)));
      return undefined;
    }
  }, [poll]);

  /** attach to a job that is already running (e.g. after a page reload) */
  const attach = useCallback((j: JobOut) => { setJob(j); if (ACTIVE.includes(j.status)) poll(j.id); }, [poll]);
  return { job, error, running: !!job && ACTIVE.includes(job.status), start, attach };
}
