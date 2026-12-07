import frida
import sys
import time
import threading
import json
import os

TARGET = r"E:\douyin\douyin.exe"
HOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"protocol\hook_sign.js")
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), r"out\frida_sign.jsonl")

os.makedirs(os.path.dirname(OUT), exist_ok=True)
fout = open(OUT, "w", encoding="utf-8", buffering=1)

mode = sys.argv[1] if len(sys.argv) > 1 else "spawn"
secs = int(sys.argv[2]) if len(sys.argv) > 2 else 90

def on_message(message, data):
    try:
        rec = {"t": round(time.time(), 3), "msg": message}
        fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        fout.write('{"err":"%s"}\n' % e)

session = None
pid = None

if mode == "spawn":
    pid = frida.get_local_device().spawn([TARGET])
    session = frida.attach(pid)
else:
    session = frida.attach("douyin")

script = session.create_script(open(HOOK, encoding="utf-8").read())
script.on("message", on_message)
script.load()

if mode == "spawn":
    frida.get_local_device().resume(pid)

print("attached pid=%s mode=%s window=%ds" % (pid, mode, secs), flush=True)

def detached(reason, crash):
    print("DETACHED reason=%s crash=%s" % (reason, crash), flush=True)
    fout.write(json.dumps({"detached": reason, "crash": crash}) + "\n")
    os._exit(0)

session.on("detached", detached)

try:
    time.sleep(secs)
except KeyboardInterrupt:
    pass

print("done, lines=%d" % sum(1 for _ in open(OUT, encoding="utf-8")), flush=True)