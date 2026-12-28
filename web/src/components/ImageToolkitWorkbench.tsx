import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { t, useLang } from '../i18n'
import { HelpTipPopover } from './HelpTip'
import { Badge, Button, Card, Empty, ErrorBox, Row, Stack, StatRow, StatTile, Toggle } from './ui'

interface MediaAssetItem {
  id: string
  title?: string
  kind?: string
  width?: number
  height?: number
  size_bytes?: number
  signed_url?: string
  tags?: string[]
}

interface GradeState {
  brightness: number
  contrast: number
  saturation: number
  sharpness: number
  warmth: number
}

interface WatermarkState {
  text: string
  mode: 'single' | 'tile'
  position: 'top_left' | 'top_right' | 'bottom_left' | 'bottom_right' | 'center'
  opacity: number
  font_size: number
  angle: number
  color: string
  margin: number
  tile_gap: number
}

interface CompressState {
  format: 'JPEG' | 'PNG' | 'WEBP'
  quality: number
  max_width: number
  target_kb: number
}

interface PreviewResp {
  ok: boolean
  preview_b64: string
  format: string
  mime: string
  width: number
  height: number
  orig_bytes: number
  out_bytes: number
  ratio: number
  quality_used: number
}

interface BatchItemResult {
  ok: boolean
  source_asset_id: string
  format?: string
  width?: number
  height?: number
  orig_bytes?: number
  out_bytes?: number
  ratio?: number
  quality_used?: number
  deduplicated?: boolean
  saved_asset?: MediaAssetItem
  error?: string
}

interface BatchResp {
  ok: boolean
  total: number
  succeeded: number
  failed: number
  results: BatchItemResult[]
}

const DEFAULT_GRADE: GradeState = {
  brightness: 1.0,
  contrast: 1.0,
  saturation: 1.0,
  sharpness: 1.0,
  warmth: 0.0,
}

const PRESETS: Record<string, GradeState> = {
  none: DEFAULT_GRADE,
  warm_portrait: { brightness: 1.04, contrast: 1.06, saturation: 1.08, sharpness: 1.08, warmth: 0.22 },
  cool_tech: { brightness: 1.0, contrast: 1.12, saturation: 0.94, sharpness: 1.15, warmth: -0.25 },
  vivid_commerce: { brightness: 1.05, contrast: 1.14, saturation: 1.24, sharpness: 1.18, warmth: 0.08 },
  film_matte: { brightness: 0.98, contrast: 0.9, saturation: 0.86, sharpness: 0.96, warmth: 0.14 },
}

const DEFAULT_WM: WatermarkState = {
  text: '',
  mode: 'single',
  position: 'bottom_right',
  opacity: 0.35,
  font_size: 28,
  angle: -25,
  color: '#FFFFFF',
  margin: 24,
  tile_gap: 180,
}

const DEFAULT_COMPRESS: CompressState = {
  format: 'JPEG',
  quality: 82,
  max_width: 0,
  target_kb: 0,
}

