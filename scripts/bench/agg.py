import sys, collections
self_c, incl = collections.Counter(), collections.Counter(); tot = 0
for line in open(sys.argv[1]):
    stack, _, n = line.rstrip().rpartition(" ")
    n = int(n); frames = stack.split(";")
    if any("select" in f and "epoll" in f or "_run_once" in f and f == frames[-1] for f in frames[-1:]): pass
    tot += n
    leaf = frames[-1]
    self_c[leaf] += n
    seen = set()
    for f in frames:
        k = f.split(" (")[0] + " (" + f.split("/")[-1] if "/" in f else f
        if k not in seen: incl[k] += n; seen.add(k)
print("total samples", tot)
print("--- self top 25"); [print(f"{c/tot*100:5.1f}% {f[:150]}") for f, c in self_c.most_common(25)]
print("--- inclusive top 45"); [print(f"{c/tot*100:5.1f}% {f[:150]}") for f, c in incl.most_common(45)]
