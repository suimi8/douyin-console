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
    q.update(extra); qs=urllib.parse.urlencode(q,safe="|")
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
    except urllib.error.HTTPError as e: return {"err":e.code},0
j,n=go("/aweme/v1/web/mix/list/",{"sec_user_id":SEC,"req_from":"channel_pc_web","cursor":0,"count":12})
mi=j.get("mix_infos") or []
print("蜜蜂少女 mix_infos = %d 个"%len(mi))
for it in mi[:8]:
    st=it.get("statis") or {}
    print("  mix_id=%-20s %s"%(it.get("mix_id"),(it.get("mix_name") or "")[:26]))
    print("     更新至%d集 | 状态%s | 封面%s"%(st.get("updated_to_episode",0),
          it.get("mix_status"),bool(it.get("cover_url") or it.get("cover_url_list"))))
if mi:
    first=mi[0]
    mid=first.get("mix_id")
    print("\n=== 用 mix_id 取合集内作品 mix/aweme ===")
    time.sleep(2.5)
    j2,n2=go("/aweme/v1/web/mix/aweme/",{"mix_id":mid,"cursor":0,"count":20})
    aw=j2.get("aweme_list") or []
    print("  sc=%s %dB aweme_list=%d keys=%s"%(j2.get("status_code"),n2,len(aw),
          [k for k in j2.keys() if k not in("log_pb","extra")][:6]))
    for a in aw[:5]:
        v=a.get("video") or {}; pa=v.get("play_addr") or {}
        print("     %s %6.1fMB %s"%(a.get("aweme_id"),(pa.get("data_size") or 0)/1048576,
              (a.get("desc") or "")[:28]))
c.close()
