#!/usr/bin/env bash
# =============================================================================
# purge_secrets_history.sh —— 从 git 全部历史中清除泄露的凭据（阶段1安全止血）
# =============================================================================
# 作用:
#   1. 将敏感路径(含凭据的文件/目录)从所有历史提交中移除;
#   2. 对保留文件(协议文档等)历史内容中内嵌的真实凭据值做文本脱敏
#      (git filter-repo --replace-text);
#   3. 后置验证: 敏感路径历史为空 + 全部可达 blob 无凭据残留;
#   4. 清理 refs/original 残留与 reflog, 物理回收对象。
#
# 用法(必须在仓库根、工作区干净时执行):
#   bash scripts/purge_secrets_history.sh
#
# 重要约束:
#   * 本脚本绝不执行 git push; 历史重写后如需同步远程, 须由人工执行
#     git push --force(见脚本末尾提示)。
#   * 所有提交的 hash 会改变(重写的必然结果), 本地未推送则无影响。
#   * 磁盘上的工作区文件不受影响(只重写 .git 历史对象)。
# =============================================================================
set -euo pipefail

# ---------- 0. 定位仓库根并自检 ----------
cd "$(cd "$(dirname "$0")/.." && pwd)"
REPO_ROOT="$(pwd)"
echo "[*] 仓库根: $REPO_ROOT"

# ---------- 1. 敏感路径清单 ---------------------------------------------------
# 目录(含其下全部历史文件)
SENSITIVE_DIRS=(
    "out"              # cookie 系列 / mitm 抓包流(含 14GB douyin_8080.flow) / cacheurls / secsdk / dl_batch 等
    "console/data"     # accounts.json(sessionid) / console.db / master.key / console.token
    "_work/snapshot"   # 客户端登录态目录(IndexedDB / Local Storage / Session Storage / TTNetCache)
    "_work/snap2"      # 磁盘缓存副本(历史 blob 含 msToken/a_bogus/uifid)
    "_work/snap3"      # 同上
    "_work/snap_im"    # 同上(含 Local Storage leveldb)
    "_work/im_js"      # 第三方 chunk, 历史 blob 内嵌完整 Cookie 头
    "_work/out"        # IndexedDB dump 文本
)
# 单文件(含硬编码凭据值的研究脚本 / 抓包数据)
SENSITIVE_FILES=(
    "_work/run_webmssdk.py"    # 内嵌 ttwid + 完整 Cookie 头
    "_work/run_webmssdk2.py"   # 同上
    "_work/call_vm2.py"
    "_work/call_vm.py"
    "_work/bdms_sign_test.py"        # 同上
    "_work/d2.txt"             # a_bogus / uifid 真实值
    "_work/endpoints.txt"      # uifid 真实值
    "_work/ttnet.txt"          # msToken 真实值
)

# ---------- 2. 前置检查 -------------------------------------------------------
# 2.1 工作区必须干净(并行改动须已提交)
if [ -n "$(git status --porcelain)" ]; then
    echo "[ABORT] 工作区不干净: 历史重写要求全部改动已提交。" >&2
    echo "        请先提交或暂存(git stash)后再执行本脚本。" >&2
    exit 1
fi
echo "[OK] 工作区干净"

# 2.2 stash 检查: stash 提交(含其 untracked 第三父)中若含敏感路径则必须先处理
if git rev-parse -q --verify refs/stash >/dev/null 2>&1; then
    stash_bad=0
    while read -r f; do
        for p in "${SENSITIVE_DIRS[@]}" "${SENSITIVE_FILES[@]}"; do
            if [ "$f" = "$p" ] || [ "${f#"$p"/}" != "$f" ]; then
                stash_bad=1
                echo "    stash 中含敏感路径: $f"
                break
            fi
        done
    done < <(git rev-list --objects refs/stash | cut -d' ' -f2-)
    if [ "$stash_bad" -eq 1 ]; then
        echo "[ABORT] refs/stash 中包含敏感文件, 历史重写无法可靠覆盖 stash 结构。" >&2
        echo "        处理方式: git stash list 查看后 git stash drop(旧 stash 为 p4-wip 存档," >&2
        echo "        内容已由磁盘文件保留), 或先 git stash pop 提交后重跑本脚本。" >&2
        exit 1
    fi
    echo "[WARN] 检测到 refs/stash(不含敏感路径): 将随历史一并重写, 建议 pop/drop 后再执行。"
