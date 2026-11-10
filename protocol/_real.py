import json,io,sys,os,ssl,time,urllib.parse,urllib.request,urllib.error
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,"protocol")
from bogus_bridge import BogusSigner
OUT="out"
C=json.load(open(os.path.join(OUT,"cookie_parsed.json"),encoding="utf-8"))
U=json.load(open(os.path.join(OUT,"real_urls.json"),encoding="utf-8"))
uf=max((v for r in U.values() for v in r.get("query",{}).get("uifid",[])),key=len,default="")
CTX=ssl.create_default_context();CTX.check_hostname=False;CTX.verify_mode=ssl.CERT_NONE
H={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
   "Referer":"https://www.douyin.com/","Cookie":"; ".join("%s=%s"%(k,v) for k,v in C.items()),
   "Accept":"application/json, text/plain, */*"}
COMMON={"aid":"6383","channel":"channel_pc_web","pc_client_type":"2","version_code":"170400",
  "browser_language":"zh-CN","browser_platform":"Win32","browser_name":"Chrome","browser_version":"138.0.0.0",
  "os_name":"Windows","os_version":"10","platform":"PC","device_platform":"webapp",
  "webid":"7630150606146504226","uifid":uf,"cookie_enabled":"true","screen_width":"1707","screen_height":"1067"}
sg=BogusSigner()
# 客户端真实使用的业务接口（排除静态资源/CDN）
real=[p for p in U if p.startswith("/aweme/v1/web/") or p.startswith("/aweme/v1/creator")]
print("=== 客户端真实业务接口复现（含签名）===")
ok=0; bad=[]
for p in sorted(real):
    q=dict(COMMON); qs=urllib.parse.urlencode(q,safe="|")
    s=sg.sign(qs); h=dict(H); h["X-Bogus"]=s["X-Bogus"]; h["X-MS-STUB"]=s["msStub"]
    url="https://www.douyin.com"+p+"?"+qs+"&a_bogus="+urllib.parse.quote(s["X-Bogus"],safe="")
    v="?"
    try:
        with urllib.request.urlopen(urllib.request.Request(url,headers=h),timeout=18,context=CTX) as r:
            b=r.read()
            try:
                j=json.loads(b.decode("utf-8","replace")); sc=j.get("status_code")
                v="OK sc=%s %dB"%(sc,len(b)) if sc==0 else "SC%s %s"%(sc,str(j.get("status_msg") or "")[:34])
                if sc==0: ok+=1
                else: bad.append((p,v))
            except Exception: v="NONJSON %dB"%len(b)
    except urllib.error.HTTPError as e:
        t=e.read()[:60].decode("utf-8","replace")
        v=("ARGUS" if "Argus" in t else ("404" if "Unsupported path" in t else "HTTP%d"%e.code))
        bad.append((p,v))
    except Exception as e: v="EXC"
    print("  %-22s %s"%(v,p)); time.sleep(0.4)
sg.close()
print("\n成功 %d / %d"%(ok,len(real)))
if bad:
    print("未通过:")
    for p,v in bad: print("   %-20s %s"%(v,p))
