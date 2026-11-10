import io,os,sys,re,time,json,urllib.parse,urllib.request,urllib.error
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import douyin_client_v5 as V5
from douyin_client_v5 import DouyinClient
from douyin_sign import web_sign
SEC=open("_sec.txt",encoding="utf-8").read().strip()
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
        return {"err":e.code,"msg":e.read()[:60].decode("utf-8","replace").strip()},0
    except Exception as e:
        return {"exc":str(e)[:40]},0
cands=[
 ("favorite/list   [喜欢?]", "/aweme/v1/web/favorite/list/", {"sec_user_id":SEC,"max_cursor":0,"min_cursor":0,"count":18}),
 ("favorite/list cursor", "/aweme/v1/web/favorite/list/", {"sec_user_id":SEC,"max_cursor":0,"count":18}),
 ("aweme/favorite   [收藏]", "/aweme/v1/web/aweme/favorite/", {"sec_user_id":SEC,"max_cursor":0,"min_cursor":0,"count":18}),
 ("user/recommend   [推荐?]", "/aweme/v1/web/user/recommend/", {"sec_user_id":SEC,"cursor":0,"count":20}),
 ("collects/list", "/aweme/v1/web/collects/list/", {"sec_user_id":SEC,"cursor":0,"count":20}),
 ("aweme/post       [作品]", "/aweme/v1/web/aweme/post/", {"sec_user_id":SEC,"max_cursor":0,"count":10}),
]
print("="*80); print("候选接口探测  sec_uid=%s"%SEC[:36]); print("="*80)
for tag,path,extra in cands:
    j,n=go(tag,path,extra)
    if "err" in j or "exc" in j:
        print("  %-24s %s"%(tag, j.get("err") or j.get("exc")))
    else:
        lst=j.get("aweme_list"); nl=len(lst) if isinstance(lst,list) else 0
        keys=[k for k in j.keys() if k not in("log_pb","extra")]
        print("  %-24s sc=%-5s %6dB aweme_list=%-3d keys=%s"%(tag,j.get("status_code"),n,nl,keys[:6]))
        if nl:
            a=lst[0]; au=a.get("author") or {}
            print("       首条 %s | %s"%(a.get("aweme_id"),(a.get("desc") or "")[:24]))
            print("       该视频作者: %s"%(au.get("nickname","")[:18]))
    time.sleep(2.5)
c.close()
