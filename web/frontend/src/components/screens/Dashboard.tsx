/** Dashboard screen: range/layout controls, KPI row, chart grid, endpoint
 * breakdown. 1:1 structural port of the prototype; every value is live.
 *
 * Keeping up (relay-performance 7): the windowed charts are re-read when the
 * relay has written new requests (the live feed's `written`), throttled per
 * range, not on a blind timer; the KPI tiles add what was written since their
 * last read, so they tick at once; a range switch shows a spinner over the
 * dimmed old charts until the new range answers. */

import { useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';

import { useStats } from '../../hooks/useStats';
import { api } from '../../lib/api';
import {
  dailyOption,
  hourOfDayOption,
  volumeTokensOption,
} from '../../lib/chartOptions';
import { fmt } from '../../lib/format';
import { log } from '../../lib/logger';
import { ACCENT, C, MONO, SANS, segStyle } from '../../lib/styles';
import type {
  DetailLevel,
  EndpointOut,
  LiveSnapshot,
  RangeId,
  RangeSel,
  SummaryOut,
  WrittenTotals,
} from '../../lib/types';
import EChart from '../EChart';
import LiveConcurrency from '../LiveConcurrency';

type LayoutId = 'A' | 'C';

interface Props {
  live: LiveSnapshot | null;
  streaming: boolean;
  endpoints: EndpointOut[];
}

/** How soon a chart is re-read after new rows land, per range: the short
 * ranges move most visibly, the long ones are summed over days anyway. */
const MIN_GAP: Record<RangeId, number> = {
  '1h': 1000, '24h': 1500, '7d': 3000, '30d': 3000, '1y': 5000, custom: 3000,
};

const RANGES: [RangeId, string][] = [
  ['1h', '1H live'], ['24h', '24H'], ['7d', '7D'], ['30d', '30D'],
  ['1y', '1Y'], ['custom', 'Custom'],
];
const DETAILS: [DetailLevel, string][] = [
  ['summary', 'Summary'], ['detailed', 'Detailed'],
];
const LAYOUTS: [LayoutId, string][] = [
  ['A', 'Overview'], ['C', 'Dense'],
];

/** Panel grids per layout: [span, height, order?]. The combined volume+tokens
 * chart (`combo`) shares the top row with live concurrency at 2/3 : 1/3. */
const PANELS: Record<LayoutId, Record<string, number[]>> = {
  A: { combo: [8, 300], conc: [4, 300], hod: [4, 250],
       daily: [4, 250], break: [4, 250] },
  C: { combo: [6, 240, 1], conc: [6, 240, 2], hod: [4, 220, 3],
       daily: [4, 220, 4], break: [4, 220, 5] },
};

/** Bucket granularity caption per (range, detail) — mirrors the backend. */
const GRAN: Record<RangeId, Record<DetailLevel, string>> = {
  '1h': { summary: 'per minute · live', detailed: 'per minute · live' },
  '24h': { summary: 'per hour', detailed: 'per 15 min' },
  '7d': { summary: 'per day', detailed: 'per hour' },
  '30d': { summary: 'per day', detailed: 'per 3 hours' },
  '1y': { summary: 'per month', detailed: 'per day' },
  custom: { summary: 'per hour · custom', detailed: 'per hour · custom' },
};

const isoDay = (offsetDays: number): string =>
  new Date(Date.now() - offsetDays * 864e5).toISOString().slice(0, 10);

export default function Dashboard({ live, streaming, endpoints }: Props) {
  const [rangeId, setRangeId] = useState<RangeId>('24h');
  const [detail, setDetailState] = useState<DetailLevel>('summary');
  const [layout, setLayout] = useState<LayoutId>('A');
  const [customFrom, setCustomFrom] = useState(isoDay(7));
  const [customTo, setCustomTo] = useState(isoDay(0));

  const range: RangeSel = useMemo(() => {
    if (rangeId !== 'custom') return { id: rangeId };
    return {
      id: 'custom',
      from: Date.parse(customFrom) / 1000,
      to: Date.parse(customTo) / 1000 + 86400,
    };
  }, [rangeId, customFrom, customTo]);
  const rangeKey = `${rangeId}:${customFrom}:${customTo}`;
  const rangeLabel = RANGES.find(([id]) => id === rangeId)?.[1] ?? rangeId;
  // A custom range that ended in the past never changes: no live re-reads.
  const reachesNow = rangeId !== 'custom' || (range.to ?? 0) * 1000 >= Date.now();
  const version = reachesNow ? live?.written?.requests ?? null : null;
  const cadence = { version, minGapMs: MIN_GAP[rangeId], safetyMs: rangeId === '1h' ? 15000 : 60000 };

  const summaryQ = useStats(() => api.summary(range), rangeKey, cadence);
  const volumeQ = useStats(() => api.volume(range, detail), `${rangeKey}:${detail}`, cadence);
  const tokensQ = useStats(() => api.tokensTimeseries(range, detail), `${rangeKey}:${detail}`, cadence);
  const byHourQ = useStats(() => api.tokensByHour({ id: '30d' }), 'hod',
    { version: live?.written?.requests ?? null, minGapMs: 5000, safetyMs: 60000 });
  const dailyRange: RangeSel =
    rangeId === '30d' || rangeId === '1y' || rangeId === 'custom'
      ? range : { id: '7d' };
  const dailyKey = dailyRange.id === '7d' ? '7d' : rangeKey;
  const byDayQ = useStats(() => api.tokensByDay(dailyRange), dailyKey,
    { ...cadence, minGapMs: Math.max(2000, MIN_GAP[rangeId]) });
  const byEndpointQ = useStats(() => api.byEndpoint(range), rangeKey,
    { ...cadence, minGapMs: Math.max(3000, MIN_GAP[rangeId]) });
  const summary = summaryQ.data, volume = volumeQ.data, tokens = tokensQ.data;
  const byHour = byHourQ.data, byDay = byDayQ.data, byEndpoint = byEndpointQ.data;

  // KPI tiles tick the moment rows are written: the summary plus what was
  // written since it arrived. Measured at arrival, so a request is never
  // counted twice; at worst it shows a moment late, at the next re-read.
  const writtenAt = useRef<{ s: SummaryOut | null; w: WrittenTotals | null }>({ s: null, w: null });
  useEffect(() => {
    writtenAt.current = { s: summary, w: live?.written ?? null };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summary]);
  const since = (k: keyof WrittenTotals): number => {
    const base = writtenAt.current.w, now = live?.written;
    return reachesNow && base && now && writtenAt.current.s === summary
      ? Math.max(0, now[k] - base[k]) : 0;
  };

  const comboOpt = useMemo(
    () => (volume && tokens
      ? volumeTokensOption(volume, tokens, rangeId) : null),
    [volume, tokens, rangeId]);
  const hodOpt = useMemo(
    () => (byHour ? hourOfDayOption(byHour) : null), [byHour]);
  const dailyOpt = useMemo(
    () => (byDay ? dailyOption(byDay) : null), [byDay]);

  const compact = layout === 'C';
  const P = PANELS[layout];
  const pstyle = (k: string): CSSProperties => ({
    gridColumn: `span ${P[k]![0]}`, height: P[k]![1],
    order: P[k]![2] ?? 0, minWidth: 0,
  });

  const setRange = (id: RangeId) => {
    log.info('dash.range', id);
    setRangeId(id);
  };
  const setDetail = (id: DetailLevel) => {
    log.info('dash.detail', id);
    setDetailState(id);
  };
  const pickLayout = (id: LayoutId) => {
    log.info('dash.layout', id);
    setLayout(id);
  };

  // KPI row from the live summary
  const reqs = summary ? summary.requests + since('requests') : undefined;
  const errs = summary ? summary.errors + since('errors') : undefined;
  const errRate = reqs ? ((errs ?? 0) / reqs * 100).toFixed(2) + '% rate' : '—';
  const kpis: [string, string, string, string][] = [
    ['Requests', fmt(reqs), 'over range', C.text],
    ['Tokens in', fmt(summary ? summary.prompt_tokens + since('prompt_tokens') : undefined), 'prompt', C.cyan],
    ['Tokens out', fmt(summary ? summary.completion_tokens + since('completion_tokens') : undefined), 'completion', ACCENT],
    ['Avg tok/s', summary?.tokens_per_sec.p50 != null
      ? String(Math.round(summary.tokens_per_sec.p50)) : '—',
     'generation', C.text],
    ['p95 latency', summary?.latency_ms.p95 != null
      ? (summary.latency_ms.p95 / 1000).toFixed(2) + 's' : '—',
     'end-to-end', C.text],
    ['Errors', String(errs ?? '—'), errRate,
     (errs ?? 0) > 0 ? C.red : C.green],
  ];

  // by-endpoint breakdown rows (dims: endpoint, requests, input, output,
  // errors, share, endpoint_id)
  const activeId = endpoints.find((e) => e.active)?.id;
  // An endpoint with its own limit also shows its load now (live feed):
  // at it / its limit, and how many wait in relay for it.
  const nowAt = (id: unknown): string => {
    const l = live?.endpoints?.[String(id)];
    return l ? ` · ${l[0]}/${l[2]} now${l[1] ? ` · ${l[1]} waiting` : ''}` : '';
  };
  const breakRows = (byEndpoint?.source ?? []).map((r) => ({
    name: String(r[0]),
    stat: `${fmt(Number(r[1]))} req · ${fmt(Number(r[2]) + Number(r[3]))} tok${nowAt(r[6])}`,
    share: Number(r[5]),
    active: r[6] === activeId,
  }));

  const dailyTitle = rangeId === '30d' ? 'Tokens per day · 30d'
    : rangeId === '1y' ? 'Tokens per day · 1y'
    : rangeId === 'custom' ? 'Tokens per day · range' : 'Tokens per day · 7d';

  const panelCard: CSSProperties = {
    height: '100%', display: 'flex', flexDirection: 'column',
    background: C.bgCard, border: `1px solid ${C.border}`, borderRadius: 8,
    padding: '12px 14px',
  };
  const panelTitle: CSSProperties = {
    font: `600 11px ${SANS}`, letterSpacing: '.07em',
    textTransform: 'uppercase', color: C.textMut,
  };

  return (
    <div style={{
      padding: '14px 18px 24px', display: 'flex', flexDirection: 'column',
      gap: 12,
    }}>
      {/* controls */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <div style={{
          display: 'flex', background: C.bgInset,
          border: `1px solid ${C.border}`, borderRadius: 7, padding: 2, gap: 2,
        }}>
          {RANGES.map(([id, label]) => (
            <div key={id} onClick={() => setRange(id)} style={segStyle(rangeId === id)}>
              {label}
            </div>
          ))}
        </div>
        <div style={{
          display: 'flex', background: C.bgInset,
          border: `1px solid ${C.border}`, borderRadius: 7, padding: 2, gap: 2,
        }}>
          {DETAILS.map(([id, label]) => (
            <div key={id} onClick={() => setDetail(id)}
              style={segStyle(detail === id)}>
              {label}
            </div>
          ))}
        </div>
        {rangeId === 'custom' && (
          <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
            <input type="date" value={customFrom}
              onChange={(e) => setCustomFrom(e.target.value)}
              style={{
                background: C.bgInset, border: `1px solid ${C.borderStrong}`,
                borderRadius: 6, color: C.text, padding: '4px 8px',
                font: `400 11px ${MONO}`, colorScheme: 'dark',
              }} />
            <span style={{ color: C.textDim }}>→</span>
            <input type="date" value={customTo}
              onChange={(e) => setCustomTo(e.target.value)}
              style={{
                background: C.bgInset, border: `1px solid ${C.borderStrong}`,
                borderRadius: 6, color: C.text, padding: '4px 8px',
                font: `400 11px ${MONO}`, colorScheme: 'dark',
              }} />
          </div>
        )}
        <div style={{ flex: 1 }} />
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          <span style={{
            font: `500 10px ${SANS}`, letterSpacing: '.06em',
            textTransform: 'uppercase', color: C.textDim,
          }}>Layout</span>
          <div style={{
            display: 'flex', background: C.bgInset,
            border: `1px solid ${C.border}`, borderRadius: 7, padding: 2, gap: 2,
          }}>
            {LAYOUTS.map(([id, label]) => (
              <div key={id} onClick={() => pickLayout(id)} style={segStyle(layout === id)}>
                {label}
              </div>
            ))}
          </div>
        </div>
      </div>

      {/* KPI row */}
      <div style={{ display: 'flex', gap: compact ? 10 : 12, flexWrap: 'wrap' }}>
        {kpis.map(([label, value, sub, color]) => (
          <div key={label} style={{
            flex: 1, minWidth: 120, display: 'flex', flexDirection: 'column',
            gap: 3, background: C.bgCard, border: `1px solid ${C.border}`,
            borderRadius: 8, padding: compact ? '9px 12px' : '12px 14px',
          }}>
            <span style={{
              font: `500 10px ${SANS}`, letterSpacing: '.07em',
              textTransform: 'uppercase', color: C.textMut,
            }}>{label}</span>
            <span style={{
              font: `700 ${compact ? 17 : 20}px ${MONO}`, color,
              opacity: summaryQ.loading ? 0.35 : 1, transition: 'opacity .15s',
            }}>{summaryQ.loading && !summary ? '…' : value}</span>
            <span style={{ font: `400 10.5px ${MONO}`, color: C.textDim }}>{sub}</span>
          </div>
        ))}
      </div>

      {/* chart grid */}
      <div style={{
        display: 'grid', gridTemplateColumns: 'repeat(12,1fr)', gap: 12,
      }}>
        <div style={pstyle('combo')}>
          <div style={panelCard}>
            <div style={{
              display: 'flex', alignItems: 'baseline',
              justifyContent: 'space-between', marginBottom: 4,
            }}>
              <span style={panelTitle}>Request volume &amp; tokens</span>
              <span style={{ font: `400 10px ${MONO}`, color: C.textDim }}>
                {GRAN[rangeId][detail]} · drag to zoom
              </span>
            </div>
            <EChart option={comboOpt} loading={volumeQ.loading || tokensQ.loading}
              error={volumeQ.error || tokensQ.error}
              loadingLabel={`Loading ${rangeLabel}…`} resetKey={`${rangeKey}:${detail}`} />
          </div>
        </div>

        <div style={pstyle('conc')}>
          <LiveConcurrency live={live} streaming={streaming} card={panelCard} title={panelTitle} />
        </div>

        <div style={pstyle('hod')}>
          <div style={panelCard}>
            <span style={{ ...panelTitle, marginBottom: 4 }}>
              Tokens by hour of day
            </span>
            <EChart option={hodOpt} loading={byHourQ.loading} error={byHourQ.error} />
          </div>
        </div>

        <div style={pstyle('daily')}>
          <div style={panelCard}>
            <span style={{ ...panelTitle, marginBottom: 4 }}>{dailyTitle}</span>
            <EChart option={dailyOpt} loading={byDayQ.loading} error={byDayQ.error}
              loadingLabel={`Loading ${dailyRange.id === '7d' ? '7D' : rangeLabel}…`} resetKey={dailyKey} />
          </div>
        </div>

        <div style={pstyle('break')}>
          <div style={{ ...panelCard, overflow: 'hidden' }}>
            <span style={{ ...panelTitle, marginBottom: 10 }}>By endpoint</span>
            <div style={{
              display: 'flex', flexDirection: 'column', gap: 11,
              overflowY: 'auto',
              opacity: byEndpointQ.loading && byEndpoint ? 0.35 : 1, transition: 'opacity .15s',
            }}>
              {breakRows.length === 0 && (
                <span style={{ font: `400 11px ${SANS}`, color: C.textDim }}>
                  {byEndpointQ.loading ? `loading ${rangeLabel}…` : 'no traffic in range'}
                </span>
              )}
              {breakRows.map((b) => (
                <div key={b.name} style={{
                  display: 'flex', flexDirection: 'column', gap: 4,
                }}>
                  <div style={{
                    display: 'flex', justifyContent: 'space-between',
                    alignItems: 'baseline',
                  }}>
                    <span style={{ font: `500 11.5px ${MONO}` }}>{b.name}</span>
                    <span style={{ font: `400 10.5px ${MONO}`, color: C.textMut }}>
                      {b.stat}
                    </span>
                  </div>
                  <div style={{
                    height: 5, borderRadius: 3, background: C.bgRow,
                    overflow: 'hidden',
                  }}>
                    <div style={{
                      height: '100%', width: `${b.share * 100}%`,
                      borderRadius: 3,
                      background: b.active ? ACCENT : C.borderHover,
                    }} />
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
