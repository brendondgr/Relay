/** Live concurrency, pushed: `GET /admin/stats/live/stream` (server-sent
 * events, at most 10 a second while anything moves; backend
 * services/live_feed.py). The first event is a full snapshot; each later one
 * carries the counters and the newest one-second series point, which
 * replaces the last point when it has the same time.
 *
 * Falls back to polling `/admin/stats/live` while the stream is down (an
 * older relay, a proxy that buffers); EventSource keeps retrying meanwhile.
 */

import { useEffect, useRef, useState } from 'react';

import { api } from '../lib/api';
import { log } from '../lib/logger';
import type { LiveSnapshot, LiveUpdate } from '../lib/types';
import { usePoll } from './usePoll';

const STREAM = '/admin/stats/live/stream';
const MAX_POINTS = 300;

export function applyUpdate(prev: LiveSnapshot, u: LiveUpdate): LiveSnapshot {
  let series = prev.series;
  if (u.point) {
    const last = series[series.length - 1];
    series = last && last[0] === u.point[0]
      ? [...series.slice(0, -1), u.point]
      : [...series, u.point].slice(-MAX_POINTS);
  }
  return {
    ...prev, in_flight: u.in_flight, active: u.active, waiting: u.waiting,
    requests_total: u.requests_total, endpoints: u.endpoints ?? prev.endpoints,
    written: u.written ?? prev.written, series,
  };
}

export function useLive(): { data: LiveSnapshot | null; streaming: boolean } {
  const [pushed, setPushed] = useState<LiveSnapshot | null>(null);
  const [streaming, setStreaming] = useState(false);
  const open = useRef(false);

  useEffect(() => {
    const es = new EventSource(STREAM);
    es.addEventListener('snapshot', (e) => {
      setPushed(JSON.parse((e as MessageEvent<string>).data) as LiveSnapshot);
      if (!open.current) log.info('live.stream', 'open');
      open.current = true;
      setStreaming(true);
    });
    es.onmessage = (e: MessageEvent<string>) => {
      const u = JSON.parse(e.data) as LiveUpdate;
      setPushed((prev) => (prev ? applyUpdate(prev, u) : prev));
    };
    es.onerror = () => {
      if (open.current) log.warn('live.stream', 'lost; polling until it reconnects');
      open.current = false;
      setStreaming(false);
    };
    return () => es.close();
  }, []);

  // Only does work while the stream is down.
  const { data: polled } = usePoll(
    () => (open.current ? Promise.resolve(null) : api.live()), 2000);
  return { data: streaming ? pushed : polled ?? pushed, streaming };
}
