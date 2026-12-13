"""cpu.py <port> -- run load.py args...: CPU seconds the process(es) listening on <port> used during the run."""
import os, subprocess, sys, json
port = sys.argv[1]; rest = sys.argv[3:]
def pids():
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    ps = {int(x.split("=")[1]) for x in out.replace(",", " ").split() if x.startswith("pid=")}
    # include children (nginx workers etc.)
    allp = set(ps)
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                if int(open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split()[1]) in ps: allp.add(int(p))
            except Exception: pass
    return allp
def cpu(ps):
    t = 0
    for p in ps:
        try:
            f = open(f"/proc/{p}/stat").read().rsplit(")", 1)[1].split(); t += int(f[11]) + int(f[12])
        except Exception: pass
    return t / os.sysconf("SC_CLK_TCK")
ps = pids(); c0 = cpu(ps)
out = subprocess.run(["taskset", "-c", "16-31", sys.executable, "load.py", *rest], capture_output=True, text=True)
c1 = cpu(ps)
try: r = json.loads(out.stdout.strip().splitlines()[-1])
except Exception: print(out.stdout, out.stderr); sys.exit(1)
r["cpu_s"] = round(c1 - c0, 2); r["cpu_ms_per_stream"] = round((c1 - c0) * 1000 / max(1, r["ok"]), 2)
print(json.dumps(r))
