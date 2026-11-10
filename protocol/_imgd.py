import io,os,sys,time
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient
c=DouyinClient(delay=2.5)
print("\n【图文作品识别】")
SEC="MS4wLjABAAAAvhavx8JY6mwaNvcAanZP3Hb03UShO06VVlb8yyvNalLqJBAkVUPlDxSnKZsAZX8h"
favs=c.user_favorites(SEC,pages=1)
img=[a for a in favs if c.is_image_post(a)]
vid=[a for a in favs if not c.is_image_post(a)]
print("  收藏 %d 条：图文 %d，视频 %d"%(len(favs),len(img),len(vid)))
for a in img:
    imgs=c.pick_images(a,prefer_original=True)
    print("\n  aweme_id=%s  %s"%(a.get("aweme_id"),(a.get("desc") or "")[:34]))
    print("  共 %d 张，提取到 %d 条直链"%(len(a.get("images") or []),len(imgs)))
    kinds={}
    for k,px,ext,u in imgs: kinds[k]=kinds.get(k,0)+1
    print("  分类: %s"%kinds)
    for k,px,ext,u in imgs[:3]:
        print("     %-10s %-5s %s"%(k,ext,u[:66]))
time.sleep(1.5)
print("\n【下载图文（限前5张测试）】")
if img:
    a=img[0]
    import copy
    small=copy.deepcopy(a); small["images"]=small["images"][:5]
    dst=os.path.abspath(os.path.join("..","out","dl_imgs"))
    got=c.download_post_media(small,dst,prefix="test",prefer_original=True)
    print("\n  下载 %d 个文件"%len(got))
    for g in got:
        p=os.path.join(dst,g["file"])
        ex=os.path.exists(p)
        print("     %-16s %-10s %7.1fKB %s"%(g["file"],g["kind"],
              os.path.getsize(p)/1024 if ex else 0,"存在" if ex else "缺"))
c.close()
