import io,os,sys,time,json,urllib.parse,urllib.request,urllib.error
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
import douyin_client_v5 as V5
from douyin_client_v5 import DouyinClient
from douyin_sign import web_sign
SEC=open("_sec.txt",encoding="utf-8").read().strip()
c=DouyinClient(delay=2.5,verbose=False)
def go(tag,path,extra,host="www.douyin.com"):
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
        return {"err":e.code,"msg":e.read()[:50].decode("utf-8","replace").strip()},0
    except Exception as e:
        return {"exc":str(e)[:40]},0

print("="*80); print("favorite/list 作为通知流测试"); print("="*80)
for tag,extra in [("裸",{"cursor":0,"count":20}),
                  ("is_new_notice",{"cursor":0,"count":20,"is_new_notice":1}),
                  ("sec_uid+notice",{"cursor":0,"count":20,"sec_uid":SEC,"is_new_notice":1}),
                  ("sec_uid",{"cursor":0,"count":20,"sec_uid":SEC})]:
    j,n=go(tag,"/aweme/v1/web/favorite/list/",extra)
    if "err" in j or "exc" in j:
        print("  %-16s %s"%(tag,j.get("err") or j.get("exc")))
    else:
        vl=j.get("video_list") or j.get("aweme_list") or j.get("list") or []
        print("  %-16s sc=%-4s %6dB keys=%-52s n=%d"%(tag,j.get("status_code"),n,
              ",".join([k for k in j.keys() if k not in("log_pb","extra")][:8]),len(vl)))
    time.sleep(2.5)

print("\n"+"="*80); print("对照：aweme/favorite（收藏）返回内容是谁的"); print("="*80)
j,n=go("收藏","/aweme/v1/web/aweme/favorite/",{"sec_user_id":SEC,"max_cursor":0,"min_cursor":0,"count":18},"www-hj.douyin.com")
lst=j.get("aweme_list") or []
print("  sc=%s  %d 条   响应字段 uid=%s sec_uid=%s"%(j.get("status_code"),len(lst),
      j.get("uid"),(j.get("sec_uid") or "")[:30]))
uids=set(); names=set()
for a in lst:
    au=a.get("author") or {}
    uids.add(au.get("uid")); names.add(au.get("nickname"))
print("  目标用户 uid=98978509924 (蜜蜂少女)")
print("  列表里视频的作者 uid 集合: %s"%uids)
print("  作者昵称: %s"%names)
c.close()
