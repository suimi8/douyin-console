import frida, sys, os, json, threading
HERE = os.path.dirname(os.path.abspath(__file__))
OUTDIR = os.path.abspath(os.path.join(HERE, "..", "out"))

HOOK = os.path.join(HERE, "cookie_scan.js")
OUT = os.path.join(OUTDIR, "cookie_scan.jsonl")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
fout = open(OUT, "w", encoding="utf-8", buffering=1)
lock = threading.Lock()

# 只扫 browser 进程（持有 CookieMonster）
pid = int(sys.argv[1]) if len(sys.argv) > 1 else 9396

dev = frida.get_local_device()
print("attaching pid=%d" % pid, flush=True)
s = dev.attach(pid)

def cb(m, d):
    with lock:
        fout.write(json.dumps(m.get("payload", m), ensure_ascii=False) + "\n")

sc = s.create_script(open(HOOK, encoding="utf-8").read())
sc.on("message", cb)
sc.load()
print("loaded, waiting...", flush=True)

for _ in range(900):
    import time
    time.sleep(1)
    try:
        with open(OUT, encoding="utf-8") as f:
            lines = f.readlines()
        if lines:
            last = json.loads(lines[-1])
            if last.get("kind") == "done":
                print("DONE %s" % last, flush=True)
                break
    except Exception:
        pass
print("lines=%d" % sum(1 for _ in open(OUT, encoding="utf-8")), flush=True)