fi

# 2.3 远程检查: 重写后需 force push, 本脚本绝不 push
if [ -n "$(git remote)" ]; then
    echo "[WARN] 检测到远程: $(git remote | tr '\n' ' ')"
    echo "       历史重写后远程仍是旧历史, 须人工执行: git push --force --all && git push --force --tags"
    echo "       本脚本不会执行任何 push 操作。"
else
    echo "[OK] 未配置远程(纯本地仓库), 无需 force push"
fi

# 2.4 记录重写前基线(提交数与 message 清单, 供重写后比对)
BASE_COUNT=$(git rev-list --count --all)
TMPDIR_P=$(mktemp -d)
trap 'rm -rf "$TMPDIR_P"' EXIT
git log --all --format='%s' | sort > "$TMPDIR_P/messages_before.txt"
echo "[OK] 重写前: 全部引用共 $BASE_COUNT 个提交"

# ---------- 3. 生成 --replace-text 规则(值只写入临时文件, 结束即删) ----------
# 从磁盘现存凭据文件(out/, 已被 .gitignore 忽略不会入库)提取真实值,
# 用于把《协议复刻最终交付.md》等保留文档历史内容中的内嵌凭据值替换为 <redacted>。
RULES="$TMPDIR_P/replace_rules.txt"
python - "$RULES" <<'PYEOF'
import json, os, re, sys

OUT_DIR = "out"
# 凭据字段名白名单(cookie 名 / query 参数名, 统一小写比较)。
# 注意: 不含 webid / 设备ID类低敏感字段 —— 它们是 protocol、console 代码里的默认参数,
# 替换会破坏代码; 其泄露风险(设备指纹关联)远低于登录态凭据。
KEYS = {
    "sessionid", "sessionid_ss", "sid_tt", "sid_guard", "uid_tt", "uid_tt_ss",
    "passport_csrf_token", "passport_auth_status", "ttwid", "odin_tt",
    "s_v_web_id", "uifid", "mstoken", "a_bogus", "x-bogus",
    "fpk1", "fpk2", "__ac_signature", "web_sign_token", "secure_session_id",
    "douyin.com_secure_session_id", "csrf_session_id", "passport_assist_user",
}
SOURCES_JSON = ["cookie_parsed.json", "cookie_parsed.raw.json", "cookie_parsed.v1.json",
                "cookie_parsed_v2.json", "session_final.json", "real_urls.json"]
SOURCES_TEXT = ["full_cookie_header.txt"]
CHARSET = re.compile(r'^[0-9A-Za-z%._+~/=|:,-]+$')   # cookie 值常见字符集
values = set()

def consider(key, val):
    val = str(val).strip().strip('"')
    k = str(key).strip().lower()
    if k in KEYS and len(val) >= 8 and CHARSET.match(val):
        values.add(val)

def walk(obj):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                consider(k, v)
            else:
                walk(v)
    elif isinstance(obj, list):
        for it in obj:
            walk(it)

for name in SOURCES_JSON:
    p = os.path.join(OUT_DIR, name)
    if not os.path.exists(p):
        continue
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            walk(json.load(f))
    except Exception as e:
        print(f"  [warn] 解析 {p} 失败: {e}", file=sys.stderr)

for name in SOURCES_TEXT:
    p = os.path.join(OUT_DIR, name)
    if not os.path.exists(p):
        continue
    with open(p, encoding="utf-8", errors="replace") as f:
        for line in f:
            for part in line.split(";"):
                part = part.strip()
                if "=" in part:
                    k, _, v = part.partition("=")
                    consider(k, v)

