import frida, sys, os, json, threading, time

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"protocol\wire_hook.js")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\wire_hook.jsonl")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
fout = open(OUT, "w", encoding="utf-8", buffering=1)
lock = threading.Lock()
secs = int(sys.argv[1]) if len(sys.argv) > 1 else 70

dev = frida.get_local_device()
procs = [p for p in dev.enumerate_processes() if p.name.lower().startswith("douyin")]
print("procs=%d" % len(procs), flush=True)
sessions = []
for p in procs:
    try:
        s = dev.attach(p.pid)
        sc = s.create_script(open(HOOK, encoding="utf-8").read())
        def mk(pid):
            def cb(m, d):
                with lock:
                    fout.write(json.dumps({"pid": pid, "p": m.get("payload", m)}, ensure_ascii=False) + "\n")
            return cb
        sc.on("message", mk(p.pid))
        sc.load()
        sessions.append(s)
        print("attached %d" % p.pid, flush=True)
    except Exception as e:
        print("fail %d %s" % (p.pid, e), flush=True)

# 触发流量：让应用刷新页面（模拟用户点击刷新区域不可行，改为等待其自身轮询）
time.sleep(secs)
print("lines=%d" % sum(1 for _ in open(OUT, encoding="utf-8")), flush=True)