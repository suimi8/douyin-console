import io,os,sys,time
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient
c=DouyinClient(delay=2.5,verbose=False)
SEC="MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"
favs=c.user_favorites(SEC,pages=1)
img=[a for a in favs if c.is_image_post(a)][0]
picks=c.pick_images(img,prefer_original=True)
print("图文 %s  共 %d 张图 -> %d 条去重直链 (期望 %d)"%(img.get("aweme_id"),
      len(img.get("images") or []),len(picks),len(img.get("images") or [])))
import collections
print("格式分布: %s"%dict(collections.Counter(p[4] for p in picks)))
print("类型分布: %s"%dict(collections.Counter(p[1] for p in picks)))
print("\n前3条:")
for idx,kind,w,h,ext,u in picks[:3]:
    print("  [%02d] %-10s %-5s %sx%d  %s"%(idx,kind,ext,w,h,u[:62]))
time.sleep(1.5)
print("\n=== 下载全部 %d 张（原图优先）==="%len(picks))
dst=os.path.abspath(os.path.join("..","out","dl_imgs"))
c.verbose=True
got=c.download_post_media(img,dst,prefix="p")
c.verbose=False
print("\n下载 %d 个文件"%len(got))
tot=0
for g in got:
    p=os.path.join(dst,g["file"])
    sz=os.path.getsize(p) if os.path.exists(p) else 0
    tot+=sz
    head=open(p,"rb").read(4) if sz else b""
    tag="JPEG" if head[:3]==b"\xff\xd8\xff" else ("WEBP" if head[:4]==b"RIFF" else ("PNG" if head[:4]==b"\x89PNG" else "?"))
    print("  %-14s %-10s %-5s %7.1fKB  %s"%(g["file"],g.get("size",""),
          os.path.splitext(g["file"])[1],sz/1024,tag))
print("\n总计 %.1f MB"%(tot/1048576))
c.close()