with open(sys.argv[1], "w", encoding="utf-8") as f:
    for v in sorted(values):
        f.write(f"literal:{v}==><redacted>\n")
    # 兜底正则: 捕获文档中以"字段=值"形态出现但来源文件已缺失的凭据(容忍空格对齐形态)
    f.write("regex:sessionid[\"'=: ]{1,3}[0-9a-fA-F]{32}==>sessionid=<redacted>\n")
    f.write("regex:passport_csrf_token[\"'=:]([0-9a-fA-F]{16,32})==>passport_csrf_token=<redacted>\n")
    f.write("regex:ttwid *= *([0-9A-Za-z%._+~-]{40,})==>ttwid=<redacted>\n")
    f.write("regex:msToken *= *([0-9A-Za-z_-]{100,})==>msToken=<redacted>\n")
    f.write("regex:a_bogus *= *([0-9A-Za-z+/_.-]{40,})==>a_bogus=<redacted>\n")
    f.write("regex:uifid *= *([0-9A-Za-z%.+-]{20,})==>uifid=<redacted>\n")
    f.write("regex:sid_guard *= *1[0-9]{9}(%7C|\\|)==>sid_guard=<redacted>\n")
print(f"[OK] 生成 {len(values)} 条 literal 替换规则 + 7 条兜底正则 -> {sys.argv[1]}")
PYEOF
if [ ! -s "$RULES" ]; then
    echo "[ABORT] 替换规则为空: 磁盘 out/ 下找不到凭据文件, 无法脱敏文档内嵌值。" >&2
    echo "        请确认 out/cookie_parsed.json 等磁盘文件存在后重跑。" >&2
    exit 1
fi

# ---------- 4. 执行历史重写 ---------------------------------------------------
FILTER_REPO_ARGS=(--force --invert-paths --replace-text "$RULES" --replace-refs delete-no-add)
for p in "${SENSITIVE_DIRS[@]}";  do FILTER_REPO_ARGS+=(--path "$p"); done
for p in "${SENSITIVE_FILES[@]}"; do FILTER_REPO_ARGS+=(--path "$p"); done

if git filter-repo --version >/dev/null 2>&1; then
    echo "[*] 使用 git filter-repo 重写历史..."
    git filter-repo "${FILTER_REPO_ARGS[@]}"
    MODE="filter-repo"
else
    # ---------- fallback: git filter-branch(只能移除路径, 无法替换文本) ----------
    echo "[WARN] 未安装 git-filter-repo, 回退到 git filter-branch (--index-filter)。"
    echo "       filter-branch 无法对保留文档中的内嵌凭据值做文本脱敏(--replace-text),"
    echo "       本脚本末尾的值扫描可能失败; 建议安装后重跑: pip install git-filter-repo"
    RM_ARGS=()
    for p in "${SENSITIVE_DIRS[@]}";  do RM_ARGS+=("$p"); done
    for p in "${SENSITIVE_FILES[@]}"; do RM_ARGS+=("$p"); done

    git filter-branch --index-filter \
        "git rm -r -q --cached --ignore-unmatch ${RM_ARGS[*]}" --prune-empty -- --all
    rm -rf .git/refs/original
    git reflog expire --expire=now --all
    git gc --prune=now
    MODE="filter-branch"
fi
echo "[OK] 历史重写完成 (方式: $MODE)"

# ---------- 5. 后置验证 -------------------------------------------------------
fail=0
# 5.1 每个敏感路径的历史必须为空
for p in "${SENSITIVE_DIRS[@]}" "${SENSITIVE_FILES[@]}"; do
    n=$(git log --all --oneline -- "$p" | wc -l)
    if [ "$n" -ne 0 ]; then
        echo "[FAIL] 路径 $p 在历史中仍有 $n 个提交引用"
        fail=1
    fi
done
[ "$fail" -eq 0 ] && echo "[OK] 全部敏感路径已从历史移除"

# 5.2 全部可达 blob 凭据值扫描(literal + 正则; 命中即失败, 输出不含值本身)
SCAN="$TMPDIR_P/scan_result.txt"
set +e
python - "$RULES" "$SCAN" <<'PYEOF'
import re, subprocess, sys

