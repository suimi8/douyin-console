import io,os,sys,re,time
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient, resolve_short_url
SHORT="https://v.douyin.com/6f2TFOdTrRw/"
final,html=resolve_short_url(SHORT)
print("="*76)
print("短链解析")
print("="*76)
print("  输入: %s"%SHORT)
print("  最终: %s"%final[:110])
m=re.search(r"/user/([A-Za-z0-9_\-]{30,})",final) or re.search(r"sec_uid=([A-Za-z0-9_\-]{30,})",final)
if not m:
    m=re.search(r"/user/([A-Za-z0-9_\-]{30,})",html) or re.search(r"sec_uid=([A-Za-z0-9_\-]{30,})",html)
if not m:
    print("  !! 无法解析 sec_uid"); sys.exit(1)
SEC=m.group(1)
print("  sec_uid = %s"%SEC)
c=DouyinClient(delay=2.0)
print("\n"+"="*76); print("用户档案"); print("="*76)
r=c.profile(SEC)
u=(r or {}).get("user") or {}
for k in ("nickname","uid","signature","aweme_count","follower_count",
          "following_count","total_favorited","favoriting_count","custom_verify"):
    v=u.get(k)
    if v not in (None,"",0):
        s=str(v).replace("\n"," / ")[:90]
        print("  %-20s %s"%(k,s))
print("\n"+"="*76); print("作品列表（自动分页）"); print("="*76)
posts=c.user_posts(SEC,pages=2,per=24)
print("\n  共 %d 条作品"%len(posts))
for i,a in enumerate(posts[:12],1):
    v=a.get("video") or {}; pa=v.get("play_addr") or {}
    au=a.get("author") or {}
    st=a.get("statistics") or {}
    p=c.pick_video(a)
    print("  %2d. %s  %6.1fMB  %-18s"%(i,a.get("aweme_id"),
          (p[1]/1048576) if p else 0, p[0] if p else "无直链"))
    print("      %s"%((a.get("desc") or "")[:58]))
    print("      %s | 赞%s 评%s 藏%s %s"%(au.get("nickname","")[:16],
          st.get("digg_count"),st.get("comment_count"),st.get("collect_count"),
          "图集" if a.get("images") else ""))
time.sleep(1.5)
print("\n"+"="*76); print("收藏列表（自动分页）"); print("="*76)
favs=c.user_favorites(SEC,pages=2,per=18)
print("\n  共 %d 条收藏"%len(favs))
for i,a in enumerate(favs[:8],1):
    v=a.get("video") or {}; pa=v.get("play_addr") or {}
    au=a.get("author") or {}
    p=c.pick_video(a)
    print("  %2d. %s  %6.1fMB  %s"%(i,a.get("aweme_id"),
          (p[1]/1048576) if p else 0,(a.get("desc") or "")[:34]))
    print("      收藏者: %s"%(au.get("nickname","")[:24]))
print("\n统计: %s"%c.stats)
c.close()
