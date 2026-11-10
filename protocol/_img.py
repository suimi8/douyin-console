import io,os,sys,time,json
sys.stdout=io.TextIOWrapper(sys.stdout.buffer,encoding="utf-8",errors="replace")
sys.path.insert(0,os.path.dirname(os.path.abspath(__file__)))
from douyin_client_v5 import DouyinClient
c=DouyinClient(delay=2.5,verbose=False)
j=c.feed(40)
lst=j.get("aweme_list") or []
imgs=[a for a in lst if (a.get("images") or a.get("image_infos") or a.get("original_images"))]
print("feed %d 条，其中图文 %d 条"%(len(lst),len(imgs)))
if not imgs:
    print("feed 里没有图文样本，改用搜索")
    j=c.search("图文"); time.sleep(2)
    lst=j.get("data") or []
    imgs=[(it.get("aweme_info") or it) for it in lst if (it.get("aweme_info") or it).get("images")]
    print("搜索命中图文 %d 条"%len(imgs))
if imgs:
    a=imgs[0]
    print("\n=== 图文样本 aweme_id=%s ==="%(a.get("aweme_id")))
    print("aweme_type=%s  media_type=%s  images数=%d"%(a.get("aweme_type"),a.get("media_type"),
          len(a.get("images") or [])))
    im=a["images"][0]
    print("\nimages[0] 键 (%d): %s"%(len(im.keys()),sorted(im.keys())))
    for k in ("uri","url_list","width","height","video_model","label_large_url"):
        v=im.get(k)
        if isinstance(v,list): print("  %-14s list[%d] %s"%(k,len(v),(v[0][:70] if v else "")))
        else: print("  %-14s %s"%(k,str(v)[:70]))
    print("\n其他相关字段:")
    for k in ("image_infos","original_images","img_bitrate","vertical"):
        v=a.get(k)
        if isinstance(v,list): print("  %-18s list len=%d"%(k,len(v)))
        elif v is not None: print("  %-18s %s"%(k,str(v)[:50]))
    if a.get("image_infos"):
        ii=a["image_infos"][0]
        print("\nimage_infos[0] 键: %s"%sorted(ii.keys())[:20])
        for k in ("url_list","download_url_list","uri","width","height","crop"):
            v=ii.get(k)
            if isinstance(v,list): print("    %-18s list[%d] %s"%(k,len(v),(v[0][:66] if v else "")))
            elif v is not None: print("    %-18s %s"%(k,str(v)[:60]))
    v=a.get("video") or {}
    print("\nvideo.play_addr: %s"%(json.dumps(v.get("play_addr"),ensure_ascii=False)[:100] if v.get("play_addr") else "无"))
    print("video 键: %s"%sorted(v.keys())[:12])
c.close()
