import io,os,sys,time,json,urllib.parse,urllib.request,urllib.error
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import douyin_client_v5 as V5
from douyin_client_v5 import DouyinClient
from douyin_sign import web_sign
SEC=open("_sec.txt",encoding="utf-8").read().strip()
c=DouyinClient(delay=2.5,verbose=False)
def go(path,extra,host="www-hj.douyin.com"):
    q=dict(V5.CLIENT_PARAMS); q["version_code"]="170400"
    q["webid"]=c.sig["webid"]; q["uifid"]=c.sig.get("uifid","")
    if c.sig.get("fp"): q["fp"]=q["verifyFp"]=c.sig["fp"]
    if c.sig.get("msToken"): q["msToken"]=c.sig["msToken"]
    q.update(extra)
    qs=urllib.parse.urlencode(q,safe="|")
    s=c.signer.sign(qs)
    h={"User-Agent":V5.UA,"Referer":"https://%s/"%host,"Origin":"https://www.douyin.com",
       "Cookie":c.cookie_str,"Accept":"application/json, text/plain, */*",
       "X-Bogus":s["X-Bogus"],"X-MS-STUB":s["msStub"]}
    url="https://%s%s?%s&a_bogus=%s"%(host,path,qs,urllib.parse.quote(s["X-Bogus"],safe=""))
    url,sig,eh=web_sign(url,c.cookie_str)
    if sig: h["x-secsdk-web-signature"]=sig; h["x-secsdk-web-expire"]=eh.get("x-secsdk-web-expire","")
    c._throttle()
    try:
        b=urllib.request.urlopen(urllib.request.Request(url,headers=h),timeout=25,context=c.ctx).read()
        return json.loads(b.decode("utf-8","replace")),len(b)
    except urllib.error.HTTPError as e:
        return {"err":e.code},0
print("=== 蜜蜂少女 collects/list 原始响应 ===")
j,n=go("/aweme/v1/web/collects/list/",{"sec_user_id":SEC,"cursor":0,"count":20})
print("sc=%s  %dB"%(j.get("status_code"),n))
print("keys: %s"%[k for k in j.keys() if k not in("log_pb","extra")])
print("total_number=%s  has_more=%s  cursor=%s"%(j.get("total_number"),j.get("has_more"),j.get("cursor")))
cl=j.get("collects_list")
print("collects_list: %s"%json.dumps(cl,ensure_ascii=False)[:200] if cl else "None")
time.sleep(2.5)
print("\n=== 换一个作品多的用户（老高启示录）===")
SEC2="MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"
j,n=go("/aweme/v1/web/collects/list/",{"sec_user_id":SEC2,"cursor":0,"count":20})
print("sc=%s  %dB  total=%s  n=%s"%(j.get("status_code"),n,j.get("total_number"),
      len(j.get("collects_list") or [])))
cl=j.get("collects_list") or []
for it in cl[:4]:
    print("   mix_id=%s  name=%s  count=%s"%(it.get("mix_id"),it.get("mix_name"),
          (it.get("statis") or {}).get("updated_to_episode") or it.get("aweme_count")))
c.close()
