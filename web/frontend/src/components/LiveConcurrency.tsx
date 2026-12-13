/** The dashboard's live concurrency panel.
 *
 * Two views: the last minute, drawn from every pushed update (up to ten a
 * second, kept here as they arrive), and the last five minutes, from the
 * relay's own series (each second's peak). A clock moves the window 5× a
 * second, so the line keeps scrolling between changes instead of sitting
 * still until the next one. Its own component, so that clock redraws only
 * this panel. */

import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';

import { useNow } from '../hooks/useNow';
import { concurrencyOption } from '../lib/chartOptions';
import { log } from '../lib/logger';
import { ACCENT, C, MONO, segStyle } from '../lib/styles';
import type { LiveSnapshot } from '../lib/types';
import EChart from './EChart';

type View = '1m' | '5m';
const WINDOW: Record<View, number> = { '1m': 60_000, '5m': 300_000 };
const KEEP_MS = 70_000;

interface Props {
  live: LiveSnapshot | null;
  streaming: boolean;
  card: CSSProperties;
  title: CSSProperties;
}

export default function LiveConcurrency({ live, streaming, card, title }: Props) {
  const [view, setView] = useState<View>('1m');
  const now = useNow(200);
  // Every in-flight count we were told, with the time it arrived.
  const fine = useRef<[number, number][]>([]);
  useEffect(() => {
    if (!live) return;
    const t = Date.now();
    const buf = fine.current;
    if (!buf.length) {
      // Start with the relay's per-second history so the minute isn't empty.
      for (const p of live.series) if (p[0] >= t - KEEP_MS) buf.push([p[0], p[1]]);
    }
    buf.push([t, live.in_flight]);
    while (buf.length && buf[0]![0] < t - KEEP_MS) buf.shift();
  }, [live]);

  const option = useMemo(() => {
    if (!live) return null;
    const series = view === '1m' ? fine.current : live.series;
    return concurrencyOption(series, live.max_concurrency, now, WINDOW[view]);
  }, [live, view, now]);

  const pick = (v: View) => { log.info('dash.conc.window', v); setView(v); };

  return (
    <div style={card}>
      {/* Each group stays on one line; in a narrow panel the groups wrap as a
          whole instead of breaking "live" or "max" onto lines of their own. */}
      <div style={{
        display: 'flex', alignItems: 'baseline', justifyContent: 'space-between',
        flexWrap: 'wrap', columnGap: 8, rowGap: 2, marginBottom: 4,
      }}>
        <span style={{ ...title, whiteSpace: 'nowrap' }}>
          Concurrency ·{' '}
          <span style={{ color: streaming ? C.green : C.textDim }}>
            {streaming ? 'live' : 'polling'}
          </span>
        </span>
        <span style={{ display: 'flex', alignItems: 'baseline', gap: 8, whiteSpace: 'nowrap' }}>
          <span style={{ font: `700 15px ${MONO}`, color: ACCENT }}
            title={`${live?.in_flight ?? 0} in flight of ${live?.max_concurrency ?? '—'} slots`}>
            {live?.in_flight ?? 0}
            <span style={{ font: `400 10px ${MONO}`, color: C.textDim }}>
              {' '}/ {live?.max_concurrency ?? '—'}
              {live?.waiting ? ` · ${live.waiting} waiting` : ''}
            </span>
          </span>
          <span style={{ display: 'flex', gap: 2 }}>
            {(['1m', '5m'] as View[]).map(v => (
              <span key={v} onClick={() => pick(v)}
                style={{ ...segStyle(view === v), padding: '1px 6px', fontSize: 10 }}>{v}</span>
            ))}
          </span>
        </span>
      </div>
      <EChart option={option} loading={!live} loadingLabel="Connecting…" resetKey={view} />
    </div>
  );
}
