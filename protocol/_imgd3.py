import io,os,sys,time,collections
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient
c=DouyinClient(delay=2.5,verbose=False)
SEC="MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"
favs=c.user_favorites(SEC,pages=1)
img=[a for a in favs if c.is_image_post(a)][0]
picks=c.pick_images(img,prefer_original=True)
print("图文 %s  %d 张图 -> %d 条直链"%(img.get("aweme_id"),len(img["images"]),len(picks)))
print("格式: %s  类型: %s"%(dict(collections.Counter(p[4] for p in picks)),
                            dict(collections.Counter(p[1] for p in picks))))
print("\n前5条:")
for idx,kind,w,h,ext,u in picks[:5]:
    print("  [%02d] %-10s %-5s %sx%d"%(idx,kind,ext,w,h))
    print("       %s"%u[-78:])
time.sleep(1.5)
dst=os.path.abspath(os.path.join("..","out","dl_imgs"))
c.verbose=True
got=c.download_post_media(img,dst,prefix="p")
c.verbose=False
print("\n=== 校验 ===")
tot=0; kinds=collections.Counter()
for g in got:
    p=os.path.join(dst,g["file"]); sz=os.path.getsize(p) if os.path.exists(p) else 0
    tot+=sz
    head=open(p,"rb").read(4) if sz else b""
    tag="JPEG" if head[:3]==b"\xff\xd8\xff" else ("WEBP" if head[:4]==b"RIFF" else ("PNG" if head[:4]==b"\x89PNG" else "MP4" if sz>100000 else "?"))
    kinds[tag]+=1
print("  %d 个文件  总计 %.1f MB  类型 %s"%(len(got),tot/1048576,dict(kinds)))
c.close()
