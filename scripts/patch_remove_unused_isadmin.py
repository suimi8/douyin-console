# -*- coding: utf-8 -*-
"""从 PersonalCenter.tsx 移除未使用的 ``_isAdmin`` 声明。

⚠ **重命名说明**: 本脚本原先叫 ``remove_unused_admin.py`` —— 那名字
读起来像"删除管理员账号", 极易被误当成生产数据清理脚本而执行。
实际它只删前端一行 TypeScript 文本, 与任何用户数据无关。
现更名为 ``patch_remove_unused_isadmin.py``。

它是一次性的代码修补脚本, 不是可重复运行的工具 —— 重命名后仍保留,
仅作历史留档与必要时手动重放。
"""
path = "web/src/pages/PersonalCenter.tsx"
with open(path, "r", encoding="utf-8") as f:
    text = f.read()

text = text.replace("const _isAdmin = user?.role === 'admin'\n", "")
text = text.replace("const _isAdmin = user?.role === 'admin'", "")

with open(path, "w", encoding="utf-8") as f:
    f.write(text)

print("Removed _isAdmin from PersonalCenter.tsx")
