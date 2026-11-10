import io,os,sys,re,time
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient, resolve_short_url
SHORT="https://v.douyin.com/tcdRrz_Ne5o/"
final,html=resolve_short_url(SHORT)
print("最终URL: %s"%final[:120])
m=re.search(r"/user/([A-Za-z0-9_\-]{30,})",final) or re.search(r"sec_uid=([A-Za-z0-9_\-]{30,})",final) \
  or re.search(r"/user/([A-Za-z0-9_\-]{30,})",html)
SEC=m.group(1) if m else None
print("sec_uid = %s"%SEC)
open("_sec.txt","w").write(SEC or "")
c=DouyinClient(delay=2.5,verbose=False)
u=(c.profile(SEC).get("user") or {}) if SEC else {}
print("\n档案: %s | 作品%s 粉丝%s 获赞%s"%(u.get("nickname"),u.get("aweme_count"),
      u.get("follower_count"),u.get("total_favorited")))
print("favoriting_count(收藏)=%s  sec_uid确认=%s"%(u.get("favoriting_count"),SEC[:24]))
time.sleep(2)
cands=[
 ("favorite/list  [喜欢?]", "/aweme/v1/web/favorite/list/",
   {"sec_user_id":SEC,"max_cursor":0,"min_cursor":0,"count":18}),
 ("user/recommend  [推荐?]", "/aweme/v1/web/user/recommend/",
   {"sec_user_id":SEC,"cursor":0,"count":20}),
 ("aweme/favorite [收藏]", "/aweme/v1/web/aweme/favorite/",
   {"sec_user_id":SEC,"max_cursor":0,"min_cursor":0,"count":18}),
 ("collects/list    [合集?]", "/aweme/v1/web/collects/list/",
   {"sec_user_id":SEC,"cursor":0,"count":20}),
 ("related/recommend", "/aweme/v1/web/related/recommend/",
   {"aweme_id":"7675046779854785832","count":10}),
]
print("\n"+"="*76); print("候选接口探测"); print("="*76)
for tag,path,extra in cands:
    j=c.request_path(path,extra) if hasattr(c,"request_path") else None
    if j is None:
        # 走底层
        import urllib.parse,urllib.request,urllib.error
        from douyin_sign import web_sign
        q=dict(__import__("douyin_client_v5").CLIENT_PARAMS)
        q["version_code"]="170400"; q["webid"]=c.sig["webid"]; q["uifid"]=c.sig.get("uifid","")
        if c.sig.get("fp"): q["fp"]=q["verifyFp"]=c.sig["fp"]
        if c.sig.get("msToken"): q["msToken"]=c.sig["msToken"]
        q.update(extra)
        qs=urllib.parse.urlencode(q,safe="|")
        s=c.signer.sign(qs)
        h={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.7103.59 Safari/537.36",
           "Referer":"https://www-hj.douyin.com/","Origin":"https://www.douyin.com","Cookie":c.cookie_str,
           "Accept":"application/json, text/plain, */*","X-Bogus":s["X-Bogus"],"X-MS-STUB":s["msStub"]}
        url="https://www-hj.douyin.com"+path+"?"+qs+"&a_bogus="+urllib.parse.quote(s["X-Bogus"],safe="")
        url,sig,eh=web_sign(url,c.cookie_str)
        if sig: h["x-secsdk-web-signature"]=sig; h["x-secsdk-web-expire"]=eh.get("x-secsdk-web-expire","")
        c._throttle()
        try:
            b=urllib.request.urlopen(urllib.request.Request(url,headers=h),timeout=25,context=c.ctx).read()
            j=json.loads(b.decode("utf-8","replace"))
        except urllib.error.HTTPError as e:
            print("  %-26s HTTP%-4s %s"%(tag,e.code,e.read()[:50].decode("utf-8","replace").strip())); j=None
        except Exception as e:
            print("  %-26s EXC %s"%(tag,str(e)[:40])); j=None
    if j is None: time.sleep(2.5); continue
    n=len(j.get("aweme_list") or []) if isinstance(j.get("aweme_list"),list) else 0
    keys=[k for k in j.keys() if k not in("log_pb","extra")]
    print("  %-26s sc=%-5s aweme_list=%-3d keys=%s"%(tag,j.get("status_code"),n,keys[:6]))
    if n:
        a=(j["aweme_list"] or [])[0]
        au=a.get("author") or {}
        print("      首条: %s | %s | 收藏者:%s"%(a.get("aweme_id"),
              (a.get("desc") or "")[:26],au.get("nickname","")[:16]))
    time.sleep(2.5)
c.close()
