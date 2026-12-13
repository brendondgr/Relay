/** Generic ECharts host: init once, setOption on change, resize with its
 * container, dispose on unmount. Fills the parent flex cell.
 *
 * `loading` puts a spinner (and `loadingLabel`) over the chart and dims what
 * it shows, so data for the range you just left never passes for the new
 * one. `error` says the last refresh failed. A new `resetKey` (the range)
 * redraws from scratch; otherwise an update merges, which keeps the user's
 * zoom across live refreshes. */

import { useEffect, useRef } from 'react';

import { echarts, type EChartsCoreOption } from '../lib/echarts';
import { ACCENT, C, MONO } from '../lib/styles';

interface Props {
  option: EChartsCoreOption | null;
  loading?: boolean;
  loadingLabel?: string;
  error?: string | null;
  resetKey?: string;
}

export default function EChart({ option, loading = false, loadingLabel, error, resetKey }: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<ReturnType<typeof echarts.init> | null>(null);
  const drawnKey = useRef<string | undefined>(undefined);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    const chart = echarts.init(host);
    chartRef.current = chart;
    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(host);
    return () => {
      ro.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (option && chartRef.current) {
      const fresh = drawnKey.current !== resetKey;
      chartRef.current.setOption(option, { notMerge: fresh, lazyUpdate: true });
      drawnKey.current = resetKey;
    }
  }, [option, resetKey]);

  const showSpinner = loading || (!option && !error);
  return (
    <div style={{ position: 'relative', flex: 1, minHeight: 0, width: '100%', display: 'flex' }}>
      <div ref={hostRef} style={{
        flex: 1, minHeight: 0, width: '100%',
        opacity: showSpinner && option ? 0.35 : 1, transition: 'opacity .15s',
      }} />
      {showSpinner && (
        <div style={{
          position: 'absolute', inset: 0, display: 'flex', alignItems: 'center',
          justifyContent: 'center', gap: 8, pointerEvents: 'none',
          font: `500 11px ${MONO}`, color: C.textMut,
        }}>
          <span style={{
            width: 12, height: 12, borderRadius: '50%',
            border: `2px solid ${C.borderStrong}`, borderTopColor: ACCENT,
            animation: 'spin .8s linear infinite', display: 'inline-block',
          }} />
          {loadingLabel ?? 'Loading…'}
        </div>
      )}
      {error && !showSpinner && (
        <div style={{
          position: 'absolute', top: 2, right: 4, pointerEvents: 'none',
          font: `500 10px ${MONO}`, color: C.red,
        }}>
          refresh failed · retrying
        </div>
      )}
    </div>
  );
}
