import io,os,sys,time,json
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient
c=DouyinClient(delay=2.5,verbose=False)
found=None
kws=["图文","照片","风景","美食","摄影","穿搭","猫咪"]
for kw in kws:
    for off in (0,20,40):
        j=c.search(kw,offset=off,n=20)
        lst=j.get("data") or []
        if not isinstance(lst,list): break
        imgs=[(it.get("aweme_info") or it) for it in lst
              if isinstance(it,dict) and (it.get("aweme_info") or it).get("images")]
        if imgs:
            print("命中: 关键词'%s' offset=%d -> 图文 %d/%d 条"%(kw,off,len(imgs),len(lst)))
            found=imgs[0]; break
        time.sleep(1.2)
    if found: break
    time.sleep(1.2)
if not found:
    # 从已缓存的 post 列表里找
    p=os.path.join("..","out","signed_post.json")
    if os.path.exists(p):
        d=json.load(open(p,encoding="utf-8"))
        for a in d.get("aweme_list") or []:
            if a.get("images"): found=a; print("从 signed_post.json 命中图文"); break
if not found:
    print("仍未找到图文样本 —— 扫描作品/收藏/合集")
    SEC="MS4wLjABAAAAWlUQaAH2688He8qfhQs2j72jw38TlDsth3NQdCMOI6U"
    for src in ("post","favorite","mix"):
        if src=="post": items=c.user_posts(SEC,pages=1,per=24)
        elif src=="favorite": items=c.user_favorites(SEC,pages=1)
        else:
            ms=c.user_mixes(SEC); items=c.mix_videos(ms[0]["mix_id"],pages=1,per=10) if ms else []
        hit=[a for a in items if a.get("images")]
        print("  %-9s %d 条中图文 %d"%(src,len(items),len(hit)))
        if hit: found=hit[0]; break
        time.sleep(1.5)
if found:
    print("\n=== 图文样本 %s ==="%found.get("aweme_id"))
    print("aweme_type=%s media_type=%s images=%d"%(found.get("aweme_type"),
          found.get("media_type"),len(found.get("images") or [])))
    im=found["images"][0]
    print("\nimages[0] 全部键 (%d):"%len(im.keys()))
    for k in sorted(im.keys()):
        v=im[k]
        if isinstance(v,list): print("  %-18s list[%d] %s"%(k,len(v),str(v[0])[:64] if v else ""))
        elif isinstance(v,dict): print("  %-18s dict %s"%(k,sorted(v.keys())[:6]))
        else: print("  %-18s %s"%(k,str(v)[:64]))
    for key in ("image_infos","original_images","img_bitrate","vertical","download_addr"):
        v=found.get(key)
        print("\n顶层 %s: %s"%(key, ("list len=%d"%len(v)) if isinstance(v,list) else type(v).__name__))
        if isinstance(v,list) and v and isinstance(v[0],dict):
            print("   [0] 键: %s"%sorted(v[0].keys())[:14])
    json.dump(found,open(os.path.join("..","out","_img_sample.json"),"w",encoding="utf-8"),
              ensure_ascii=False,indent=1)
c.close()
