import frida
import sys, time, json, os, threading

HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"protocol\hook_sign.js")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\frida_sign2.jsonl")
os.makedirs(os.path.dirname(OUT), exist_ok=True)
fout = open(OUT, "w", encoding="utf-8", buffering=1)
lock = threading.Lock()
secs = int(sys.argv[1]) if len(sys.argv) > 1 else 60

dev = frida.get_local_device()
procs = dev.enumerate_processes()
targets = [p for p in procs if p.name.lower().startswith("douyin")]
print("found %d douyin procs" % len(targets), flush=True)

sessions = []
for p in targets:
    try:
        s = dev.attach(p.pid)
        sc = s.create_script(open(HOOK, encoding="utf-8").read())
        def mk(pid):
            def cb(message, data):
                with lock:
                    fout.write(json.dumps({"pid": pid, "msg": message}, ensure_ascii=False) + "\n")
            return cb
        sc.on("message", mk(p.pid))
        sc.load()
        sessions.append((p.pid, s, sc))
        print("attached pid=%d" % p.pid, flush=True)
    except Exception as e:
        print("fail pid=%d %s" % (p.pid, e), flush=True)

print("hooking %d procs, window %ds" % (len(sessions), secs), flush=True)
time.sleep(secs)
print("done lines=%d" % sum(1 for _ in open(OUT, encoding="utf-8")), flush=True)