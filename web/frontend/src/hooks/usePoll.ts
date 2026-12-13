/** Polling hook: fetch immediately, then on an interval; pauses while the
 * tab is hidden; refetches when deps change. An answer that arrives after
 * the deps changed (a slow request for the previous selection) is dropped,
 * so it can never overwrite the newer one. */

import { useCallback, useEffect, useRef, useState } from 'react';

export function usePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  deps: unknown[] = [],
): { data: T | null; error: string | null; refresh: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  // Bumped on every deps change and unmount: a tick remembers the generation
  // it started in and keeps its answer only if that is still current.
  const genRef = useRef(0);

  const tick = useCallback(async () => {
    const gen = genRef.current;
    try {
      const result = await fetcherRef.current();
      if (gen === genRef.current) {
        setData(result);
        setError(null);
      }
    } catch (e) {
      if (gen === genRef.current) setError(String(e));
    }
  }, []);

  useEffect(() => {
    genRef.current += 1;
    void tick();
    const id = setInterval(() => {
      if (!document.hidden) void tick();
    }, intervalMs);
    return () => {
      genRef.current += 1;
      clearInterval(id);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [intervalMs, tick, ...deps]);

  return { data, error, refresh: tick };
}
