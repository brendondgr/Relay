/** Chart option builders, ported 1:1 from the prototype's chartOpt() but
 * consuming the backend's ECharts dataset payloads. */

import type { EChartsCoreOption } from './echarts';
import { fmt, fmtBucket, fmtDay } from './format';
import { ACCENT, C } from './styles';
import type { RangeId, StatsDataset } from './types';

const axis = () => ({
  axisLine: { lineStyle: { color: C.border } },
  axisTick: { show: false },
  axisLabel: { color: C.axis, fontSize: 10, fontFamily: 'JetBrains Mono' },
  splitLine: { lineStyle: { color: C.bgHover } },
});

const tooltip = () => ({
  trigger: 'axis' as const,
  backgroundColor: '#161B26',
  borderColor: C.borderStrong,
  textStyle: { color: C.text, fontSize: 11, fontFamily: 'JetBrains Mono' },
  axisPointer: { lineStyle: { color: C.borderHover } },
});

/** Combined request volume + tokens in/out.
 *
 * Request volume stays a bar (green requests + stacked red errors) read on the
 * right-hand axis; tokens in/out are smooth area lines read on the left-hand
 * axis. Both datasets share the same time buckets, so the ``volume`` labels
 * drive the category axis. Legend swatch colours are set explicitly so the
 * "Tokens in" / "Tokens out" labels match the plotted line colours. */
export function volumeTokensOption(
  volume: StatsDataset, tokens: StatsDataset, range: RangeId,
): EChartsCoreOption {
  const A = axis();
  const labels = volume.source.map((r) => fmtBucket(String(r[0]), range));
  return {
    grid: { left: 52, right: 46, top: 30, bottom: 44 },
    tooltip: tooltip(),
    legend: {
      top: 0, right: 0, itemWidth: 12, itemHeight: 8,
      textStyle: { color: C.textMut, fontSize: 10, fontFamily: 'JetBrains Mono' },
      data: [
        { name: 'Tokens in', itemStyle: { color: C.cyan } },
        { name: 'Tokens out', itemStyle: { color: ACCENT } },
        { name: 'Requests', itemStyle: { color: C.green } },
        { name: 'Errors', itemStyle: { color: C.red } },
      ],
    },
    xAxis: {
      type: 'category', data: labels, ...A,
      splitLine: { show: false }, boundaryGap: true,
    },
    yAxis: [
      {
        type: 'value', name: 'tokens', position: 'left', ...A,
        nameTextStyle: { color: C.textDim, fontSize: 9, align: 'left' },
        axisLabel: { ...A.axisLabel, formatter: (v: number) => fmt(v) },
      },
      {
        type: 'value', name: 'requests', position: 'right', ...A,
        nameTextStyle: { color: C.textDim, fontSize: 9, align: 'right' },
        splitLine: { show: false },
        axisLabel: { ...A.axisLabel, formatter: (v: number) => fmt(v) },
      },
    ],
    dataZoom: [
      { type: 'inside', xAxisIndex: 0 },
      {
        type: 'slider', xAxisIndex: 0, height: 16, bottom: 4,
        borderColor: C.border, backgroundColor: C.bgSidebar,
        fillerColor: 'rgba(88,196,221,.12)',
        handleStyle: { color: C.borderStrong },
        textStyle: { color: C.textDim, fontSize: 9 },
      },
    ],
    series: [
      {
        name: 'Requests', type: 'bar', yAxisIndex: 1,
        data: volume.source.map((r) => r[1]),
        itemStyle: { color: C.green, borderRadius: [2, 2, 0, 0] },
        barMaxWidth: 14,
      },
      {
        name: 'Errors', type: 'bar', stack: 'e', yAxisIndex: 1,
        data: volume.source.map((r) => r[2]),
        itemStyle: { color: C.red }, barMaxWidth: 14,
      },
      {
        name: 'Tokens in', type: 'line', yAxisIndex: 0,
        data: tokens.source.map((r) => r[1]),
        showSymbol: false, smooth: 0.25,
        itemStyle: { color: C.cyan },
        lineStyle: { color: C.cyan, width: 1.5 },
        areaStyle: { color: 'rgba(88,196,221,.14)' },
      },
      {
        name: 'Tokens out', type: 'line', yAxisIndex: 0,
        data: tokens.source.map((r) => r[2]),
        showSymbol: false, smooth: 0.25,
        itemStyle: { color: ACCENT },
        lineStyle: { color: ACCENT, width: 1.5 },
        areaStyle: { color: 'rgba(255,178,36,.12)' },
      },
    ],
  };
}