rules_path, out_path = sys.argv[1], sys.argv[2]
literals, regexes = [], []
with open(rules_path, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line or "==>" not in line:
            continue
        rule = line.split("==>", 1)[0]
        if rule.startswith("literal:"):
            literals.append(rule[8:].encode())
        elif rule.startswith("regex:"):
            regexes.append(re.compile(rule[6:].encode()))
SKIP_EXT = (".mp4", ".dll", ".node", ".pkl", ".pdb", ".iobj", ".npy", ".jpg", ".png",
            ".bin", ".dat", ".zip", ".exe", ".so", ".dylib", ".mp3", ".woff", ".woff2")
p = subprocess.run(["git", "rev-list", "--objects", "--all"], capture_output=True)
sha2paths = {}
for line in p.stdout.decode("utf-8", "replace").splitlines():
    parts = line.split(" ", 1)
    if len(parts) == 2:
        sha2paths.setdefault(parts[0], []).append(parts[1])
shas = [s for s, ps in sha2paths.items()
        if not any(x.lower().endswith(SKIP_EXT) for x in ps)]
bad = []
proc = subprocess.Popen(["git", "cat-file", "--batch", "--buffer"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE)
proc.stdin.write(("\n".join(shas) + "\n").encode())
proc.stdin.close()
for _ in shas:
    hdr = proc.stdout.readline().decode("utf-8", "replace").strip()
    if not hdr or " missing" in hdr:
        continue
    size = int(hdr.rsplit(" ", 1)[1])
    data = proc.stdout.read(size)
    proc.stdout.read(1)
    hits = [f"literal({len(lit)}B)" for lit in literals if lit in data]
    hits += [f"regex:{r.pattern[:40]}" for r in regexes if r.search(data)]
    if hits:
        bad.append((sha2paths[hdr.split()[0]], hits))
proc.wait()
with open(out_path, "w", encoding="utf-8") as f:
    for paths, hits in bad:
        for pth in paths:
            f.write(f"{pth} | {sorted(set(hits))}\n")
print(f"[{'FAIL' if bad else 'OK'}] 可达 blob 值扫描: {len(shas)} 个 blob, {len(bad)} 个命中")
sys.exit(1 if bad else 0)
PYEOF
PY_RC=$?
set -e
if [ "$PY_RC" -ne 0 ]; then
    echo "[FAIL] 历史中仍残留凭据值, 明细(不含值本身):"
    cat "$SCAN"
    echo "        请根据上述文件补充替换规则后重跑本脚本。" >&2
    fail=1
fi

# 5.3 提交完整性: message 清单应基本一致(允许因清空提交被剪枝而减少)
git log --all --format='%s' | sort > "$TMPDIR_P/messages_after.txt"
LOST=$(comm -23 "$TMPDIR_P/messages_before.txt" "$TMPDIR_P/messages_after.txt" | wc -l)
AFTER_COUNT=$(git rev-list --count --all)
echo "[INFO] 提交数: $BASE_COUNT -> $AFTER_COUNT (因清空被剪枝的 message: $LOST 条)"
if [ "$LOST" -gt 0 ]; then
    echo "       被剪枝的提交 message:"
    comm -23 "$TMPDIR_P/messages_before.txt" "$TMPDIR_P/messages_after.txt" | sed 's/^/         - /'
fi
if [ -f .git/filter-repo/commit-map ]; then
    echo "[INFO] 新旧提交 hash 映射: .git/filter-repo/commit-map"
fi

# ---------- 6. 收尾 ----------
rm -rf .git/refs/original 2>/dev/null || true
git reflog expire --expire=now --all
git gc --prune=now --quiet
echo "[OK] refs/original 清理、reflog 过期、对象回收完成"

if [ "$fail" -ne 0 ]; then
    echo "[ABORT] 后置验证未全部通过, 请处理上述 [FAIL] 项。" >&2
    exit 1
fi
echo "===================================================================="
echo " 历史清理完成: 敏感文件与内嵌凭据值已从全部提交中移除。"
echo " 后续必做:"
echo "   1. 轮换泄露的 cookie/会话(见 docs/SECURITY_ROTATION.md)"
echo "   2. 若配置了远程, 人工执行 force push 同步; 通知协作者重新 clone"
echo "===================================================================="