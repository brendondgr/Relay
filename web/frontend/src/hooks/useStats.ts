/** Windowed stats that keep up with the relay without hammering it.
 *
 * A chart's data is fetched:
 * - at once when its range (`key`) changes. Until that range answers,
 *   `loading` is true and the chart shows what it had, dimmed, under a
 *   spinner: never the old range passed off as the new one. An answer for a
 *   range you've already left is dropped, however late it lands.
 * - when the relay has written new requests (`version`: the live feed's
 *   `written.requests`), at most once per `minGapMs`. A change during the gap
 *   gets one trailing fetch at its end, so the last request always shows.
 * - every `safetyMs` regardless: buckets roll over with no traffic, and the
 *   live feed may be down (then `version` never moves).
 *
 * Nothing runs while the tab is hidden; it catches up when it's shown. This is
 * the stats screens' poll loop (the relay's CLAUDE.md: no hand-rolled timers
 * elsewhere).
 */

import { useCallback, useEffect, useRef, useState } from 'react';

interface Options {
  version?: number | null;
  minGapMs: number;
  safetyMs: number;
}

export function useStats<T>(
  fetcher: () => Promise<T>, key: string, { version, minGapMs, safetyMs }: Options,
): { data: T | null; loading: boolean; error: string | null } {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const gapRef = useRef(minGapMs);
  gapRef.current = minGapMs;
  const s = useRef({ gen: 0, busy: false, again: false, dirty: false, last: 0,
                     timer: 0 as number | ReturnType<typeof setTimeout> });

  const run = useCallback(() => {
    const st = s.current;
    if (document.hidden) { st.dirty = true; return; }
    if (st.busy) { st.again = true; return; }
    st.busy = true;
    st.dirty = false;
    st.last = Date.now();
    const gen = st.gen;
    fetcherRef.current().then(
      (d) => { if (gen === st.gen) { setData(d); setLoading(false); setError(null); } },
      (e) => { if (gen === st.gen) setError(String(e)); },
    ).finally(() => {
      if (gen !== st.gen) return;
      st.busy = false;
      if (st.again) { st.again = false; schedule(); }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const schedule = useCallback(() => {
    const st = s.current;
    clearTimeout(st.timer);
    st.timer = setTimeout(run, Math.max(0, st.last + gapRef.current - Date.now()));
  }, [run]);

  // A new range: drop whatever is in flight for the old one, fetch now.
  useEffect(() => {
    const st = s.current;
    st.gen += 1;
    st.busy = false;
    st.again = false;
    clearTimeout(st.timer);
    setLoading(true);
    setError(null);
    run();
  }, [key, run]);

  // New rows on disk.
  const seen = useRef(version);
  useEffect(() => {
    if (version == null || version === seen.current) return;
    seen.current = version;
    schedule();
  }, [version, schedule]);

  // The safety net, and catching up when the tab is shown again.
  useEffect(() => {
    const st = s.current;
    const id = setInterval(() => {
      if (!document.hidden && Date.now() - st.last >= safetyMs) run();
    }, Math.min(safetyMs, 5000));
    const onShow = () => { if (!document.hidden && st.dirty) run(); };
    document.addEventListener('visibilitychange', onShow);
    return () => {
      clearInterval(id);
      clearTimeout(st.timer);
      document.removeEventListener('visibilitychange', onShow);
    };
  }, [safetyMs, run]);

  return { data, loading, error };
}
