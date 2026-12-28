import { dict } from '../i18n'

export const IMAGE_TOOLKIT_DICT = dict(
  {
  'imageToolkit.title': '全局图片批处理工坊',
  'imageToolkit.subtitle': '本地 Pillow 批处理 · 调色 / 水印 / 目标体积压缩 · 统一素材库直连',
  'imageToolkit.help.main.title': '全局图片批处理工坊说明',
  'imageToolkit.help.main.body':
    '【功能】面向全平台统一素材库的本地图片批处理工具，支持调色、单点/平铺水印及目标体积压缩。\n' +
    '【用法】1) 勾选素材库图片；2) 调整调色、水印与压缩参数；3) 点击「预览并预估体积」确认效果；4) 点击「批量处理并入库」一键归档。\n' +
    '【前置条件】需先登录账号并在统一素材库中上传至少 1 张图片素材，后端需具备 Pillow 运行环境。\n' +
    '【注意事项】预览不会写入磁盘；入库时按租户严格隔离并执行 SHA-256 去重，不会覆盖原始素材。',

  'imageToolkit.picker.title': '1. 选择素材库图片',
  'imageToolkit.picker.help.title': '素材选择器使用说明',
  'imageToolkit.picker.help.body':
    '【功能】从当前登录租户的统一媒体素材库中筛选并勾选待处理图片。\n' +
    '【用法】点击图片卡片勾选/取消勾选；支持「全选本页」「清空选择」和关键词搜索；首张选中图将用于实时预览。\n' +
    '【前置条件】素材库中需存在 kind=image 的图片资产（来源涵盖手动上传、AI 生图与各平台图库）。\n' +
    '【注意事项】单次批量处理上限 50 张图片，非图片素材会自动过滤，跨租户资产严格不可见。',
  'imageToolkit.picker.searchPlaceholder': '按标题或标签筛选图片…',
  'imageToolkit.picker.refresh': '刷新素材',
  'imageToolkit.picker.selectAll': '全选',
  'imageToolkit.picker.clearSel': '清空',
  'imageToolkit.picker.selectedCount': '已选 {count} 张',
  'imageToolkit.picker.empty': '暂无可用图片素材，请先在统一素材库上传图片。',

  'imageToolkit.grade.title': '2. 色彩微调（Color Grade）',
  'imageToolkit.grade.help.title': '色彩微调说明',
  'imageToolkit.grade.help.body':
    '【功能】通过亮度、对比度、饱和度、锐度与冷暖色温滑块统一多图视觉风格。\n' +
    '【用法】可直接点选商业预设（暖调人像 / 冷调科技 / 电商鲜艳 / 胶片哑光），再微调各项滑块；点「重置」恢复默认。\n' +
    '【前置条件】任意图片素材均支持；含透明通道的 PNG 调色时会自动保留 Alpha 透明度。\n' +
    '【注意事项】色温正值偏暖（增强红通道）、负值偏冷（增强蓝通道）；建议在 0.8~1.3 区间微调避免过曝。',
  'imageToolkit.grade.preset': '快速预设',
  'imageToolkit.grade.preset.none': '原图默认',
  'imageToolkit.grade.preset.warm_portrait': '暖调人像',
  'imageToolkit.grade.preset.cool_tech': '冷调科技',
  'imageToolkit.grade.preset.vivid_commerce': '电商鲜艳',
  'imageToolkit.grade.preset.film_matte': '胶片哑光',
  'imageToolkit.grade.brightness': '亮度',
  'imageToolkit.grade.contrast': '对比度',
  'imageToolkit.grade.saturation': '饱和度',
  'imageToolkit.grade.sharpness': '锐度',
  'imageToolkit.grade.warmth': '色温（冷/暖）',
  'imageToolkit.grade.reset': '重置调色',

  'imageToolkit.watermark.title': '3. 水印设置（单点 / 平铺）',
  'imageToolkit.watermark.help.title': '水印功能说明',
  'imageToolkit.watermark.help.body':
    '【功能】在图片上叠加自定义文字水印，支持角落单点定位或全图斜向错位平铺防盗。\n' +
    '【用法】输入水印文字即自动生效；留空则跳过水印步骤。可切换「单点定位」与「满屏平铺」，并调节透明度、角度、字号与颜色。\n' +
    '【前置条件】后端自动调用系统自带中文字体（微软雅黑/黑体/NotoSansCJK）以防中文乱码。\n' +
    '【注意事项】平铺模式下「平铺间距」越小水印越密集；建议透明度设置在 0.2~0.45 兼顾防盗与观感。',
  'imageToolkit.watermark.text': '水印文字（留空则不加水印）',
  'imageToolkit.watermark.textPlaceholder': '例如：@我的品牌 · 禁止搬运',
  'imageToolkit.watermark.mode': '水印模式',
  'imageToolkit.watermark.mode.single': '单点定位',
  'imageToolkit.watermark.mode.tile': '满屏平铺',
  'imageToolkit.watermark.position': '单点位置',
  'imageToolkit.watermark.pos.top_left': '左上角',
  'imageToolkit.watermark.pos.top_right': '右上角',
  'imageToolkit.watermark.pos.bottom_left': '左下角',
  'imageToolkit.watermark.pos.bottom_right': '右下角',
  'imageToolkit.watermark.pos.center': '居中',
  'imageToolkit.watermark.opacity': '透明度',
  'imageToolkit.watermark.fontSize': '字号 (px)',
  'imageToolkit.watermark.angle': '旋转角度 (°)',
  'imageToolkit.watermark.color': '文字颜色',
  'imageToolkit.watermark.tileGap': '平铺间距 (px)',
  'imageToolkit.watermark.margin': '边距 (px)',

  'imageToolkit.compress.title': '4. 压缩与体积预估',
  'imageToolkit.compress.help.title': '压缩与目标 KB 说明',
  'imageToolkit.compress.help.body':
    '【功能】转换图片格式（JPEG/PNG/WEBP）、限制最大宽度并压缩文件体积，适配各平台上传大小限制。\n' +
    '【用法】常规压缩直接调「画质」滑块；若平台限制单图不超过固定大小，可填写「目标 KB」（>0 时自动在 30..95 画质间二分搜索最优值）。\n' +
    '【前置条件】目标 KB 二分搜索适用于 JPEG 与 WEBP 有损格式；PNG 为无损优化编码。\n' +
    '【注意事项】PNG 含透明底转 JPEG 时会自动填充白色背景；最大宽度填 0 表示保持原分辨率不缩放。',
  'imageToolkit.compress.format': '输出格式',
  'imageToolkit.compress.quality': '画质 (1-100)',
  'imageToolkit.compress.targetKb': '目标体积 KB（0=不限）',
  'imageToolkit.compress.maxWidth': '最大宽度 px（0=原尺寸）',
  'imageToolkit.compress.saveToLibrary': '处理后自动保存至统一素材库（SHA-256 去重）',
  'imageToolkit.compress.titleSuffix': '入库标题后缀',

  'imageToolkit.preview.title': '5. 实时预览与体积预估',
  'imageToolkit.preview.help.title': '实时预览说明',
  'imageToolkit.preview.help.body':
    '【功能】对当前选中的首张图片执行完整流水线（调色→水印→压缩），展示成图预览与压缩前后体积对比。\n' +
    '【用法】调整左侧参数后点击「预览并预估体积」，核对清晰度、水印位置与输出 KB 后再批量执行。\n' +
    '【前置条件】至少勾选 1 张素材库图片。\n' +
    '【注意事项】预览仅在内存中计算，不会产生任何素材库记录或磁盘文件。',
  'imageToolkit.preview.btn': '预览并预估体积',
  'imageToolkit.preview.batchBtn': '批量处理并入库 ({count})',
  'imageToolkit.preview.batchOnlyBtn': '批量处理（仅输出预览）({count})',
  'imageToolkit.preview.origSize': '原始体积',
  'imageToolkit.preview.outSize': '预估输出',
  'imageToolkit.preview.savings': '体积变化',
  'imageToolkit.preview.dimensions': '输出分辨率',
  'imageToolkit.preview.qualityUsed': '实际画质',
  'imageToolkit.preview.empty': '勾选图片后点击「预览并预估体积」查看实时处理效果。',

  'imageToolkit.results.title': '6. 批量处理结果',
  'imageToolkit.results.help.title': '批处理结果说明',
  'imageToolkit.results.help.body':
    '【功能】展示本次批量处理每张图片的执行状态、压缩前后体积、输出尺寸与入库去重结果。\n' +
    '【用法】已入库的图片可直接前往统一素材库或各平台发布器引用；命中「SHA-256 秒传去重」表示相同内容已存在，零冗余复用。\n' +
    '【前置条件】点击「批量处理」并等待服务端完成逐张处理。\n' +
    '【注意事项】若单张图片损坏或失败，不会阻断其余图片的正常处理与入库。',
  'imageToolkit.results.summary': '总计 {total} 张 · 成功 {succeeded} · 失败 {failed}',
  'imageToolkit.results.saved': '已入库',
  'imageToolkit.results.dedup': 'SHA-256 去重复用',
  'imageToolkit.results.failed': '失败',
  'imageToolkit.results.colAsset': '源素材',
  'imageToolkit.results.colSize': '体积对比',
  'imageToolkit.results.colDim': '尺寸 / 格式',
  'imageToolkit.results.colStatus': '状态',
  },
  {
  'imageToolkit.title': 'Global Image Toolkit',
  'imageToolkit.subtitle': 'Local Pillow Batch Engine · Color Grade / Watermark / Target-KB Compression · Unified Media Library',
  'imageToolkit.help.main.title': 'About Global Image Toolkit',
  'imageToolkit.help.main.body':
    '[What] Local batch image processor tightly integrated with the unified tenant media library, supporting color grading, single/tiled watermarks, and target-KB compression.\n' +
    '[How] 1) Select library images; 2) Tune color grade, watermark, and compression parameters; 3) Click "Preview & Estimate" to inspect quality and size; 4) Click "Batch Process & Save" to archive.\n' +
    '[Prerequisites] Sign in and upload at least one image asset to the media library; backend requires Pillow.\n' +
    '[Caveats] Preview never writes to disk. Saving back to the library enforces tenant isolation and SHA-256 deduplication without overwriting originals.',

  'imageToolkit.picker.title': '1. Select Media Library Images',
  'imageToolkit.picker.help.title': 'Media Picker Guide',
  'imageToolkit.picker.help.body':
    '[What] Browse and multi-select image assets belonging to the current tenant from the unified media library.\n' +
    '[How] Click image cards to toggle selection, use Search, Select All, or Clear; the first selected image is used for live preview.\n' +
    '[Prerequisites] At least one kind=image asset exists in your media library (manual upload, AI generation, or platform studio).\n' +
    '[Caveats] Up to 50 images per batch. Non-image assets are excluded and other tenants\' assets are strictly isolated.',
  'imageToolkit.picker.searchPlaceholder': 'Filter images by title or tag…',
  'imageToolkit.picker.refresh': 'Refresh',
  'imageToolkit.picker.selectAll': 'Select All',
  'imageToolkit.picker.clearSel': 'Clear',
  'imageToolkit.picker.selectedCount': '{count} selected',
  'imageToolkit.picker.empty': 'No image assets found. Upload images in the Media Library first.',

  'imageToolkit.grade.title': '2. Color Grading',
  'imageToolkit.grade.help.title': 'Color Grading Guide',
  'imageToolkit.grade.help.body':
    '[What] Unify visual tone across batches with brightness, contrast, saturation, sharpness, and warmth sliders.\n' +
    '[How] Pick a commercial preset (Warm Portrait / Cool Tech / Vivid Commerce / Film Matte) or fine-tune sliders; click Reset to restore defaults.\n' +
    '[Prerequisites] Works on all image formats; transparent PNGs preserve their alpha channel.\n' +
    '[Caveats] Positive warmth boosts red (warmer) and negative boosts blue (cooler). Stay within 0.8–1.3 to avoid clipping.',
  'imageToolkit.grade.preset': 'Quick Preset',
  'imageToolkit.grade.preset.none': 'Default (Original)',
  'imageToolkit.grade.preset.warm_portrait': 'Warm Portrait',
  'imageToolkit.grade.preset.cool_tech': 'Cool Tech',
  'imageToolkit.grade.preset.vivid_commerce': 'Vivid Commerce',
  'imageToolkit.grade.preset.film_matte': 'Film Matte',
  'imageToolkit.grade.brightness': 'Brightness',
  'imageToolkit.grade.contrast': 'Contrast',
  'imageToolkit.grade.saturation': 'Saturation',
  'imageToolkit.grade.sharpness': 'Sharpness',
  'imageToolkit.grade.warmth': 'Warmth (Cool / Warm)',
  'imageToolkit.grade.reset': 'Reset Grade',

  'imageToolkit.watermark.title': '3. Watermark (Single / Tiled)',
  'imageToolkit.watermark.help.title': 'Watermark Guide',
  'imageToolkit.watermark.help.body':
    '[What] Overlay custom text watermarks in either a single corner/center position or staggered full-frame diagonal tiles.\n' +
    '[How] Enter watermark text to enable (leave blank to skip). Switch between Single and Tiled modes and adjust opacity, angle, font size, and color.\n' +
    '[Prerequisites] Backend automatically resolves CJK-capable system fonts to prevent missing glyph boxes.\n' +
    '[Caveats] Smaller tile gap produces denser coverage. Opacity 0.20–0.45 balances anti-theft protection with readability.',
  'imageToolkit.watermark.text': 'Watermark Text (blank = disabled)',
  'imageToolkit.watermark.textPlaceholder': 'e.g. @MyBrand · Do Not Repost',
  'imageToolkit.watermark.mode': 'Mode',
  'imageToolkit.watermark.mode.single': 'Single Position',
  'imageToolkit.watermark.mode.tile': 'Full-Frame Tile',
  'imageToolkit.watermark.position': 'Position',
  'imageToolkit.watermark.pos.top_left': 'Top Left',
  'imageToolkit.watermark.pos.top_right': 'Top Right',
  'imageToolkit.watermark.pos.bottom_left': 'Bottom Left',
  'imageToolkit.watermark.pos.bottom_right': 'Bottom Right',
  'imageToolkit.watermark.pos.center': 'Center',
  'imageToolkit.watermark.opacity': 'Opacity',
  'imageToolkit.watermark.fontSize': 'Font Size (px)',
  'imageToolkit.watermark.angle': 'Rotation (°)',
  'imageToolkit.watermark.color': 'Text Color',
  'imageToolkit.watermark.tileGap': 'Tile Gap (px)',
  'imageToolkit.watermark.margin': 'Margin (px)',

  'imageToolkit.compress.title': '4. Compression & Size Estimation',
  'imageToolkit.compress.help.title': 'Compression & Target-KB Guide',
  'imageToolkit.compress.help.body':
    '[What] Convert image format (JPEG/PNG/WEBP), cap maximum width proportionally, and shrink file size to fit platform upload limits.\n' +
    '[How] Drag the Quality slider for manual control, or set Target KB (> 0) to binary-search the optimal quality between 30 and 95 automatically.\n' +
    '[Prerequisites] Target-KB binary search applies to lossy formats (JPEG/WEBP); PNG uses lossless optimization.\n' +
    '[Caveats] Transparent PNGs converted to JPEG are composited onto a white background. Max width 0 keeps the original resolution.',
  'imageToolkit.compress.format': 'Output Format',
  'imageToolkit.compress.quality': 'Quality (1-100)',
  'imageToolkit.compress.targetKb': 'Target Size KB (0 = off)',
  'imageToolkit.compress.maxWidth': 'Max Width px (0 = original)',
  'imageToolkit.compress.saveToLibrary': 'Save processed images to Media Library (SHA-256 dedup)',
  'imageToolkit.compress.titleSuffix': 'Saved Title Suffix',

  'imageToolkit.preview.title': '5. Live Preview & Size Estimate',
  'imageToolkit.preview.help.title': 'Live Preview Guide',
  'imageToolkit.preview.help.body':
    '[What] Runs the full pipeline (color grade → watermark → compression) on the first selected image and shows before/after byte size and compression ratio.\n' +
    '[How] Adjust parameters and click "Preview & Estimate" to inspect visual quality and final KB before running a batch.\n' +
    '[Prerequisites] Select at least one image from the media library.\n' +
    '[Caveats] Preview executes purely in memory and writes nothing to disk or the media library.',
  'imageToolkit.preview.btn': 'Preview & Estimate',
  'imageToolkit.preview.batchBtn': 'Batch Process & Save ({count})',
  'imageToolkit.preview.batchOnlyBtn': 'Batch Process (Preview Only) ({count})',
  'imageToolkit.preview.origSize': 'Original Size',
  'imageToolkit.preview.outSize': 'Estimated Output',
  'imageToolkit.preview.savings': 'Size Delta',
  'imageToolkit.preview.dimensions': 'Output Resolution',
  'imageToolkit.preview.qualityUsed': 'Quality Used',
  'imageToolkit.preview.empty': 'Select an image and click "Preview & Estimate" to inspect the processed result.',

  'imageToolkit.results.title': '6. Batch Process Results',
  'imageToolkit.results.help.title': 'Batch Results Guide',
  'imageToolkit.results.help.body':
    '[What] Displays per-image processing status, before/after file sizes, output dimensions, and library archive / deduplication status.\n' +
    '[How] Saved assets are immediately available in the Media Library and all platform publishers; "SHA-256 Dedup" means identical bytes already existed and were reused.\n' +
    '[Prerequisites] Run "Batch Process" and wait for completion.\n' +
    '[Caveats] A single corrupted image fails independently without aborting the rest of the batch.',
  'imageToolkit.results.summary': 'Total {total} · Succeeded {succeeded} · Failed {failed}',
  'imageToolkit.results.saved': 'Saved',
  'imageToolkit.results.dedup': 'SHA-256 Dedup',
  'imageToolkit.results.failed': 'Failed',
  'imageToolkit.results.colAsset': 'Source Asset',
  'imageToolkit.results.colSize': 'Size Compare',
  'imageToolkit.results.colDim': 'Dimensions / Format',
  'imageToolkit.results.colStatus': 'Status',
  },
)

export const IMAGE_TOOLKIT_ZH: Record<string, string> = IMAGE_TOOLKIT_DICT.zh
export const IMAGE_TOOLKIT_EN: Record<string, string> = IMAGE_TOOLKIT_DICT.en
