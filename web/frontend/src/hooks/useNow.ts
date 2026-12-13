/** The current time, re-rendered every `ms` while the tab is visible: a clock
 * for charts whose window ends at "now" (not a poll: it fetches nothing). */

import { useEffect, useState } from 'react';

export function useNow(ms: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => { if (!document.hidden) setNow(Date.now()); }, ms);
    return () => clearInterval(id);
  }, [ms]);
  return now;
}