/** Live concurrency: a step line over a window that ends at `now`.
 *
 * The x-axis counts back from now (-60s … now, or -5m … now) at fixed steps,
 * not clock times: clock labels were as wide as the gap between them in a
 * narrow panel, overlapped, and slid as the window moved. These are short and
 * stay put; the tooltip gives the clock time.
 *
 * The y-axis fits what is in flight (at least 0–4) instead of always running
 * to the slot limit: a few chats against a limit of 256 drew a flat line on
 * the floor that never seemed to move. The limit is drawn only once traffic
 * gets within reach of it. The last value is carried to `now`, so the line
 * keeps moving with the clock between changes. */
export function concurrencyOption(
  series: [number, number][], maxConcurrency: number, now: number, windowMs: number,
): EChartsCoreOption {
  const A = axis();
  const span = windowMs / 1000;
  const minutes = span > 120;
  const shown = series.filter(p => p[0] >= now - windowMs - 1000);
  const last = series.length ? series[series.length - 1]![1] : 0;
  const data = [...shown, [now, last] as [number, number]]
    .map(([t, n]) => [Math.max(-span, (t - now) / 1000), n]);
  const peak = Math.max(0, ...data.map(p => p[1]!));
  const top = Math.max(4, Math.ceil(peak * 1.25));
  const nearLimit = top >= maxConcurrency * 0.5;
  const clock = (ago: number) => new Date(now + ago * 1000).toLocaleTimeString([], { hour12: false });
  return {
    animation: false,
    grid: { left: 34, right: 16, top: 12, bottom: 22 },
    tooltip: {
      ...tooltip(),
      formatter: (ps: { value: [number, number] }[]) => {
        const [ago, n] = ps[0]!.value;
        return `${clock(ago)}<br/><b>${n}</b> in flight`;
      },
    },
    xAxis: {
      type: 'value', ...A, splitLine: { show: false },
      min: -span, max: 0, interval: minutes ? 60 : 15,
      axisLabel: {
        ...A.axisLabel, hideOverlap: true,
        formatter: (v: number) => (v === 0 ? 'now' : minutes ? `${v / 60}m` : `${v}s`),
      },
    },
    yAxis: {
      type: 'value', ...A, minInterval: 1,
      max: nearLimit ? Math.max(top, maxConcurrency) : top,
    },
    series: [{
      type: 'line', data, showSymbol: false, step: 'end',
      lineStyle: { color: ACCENT, width: 1.5 },
      areaStyle: { color: 'rgba(255,178,36,.12)' },
      markLine: nearLimit ? {
        silent: true, symbol: 'none',
        label: { color: C.red, fontSize: 9, fontFamily: 'JetBrains Mono', formatter: 'limit', position: 'insideStartTop' },
        lineStyle: { color: C.red, type: 'dashed', width: 1 },
        data: [{ yAxis: maxConcurrency }],
      } : undefined,
    }],
  };
}

/** Tokens by hour of day (0-23), stacked in/out bars. */
export function hourOfDayOption(data: StatsDataset): EChartsCoreOption {
  const A = axis();
  return {
    grid: { left: 48, right: 8, top: 12, bottom: 24 },
    tooltip: tooltip(),
    xAxis: {
      type: 'category',
      data: data.source.map((r) => String(r[0]).padStart(2, '0')),
      ...A, splitLine: { show: false },
    },
    yAxis: {
      type: 'value', ...A,
      axisLabel: { ...A.axisLabel, formatter: (v: number) => fmt(v) },
    },
    series: [
      {
        name: 'in', type: 'bar', stack: 't',
        data: data.source.map((r) => r[1]),
        itemStyle: { color: C.cyan }, barMaxWidth: 10,
      },
      {
        name: 'out', type: 'bar', stack: 't',
        data: data.source.map((r) => r[2]),
        itemStyle: { color: ACCENT, borderRadius: [2, 2, 0, 0] },
        barMaxWidth: 10,
      },
    ],
  };
}

/** Tokens per day: grouped in/out bars. */
export function dailyOption(data: StatsDataset): EChartsCoreOption {
  const A = axis();
  return {
    grid: { left: 48, right: 8, top: 12, bottom: 24 },
    tooltip: tooltip(),
    xAxis: {
      type: 'category',
      data: data.source.map((r) => fmtDay(String(r[0]))),
      ...A, splitLine: { show: false },
    },
    yAxis: {
      type: 'value', ...A,
      axisLabel: { ...A.axisLabel, formatter: (v: number) => fmt(v) },
    },
    series: [
      {
        name: 'in', type: 'bar',
        data: data.source.map((r) => r[1]),
        itemStyle: { color: C.cyan, borderRadius: [2, 2, 0, 0] },
        barMaxWidth: 12,
      },
      {
        name: 'out', type: 'bar',
        data: data.source.map((r) => r[2]),
        itemStyle: { color: ACCENT, borderRadius: [2, 2, 0, 0] },
        barMaxWidth: 12,
      },
    ],
  };
}