function fmtBytes(n?: number): string {
  const v = Number(n || 0)
  if (v < 1024) return `${v} B`
  if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`
  return `${(v / (1024 * 1024)).toFixed(2)} MB`
}

export const ImageToolkitWorkbench: React.FC = () => {
  useLang()
  const [assets, setAssets] = useState<MediaAssetItem[]>([])
  const [searchQ, setSearchQ] = useState('')
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [loadingAssets, setLoadingAssets] = useState(false)

  const [presetKey, setPresetKey] = useState<string>('none')
  const [grade, setGrade] = useState<GradeState>(DEFAULT_GRADE)
  const [wm, setWm] = useState<WatermarkState>(DEFAULT_WM)
  const [compress, setCompress] = useState<CompressState>(DEFAULT_COMPRESS)
  const [saveToLibrary, setSaveToLibrary] = useState(true)
  const [titleSuffix, setTitleSuffix] = useState('_processed')

  const [previewBusy, setPreviewBusy] = useState(false)
  const [batchBusy, setBatchBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [preview, setPreview] = useState<PreviewResp | null>(null)
  const [batchRes, setBatchRes] = useState<BatchResp | null>(null)

  const loadAssets = useCallback(async () => {
    setLoadingAssets(true)
    setError(null)
    try {
      const res = await api.get<{ ok: boolean; items: MediaAssetItem[] }>('/api/media_assets', {
        kind: 'image',
        limit: 80,
      })
      setAssets(Array.isArray(res?.items) ? res.items : [])
    } catch (e) {
      setError(e)
    } finally {
      setLoadingAssets(false)
    }
  }, [])

  useEffect(() => {
    void loadAssets()
  }, [loadAssets])

  const filteredAssets = useMemo(() => {
    const q = searchQ.trim().toLowerCase()
    if (!q) return assets
    return assets.filter((it) => {
      const title = String(it.title || it.id).toLowerCase()
      const tags = (it.tags || []).join(' ').toLowerCase()
      return title.includes(q) || tags.includes(q)
    })
  }, [assets, searchQ])

  const toggleSelect = (id: string) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  const applyPreset = (key: string) => {
    setPresetKey(key)
    const p = PRESETS[key] || DEFAULT_GRADE
    setGrade({ ...p })
  }

  const runPreview = async () => {
    if (selectedIds.length === 0) return
    setPreviewBusy(true)
    setError(null)
    try {
      const res = await api.post<PreviewResp>('/api/image_toolkit/preview', {
        asset_id: selectedIds[0],
        grade,
        watermark: wm,
        compress,
      })
      setPreview(res)
    } catch (e) {
      setError(e)
    } finally {
      setPreviewBusy(false)
    }
  }

  const runBatch = async () => {
    if (selectedIds.length === 0) return
    setBatchBusy(true)
    setError(null)
    try {
      const res = await api.post<BatchResp>('/api/image_toolkit/batch_process', {
        asset_ids: selectedIds,
        grade,
        watermark: wm,
        compress,
        save_to_library: saveToLibrary,
        title_suffix: titleSuffix,
      })
      setBatchRes(res)
      if (saveToLibrary) {
        void loadAssets()
      }
    } catch (e) {
      setError(e)
    } finally {
      setBatchBusy(false)
    }
  }

  const deltaPct = preview
    ? Math.round(((preview.out_bytes - preview.orig_bytes) / Math.max(1, preview.orig_bytes)) * 100)
    : 0

  return (
    <Stack gap={16}>
      <div className="page-hd" style={{ marginBottom: 0 }}>
        <div className="page-hd-title-row">
          <h2 style={{ margin: 0 }}>{t('imageToolkit.title')}</h2>
          <HelpTipPopover
            size="md"
            title={t('imageToolkit.help.main.title')}
            content={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.help.main.body')}</div>}
          />
        </div>
        <p className="muted" style={{ margin: '4px 0 0' }}>{t('imageToolkit.subtitle')}</p>
      </div>

      <ErrorBox error={error} onClose={() => setError(null)} />

      <Card
        title={t('imageToolkit.picker.title')}
        helpTitle={t('imageToolkit.picker.help.title')}
        help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.picker.help.body')}</div>}
        actions={
          <Row gap={8}>
            <Badge tone="info">{t('imageToolkit.picker.selectedCount', { count: selectedIds.length })}</Badge>
            <Button size="sm" onClick={() => setSelectedIds(filteredAssets.slice(0, 50).map((x) => x.id))}>
              {t('imageToolkit.picker.selectAll')}
            </Button>
            <Button size="sm" kind="ghost" onClick={() => setSelectedIds([])}>
              {t('imageToolkit.picker.clearSel')}
            </Button>
            <Button size="sm" busy={loadingAssets} onClick={() => void loadAssets()}>
              {t('imageToolkit.picker.refresh')}
            </Button>
          </Row>
        }
      >
        <Stack gap={10}>
          <input
            type="text"
            className="input"
            value={searchQ}
            onChange={(e) => setSearchQ(e.target.value)}
            placeholder={t('imageToolkit.picker.searchPlaceholder')}
          />
          {filteredAssets.length === 0 ? (
            <Empty label={t('imageToolkit.picker.empty')} />
          ) : (
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(120px, 1fr))', gap: 10, maxHeight: 240, overflowY: 'auto' }}>
              {filteredAssets.map((it) => {
                const active = selectedIds.includes(it.id)
                return (
                  <button
                    key={it.id}
                    type="button"
                    onClick={() => toggleSelect(it.id)}
                    style={{
                      textAlign: 'left',
                      padding: 6,
                      borderRadius: 8,
                      border: active ? '2px solid var(--accent, #2563eb)' : '1px solid var(--line, #e5e7eb)',
                      background: active ? 'rgba(37, 99, 235, 0.08)' : 'transparent',
                      cursor: 'pointer',
                    }}
                  >
                    {it.signed_url && (
                      <img
                        src={it.signed_url}
                        alt={it.title || it.id}
                        style={{ width: '100%', height: 72, objectFit: 'cover', borderRadius: 4, display: 'block' }}
                      />
                    )}
                    <div style={{ fontSize: 12, marginTop: 4, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                      {it.title || it.id}
                    </div>
                    <div className="muted" style={{ fontSize: 11 }}>
                      {it.width || 0}×{it.height || 0} · {fmtBytes(it.size_bytes)}
                    </div>
                  </button>
                )
              })}
            </div>
          )}
        </Stack>
      </Card>

      <div className="grid equal-2 dense" style={{ gap: 16 }}>
        <Card
          title={t('imageToolkit.grade.title')}
          helpTitle={t('imageToolkit.grade.help.title')}
          help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.grade.help.body')}</div>}
          actions={
            <Button size="sm" kind="ghost" onClick={() => applyPreset('none')}>
              {t('imageToolkit.grade.reset')}
            </Button>
          }
        >
          <Stack gap={10}>
            <label className="field">
              <span>{t('imageToolkit.grade.preset')}</span>
              <select className="input" value={presetKey} onChange={(e) => applyPreset(e.target.value)}>
                {Object.keys(PRESETS).map((k) => (
                  <option key={k} value={k}>{t(`imageToolkit.grade.preset.${k}`)}</option>
                ))}
              </select>
            </label>
            {([
              ['brightness', 0.4, 1.8, 0.02],
              ['contrast', 0.4, 1.8, 0.02],
              ['saturation', 0.0, 2.0, 0.02],
              ['sharpness', 0.0, 2.5, 0.05],
              ['warmth', -1.0, 1.0, 0.05],
            ] as const).map(([field, min, max, step]) => (
              <label key={field} style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                  <span>{t(`imageToolkit.grade.${field}`)}</span>
                  <span className="mono">{grade[field].toFixed(2)}</span>
                </div>
                <input
                  type="range"
                  min={min}
                  max={max}
                  step={step}
                  value={grade[field]}
                  onChange={(e) => setGrade((g) => ({ ...g, [field]: Number(e.target.value) }))}
                />
              </label>
            ))}
          </Stack>
        </Card>

        <Card
          title={t('imageToolkit.watermark.title')}
          helpTitle={t('imageToolkit.watermark.help.title')}
          help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.watermark.help.body')}</div>}
        >
          <Stack gap={10}>
            <label className="field">
              <span>{t('imageToolkit.watermark.text')}</span>
              <input
                type="text"
                className="input"
                value={wm.text}
                onChange={(e) => setWm((w) => ({ ...w, text: e.target.value }))}
                placeholder={t('imageToolkit.watermark.textPlaceholder')}
              />
            </label>
            <div className="grid equal-2 dense" style={{ gap: 8 }}>
              <label className="field">
                <span>{t('imageToolkit.watermark.mode')}</span>
                <select
                  className="input"
                  value={wm.mode}
                  onChange={(e) => setWm((w) => ({ ...w, mode: e.target.value as 'single' | 'tile' }))}
                >
                  <option value="single">{t('imageToolkit.watermark.mode.single')}</option>
                  <option value="tile">{t('imageToolkit.watermark.mode.tile')}</option>
                </select>
              </label>
              <label className="field">
                <span>{t('imageToolkit.watermark.position')}</span>
                <select
                  className="input"
                  disabled={wm.mode === 'tile'}
                  value={wm.position}
                  onChange={(e) => setWm((w) => ({ ...w, position: e.target.value as WatermarkState['position'] }))}
                >
                  {(['top_left', 'top_right', 'bottom_left', 'bottom_right', 'center'] as const).map((p) => (
                    <option key={p} value={p}>{t(`imageToolkit.watermark.pos.${p}`)}</option>
                  ))}
                </select>
              </label>
            </div>

            <div className="grid equal-2 dense" style={{ gap: 8 }}>
              <label className="field">
                <span>{t('imageToolkit.watermark.opacity')} ({wm.opacity.toFixed(2)})</span>
                <input
                  type="range"
                  min={0.05}
                  max={1.0}
                  step={0.05}
                  value={wm.opacity}
                  onChange={(e) => setWm((w) => ({ ...w, opacity: Number(e.target.value) }))}
                />
              </label>
              <label className="field">
                <span>{t('imageToolkit.watermark.angle')} ({wm.angle}°)</span>
                <input
                  type="range"
                  min={-90}
                  max={90}
                  step={5}
                  value={wm.angle}
                  onChange={(e) => setWm((w) => ({ ...w, angle: Number(e.target.value) }))}
                />
              </label>
              <label className="field">
                <span>{t('imageToolkit.watermark.fontSize')}</span>
                <input
                  type="number"
                  className="input"
                  min={10}
                  max={200}
                  value={wm.font_size}
                  onChange={(e) => setWm((w) => ({ ...w, font_size: Number(e.target.value) || 28 }))}
                />
              </label>
              <label className="field">
                <span>{t('imageToolkit.watermark.color')}</span>
                <input
                  type="color"
                  className="input"
                  style={{ height: 34, padding: 2 }}
                  value={wm.color}
                  onChange={(e) => setWm((w) => ({ ...w, color: e.target.value }))}
                />
              </label>
              {wm.mode === 'tile' ? (
                <label className="field">
                  <span>{t('imageToolkit.watermark.tileGap')}</span>
                  <input
                    type="number"
                    className="input"
                    min={24}
                    max={1000}
                    value={wm.tile_gap}
                    onChange={(e) => setWm((w) => ({ ...w, tile_gap: Number(e.target.value) || 180 }))}
                  />
                </label>
              ) : (
                <label className="field">
                  <span>{t('imageToolkit.watermark.margin')}</span>
                  <input
                    type="number"
                    className="input"
                    min={0}
                    max={400}
                    value={wm.margin}
                    onChange={(e) => setWm((w) => ({ ...w, margin: Number(e.target.value) || 24 }))}
                  />
                </label>
              )}
            </div>
          </Stack>
        </Card>
      </div>

      <Card
        title={t('imageToolkit.compress.title')}
        helpTitle={t('imageToolkit.compress.help.title')}
        help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.compress.help.body')}</div>}
      >
        <Stack gap={12}>
          <div className="grid equal-4 dense" style={{ gap: 10 }}>
            <label className="field">
              <span>{t('imageToolkit.compress.format')}</span>
              <select
                className="input"
                value={compress.format}
                onChange={(e) => setCompress((c) => ({ ...c, format: e.target.value as CompressState['format'] }))}
              >
                <option value="JPEG">JPEG</option>
                <option value="WEBP">WEBP</option>
                <option value="PNG">PNG</option>
              </select>
            </label>
            <label className="field">
              <span>{t('imageToolkit.compress.quality')} ({compress.quality})</span>
              <input
                type="range"
                min={10}
                max={100}
                step={1}
                disabled={compress.format === 'PNG' || compress.target_kb > 0}
                value={compress.quality}
                onChange={(e) => setCompress((c) => ({ ...c, quality: Number(e.target.value) }))}
              />
            </label>
            <label className="field">
              <span>{t('imageToolkit.compress.targetKb')}</span>
              <input
                type="number"
                className="input"
                min={0}
                max={50000}
                value={compress.target_kb}
                onChange={(e) => setCompress((c) => ({ ...c, target_kb: Math.max(0, Number(e.target.value) || 0) }))}
              />
            </label>
            <label className="field">
              <span>{t('imageToolkit.compress.maxWidth')}</span>
              <input
                type="number"
                className="input"
                min={0}
                max={12000}
                value={compress.max_width}
                onChange={(e) => setCompress((c) => ({ ...c, max_width: Math.max(0, Number(e.target.value) || 0) }))}
              />
            </label>
          </div>
          <Row gap={16}>
            <Toggle
              checked={saveToLibrary}
              onChange={setSaveToLibrary}
              label={t('imageToolkit.compress.saveToLibrary')}
            />
            {saveToLibrary && (
              <label className="row" style={{ gap: 6, fontSize: 12 }}>
                <span>{t('imageToolkit.compress.titleSuffix')}</span>
                <input
                  type="text"
                  className="input"
                  style={{ width: 150 }}
                  value={titleSuffix}
                  onChange={(e) => setTitleSuffix(e.target.value)}
                />
              </label>
            )}
          </Row>
        </Stack>
      </Card>

      <Card
        title={t('imageToolkit.preview.title')}
        helpTitle={t('imageToolkit.preview.help.title')}
        help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.preview.help.body')}</div>}
        actions={
          <Row gap={8}>
            <Button
              kind="default"
              busy={previewBusy}
              disabled={selectedIds.length === 0}
              onClick={() => void runPreview()}
            >
              {t('imageToolkit.preview.btn')}
            </Button>
            <Button
              kind="primary"
              busy={batchBusy}
              disabled={selectedIds.length === 0}
              onClick={() => void runBatch()}
            >
              {saveToLibrary
                ? t('imageToolkit.preview.batchBtn', { count: selectedIds.length })
                : t('imageToolkit.preview.batchOnlyBtn', { count: selectedIds.length })}
            </Button>
          </Row>
        }
      >
        {!preview ? (
          <Empty label={t('imageToolkit.preview.empty')} />
        ) : (
          <Stack gap={12}>
            <StatRow min={130}>
              <StatTile label={t('imageToolkit.preview.origSize')} value={fmtBytes(preview.orig_bytes)} />
              <StatTile label={t('imageToolkit.preview.outSize')} value={fmtBytes(preview.out_bytes)} />
              <StatTile
                label={t('imageToolkit.preview.savings')}
                value={`${deltaPct > 0 ? '+' : ''}${deltaPct}%`}
                hint={`ratio ${preview.ratio}`}
              />
              <StatTile label={t('imageToolkit.preview.dimensions')} value={`${preview.width}×${preview.height}`} hint={preview.format} />
              <StatTile label={t('imageToolkit.preview.qualityUsed')} value={preview.quality_used} />
            </StatRow>
            <div style={{ textAlign: 'center', background: 'var(--bg-subtle, #f8fafc)', padding: 12, borderRadius: 8 }}>
              <img
                src={preview.preview_b64}
                alt="preview"
                style={{ maxWidth: '100%', maxHeight: 380, objectFit: 'contain', borderRadius: 6 }}
              />
            </div>
          </Stack>
        )}
      </Card>

      {batchRes && (
        <Card
          title={t('imageToolkit.results.title')}
          helpTitle={t('imageToolkit.results.help.title')}
          help={<div style={{ whiteSpace: 'pre-line' }}>{t('imageToolkit.results.help.body')}</div>}
          actions={
            <Badge tone={batchRes.failed > 0 ? 'warn' : 'ok'}>
              {t('imageToolkit.results.summary', {
                total: batchRes.total,
                succeeded: batchRes.succeeded,
                failed: batchRes.failed,
              })}
            </Badge>
          }
        >
          <div style={{ overflowX: 'auto' }}>
            <table className="tbl">
              <thead>
                <tr>
                  <th>{t('imageToolkit.results.colAsset')}</th>
                  <th>{t('imageToolkit.results.colSize')}</th>
                  <th>{t('imageToolkit.results.colDim')}</th>
                  <th>{t('imageToolkit.results.colStatus')}</th>
                </tr>
              </thead>
              <tbody>
                {batchRes.results.map((r, idx) => (
                  <tr key={`${r.source_asset_id}-${idx}`}>
                    <td className="mono">{r.source_asset_id}</td>
                    <td>{r.ok ? `${fmtBytes(r.orig_bytes)} → ${fmtBytes(r.out_bytes)}` : '-'}</td>
                    <td>{r.ok ? `${r.width}×${r.height} (${r.format})` : '-'}</td>
                    <td>
                      {!r.ok ? (
                        <Badge tone="bad">{t('imageToolkit.results.failed')}: {r.error}</Badge>
                      ) : r.deduplicated ? (
                        <Badge tone="info">{t('imageToolkit.results.dedup')}</Badge>
                      ) : (
                        <Badge tone="ok">{t('imageToolkit.results.saved')}</Badge>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </Stack>
  )
}

export default ImageToolkitWorkbench
