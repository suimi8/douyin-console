import io,os,sys,time,json,urllib.parse,urllib.request,urllib.error
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import douyin_client_v5 as V5
from douyin_client_v5 import DouyinClient
from douyin_sign import web_sign
SEC=open("_sec.txt",encoding="utf-8").read().strip()
SEC2="MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"
c=DouyinClient(delay=2.5,verbose=False)
def go(tag,path,extra,host="www-hj.douyin.com"):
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
        return {"err":e.code,"m":e.read()[:50].decode("utf-8","replace").strip()},0
print("="*82); print("collects/list 正确形式（不传 sec_user_id）"); print("="*82)
j,n=go("我的合集","/aweme/v1/web/collects/list/",{"cursor":0,"count":20})
cl=j.get("collects_list")
print("  sc=%s %dB total=%s has_more=%s n=%s"%(j.get("status_code"),n,j.get("total_number"),
      j.get("has_more"),len(cl) if isinstance(cl,list) else 0))
for it in (cl or [])[:5]:
    print("     collects_id=%s name=%s"%(it.get("collects_id"),it.get("collects_name") or it.get("name")))
    print("       keys=%s"%[k for k in it.keys()][:10])
time.sleep(2.5)
print("\n"+"="*82); print("mix/list 补 list_scene"); print("="*82)
for nm,s in [("蜜蜂少女",SEC),("老高启示录",SEC2)]:
    for scene in ["","mix_list","post_tab"]:
        j,n=go(nm,"/aweme/v1/web/mix/list/",{"sec_user_id":s,"req_from":"channel_pc_web",
              "cursor":0,"count":12,"list_scene":scene})
        keys=[k for k in j.keys() if k not in("log_pb","extra")]
        ml=j.get("mix_list") or j.get("aweme_list")
        print("  %-10s scene=%-10s sc=%-4s %6dB keys=%-38s n=%s"%(nm,repr(scene),
              j.get("status_code"),n,",".join(keys[:6]),len(ml) if isinstance(ml,list) else 0))
        if isinstance(ml,list) and ml:
            for it in ml[:3]:
                print("       mix_id=%s name=%s"%(it.get("mix_id"),it.get("mix_name")))
        time.sleep(2.5)
    print()
c.close()
