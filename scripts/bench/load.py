"""N concurrent streaming chats against BASE, split over PROCS processes; plus a /health pinger."""
import asyncio, json, multiprocessing as mp, os, sys, time, statistics as st
import httpx
BASE, N, PROCS, PROMPT_KB = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
HEALTH = sys.argv[5] if len(sys.argv) > 5 else None
def pct(v, p):
    v = sorted(v); return v[min(len(v) - 1, int(len(v) * p))] if v else float("nan")
async def one(c, body, out):
    try:
        await _one(c, body, out)
    except Exception as e:  # one broken stream is an error, not a dead worker
        out["err"] += 1; k = type(e).__name__; out["kinds"][k] = out["kinds"].get(k, 0) + 1
async def _one(c, body, out):
    t0 = time.perf_counter(); last = None; gaps = []; ttft = None; n = 0
    async with c.stream("POST", BASE + "/v1/chat/completions", json=body, headers={"X-GAIFA-Purpose": "chat"}) as r:
        if r.status_code != 200:
            out["err"] += 1; k = f"HTTP {r.status_code}"; out["kinds"][k] = out["kinds"].get(k, 0) + 1; await r.aread(); return
        async for line in r.aiter_lines():
            if not line.startswith("data:"): continue
            now = time.perf_counter()
            if ttft is None: ttft = now - t0
            else: gaps.append(now - last)
            last = now; n += 1
    out["ttft"].append(ttft); out["gaps"].extend(gaps); out["dur"].append(time.perf_counter() - t0)
async def proc_main(k, q):
    prompt = "x" * (PROMPT_KB * 1024)
    body = {"model": "stub", "stream": True, "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": "hi"}]}
    out = {"ttft": [], "gaps": [], "dur": [], "err": 0, "kinds": {}}
    async with httpx.AsyncClient(timeout=600, limits=httpx.Limits(max_connections=k + 10)) as c:
        await asyncio.gather(*(one(c, body, out) for _ in range(k)))
    q.put(out)
def run_proc(k, q): asyncio.run(proc_main(k, q))
async def pinger(stop, lat):
    async with httpx.AsyncClient(timeout=30) as c:
        while not stop.is_set():
            t = time.perf_counter(); await c.get(HEALTH); lat.append(time.perf_counter() - t)
            await asyncio.sleep(0.1)
async def main():
    q = mp.Queue(); per = [N // PROCS + (1 if i < N % PROCS else 0) for i in range(PROCS)]
    ps = [mp.Process(target=run_proc, args=(k, q)) for k in per if k]
    stop = asyncio.Event(); lat = []
    pt = asyncio.create_task(pinger(stop, lat)) if HEALTH else None
    t0 = time.perf_counter()
    for p in ps: p.start()
    outs = []
    while len(outs) < len(ps):
        outs.append(await asyncio.to_thread(q.get))
    for p in ps: p.join()
    wall = time.perf_counter() - t0; stop.set()
    if pt: await pt
    ttft = sum((o["ttft"] for o in outs), []); gaps = sum((o["gaps"] for o in outs), []); err = sum(o["err"] for o in outs); kinds = {}
    for o in outs:
        for k, v in o["kinds"].items(): kinds[k] = kinds.get(k, 0) + v
    ms = lambda x: round(x * 1000, 1)
    print(json.dumps({"N": N, "ok": len(ttft), "err": err, "wall_s": round(wall, 2), "errors": kinds,
        "ttft_p50": ms(pct(ttft, .5)), "ttft_p99": ms(pct(ttft, .99)),
        "gap_p50": ms(pct(gaps, .5)), "gap_p99": ms(pct(gaps, .99)), "gap_max": ms(max(gaps) if gaps else 0),
        "health_p50": ms(pct(lat, .5)) if lat else None, "health_p99": ms(pct(lat, .99)) if lat else None,
        "health_max": ms(max(lat)) if lat else None}))
asyncio.run(main())
