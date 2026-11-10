import { useEffect, useMemo, useRef, useState } from 'react'
import type { KeyboardEvent as ReactKeyboardEvent } from 'react'
import { t } from '../i18n'
import '../styles/parse.css'

export interface GalleryImage {
  url: string
  width?: number
  height?: number
  alt?: string
}

type GalleryItem = GalleryImage & { index?: number }
type Mode = 'single' | 'grid'

/** Keep runtime junk (e.g. the old tuple-shaped image rows) out of src. */
function cleanUrls(images: string[]): string[] {
  if (!Array.isArray(images)) return []
  const out: string[] = []
  for (const value of images) {
    if (typeof value !== 'string') continue
    const url = value.trim()
    if (/^https?:\/\//i.test(url)) out.push(url)
  }
  return out
}

export default function ImageGallery(props: {
  images: string[]
  items?: GalleryItem[]
  title?: string
  startIndex?: number
}) {
  const imgs = useMemo(() => cleanUrls(props.images), [props.images])
  const total = imgs.length
  const first = Math.max(0, Math.min(props.startIndex ?? 0, Math.max(0, total - 1)))
  const [index, setIndex] = useState(first)
  const [mode, setMode] = useState<Mode>('single')
  const [lightbox, setLightbox] = useState(false)
  const [failed, setFailed] = useState<Record<string, boolean>>({})
  const [retries, setRetries] = useState<Record<string, number>>({})
  const stageRef = useRef<HTMLDivElement | null>(null)
  const thumbRefs = useRef<Record<number, HTMLButtonElement | null>>({})
  const closeRef = useRef<HTMLButtonElement | null>(null)
  const restoreFocus = useRef(false)

  const current = total ? Math.max(0, Math.min(index, total - 1)) : 0
  const currentUrl = imgs[current] || ''
  const imageKey = imgs.join('\u0000')

  useEffect(() => {
    setIndex(first)
    setLightbox(false)
    setFailed({})
    setRetries({})
  }, [imageKey, first])

  useEffect(() => {
    if (mode !== 'single') return
    const el = thumbRefs.current[current]
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'nearest', inline: 'center', behavior: 'smooth' })
    }
  }, [current, mode])

  useEffect(() => {
    if (!lightbox) return
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    closeRef.current?.focus()
    restoreFocus.current = true
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault()
        setLightbox(false)
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault()
        if (total > 1) setIndex((i) => (Math.min(i, total - 1) - 1 + total) % total)
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        if (total > 1) setIndex((i) => (Math.min(i, total - 1) + 1) % total)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
      document.body.style.overflow = previousOverflow
    }
  }, [lightbox, total])

  useEffect(() => {
    if (lightbox || !restoreFocus.current) return
    restoreFocus.current = false
    stageRef.current?.focus()
  }, [lightbox])

  function itemFor(i: number): GalleryItem | undefined {
    if (!Array.isArray(props.items)) return undefined
    const url = imgs[i]
    return props.items.find((it) => it && it.url === url)
      ?? props.items.find((it) => Number(it?.index) === i + 1)
  }

  function altFor(i: number): string {
    return itemFor(i)?.alt || t('parse.gallery.alt', { n: i + 1 })
  }

  function dimensionsFor(i: number): string {
    const item = itemFor(i)
    const w = Number(item?.width)
    const h = Number(item?.height)
    return Number.isFinite(w) && w > 0 && Number.isFinite(h) && h > 0
      ? `${w} × ${h}`
      : ''
  }

  function srcFor(url: string): string {
    const n = retries[url] || 0
    if (!n) return url
    return `${url.split('#')[0]}#retry=${n}`
  }

  function go(delta: number) {
    if (total < 2) return
    setIndex((i) => {
      const at = Math.min(Math.max(0, i), total - 1)
      return (at + delta + total) % total
    })
  }

  function onStageKey(e: ReactKeyboardEvent<HTMLDivElement>) {
    if (e.key === 'ArrowLeft') {
      e.preventDefault()
      go(-1)
    } else if (e.key === 'ArrowRight') {
      e.preventDefault()
      go(1)
    } else if (e.key === 'Home') {
      e.preventDefault()
      setIndex(0)
    } else if (e.key === 'End') {
      e.preventDefault()
      if (total) setIndex(total - 1)
    }
  }

  function markFailed(url: string) {
    setFailed((prev) => (prev[url] ? prev : { ...prev, [url]: true }))
  }

  function retry(url: string) {
    setRetries((prev) => ({ ...prev, [url]: (prev[url] || 0) + 1 }))
    setFailed((prev) => {
      if (!prev[url]) return prev
      const next = { ...prev }
      delete next[url]
      return next
    })
  }

  const title = (props.title || '').trim()
  const dims = dimensionsFor(current)
  const counter = t('parse.gallery.counter', { n: total ? current + 1 : 0, total })

  function failPlaceholder(url: string, extra?: string) {
    return (
      <div className={'ig-error ' + (extra || '')}>
        <span>{t('parse.gallery.loadFailed')}</span>
        <button
          type="button"
          className="ig-retry"
          onClick={() => retry(url)}
        >
          {t('parse.gallery.retry')}
        </button>
      </div>
    )
  }

  return (
    <div className="ig-root">
      <div className="ig-toolbar">
        {title ? <div className="ig-title" title={title}>{title}</div> : null}
        <div className="ig-tools">
          <span className="ig-count">{t('parse.gallery.count', { n: total })}</span>
          <div className="ig-modes" role="group" aria-label={t('parse.gallery.mode')}>
            <button
              type="button"
              className={'ig-mode' + (mode === 'single' ? ' on' : '')}
              aria-pressed={mode === 'single'}
              onClick={() => setMode('single')}
            >
              {t('parse.gallery.single')}
            </button>
            <button
              type="button"
              className={'ig-mode' + (mode === 'grid' ? ' on' : '')}
              aria-pressed={mode === 'grid'}
              onClick={() => setMode('grid')}
            >
              {t('parse.gallery.list')}
            </button>
          </div>
        </div>
      </div>

      {mode === 'grid' ? (
        <div className="ig-grid">
          {imgs.map((url, i) => (
            <button
              type="button"
              className="ig-tile"
              key={url + '-' + i}
              title={t('parse.gallery.openAt', { n: i + 1 })}
              aria-label={t('parse.gallery.openAt', { n: i + 1 })}
              onClick={() => {
                setIndex(i)
                setMode('single')
              }}
            >
              {failed[url] ? (
                <span className="ig-tile-fail">{t('parse.gallery.loadFailed')}</span>
              ) : (
                <img
                  src={srcFor(url)}
                  alt={altFor(i)}
                  loading="lazy"
                  decoding="async"
                  referrerPolicy="no-referrer"
                  onError={() => markFailed(url)}
                />
              )}
              <span className="ig-tile-index" aria-hidden>{i + 1}</span>
            </button>
          ))}
          {!total ? <div className="ig-empty">{t('parse.gallery.empty')}</div> : null}
        </div>
      ) : (
        <>
          <div
            className="ig-stage"
            ref={stageRef}
            tabIndex={0}
            role="group"
            aria-label={t('parse.gallery.viewer')}
            onKeyDown={onStageKey}
          >
            {currentUrl ? (
              failed[currentUrl] ? (
                failPlaceholder(currentUrl)
              ) : (
                <button
                  type="button"
                  className="ig-stage-open"
                  title={t('parse.gallery.open')}
                  aria-label={t('parse.gallery.open')}
                  onClick={() => setLightbox(true)}
                >
                  <img
                    src={srcFor(currentUrl)}
                    alt={altFor(current)}
                    className="ig-main-img"
                    loading="lazy"
                    decoding="async"
                    referrerPolicy="no-referrer"
                    onError={() => markFailed(currentUrl)}
                  />
                </button>
              )
            ) : (
              <div className="ig-empty">{t('parse.gallery.empty')}</div>
            )}

            <button
              type="button"
              className="ig-nav ig-nav-prev"
              title={t('parse.gallery.prev')}
              aria-label={t('parse.gallery.prev')}
              disabled={total < 2}
              onClick={() => go(-1)}
            >
              ‹
            </button>
            <button
              type="button"
              className="ig-nav ig-nav-next"
              title={t('parse.gallery.next')}
              aria-label={t('parse.gallery.next')}
              disabled={total < 2}
              onClick={() => go(1)}
            >
              ›
            </button>
          </div>

          <div className="ig-meta">
            <span className="ig-counter" aria-live="polite">{counter}</span>
            {dims ? <span className="ig-dims">{dims}</span> : null}
          </div>

          {total ? (
            <div className="ig-thumbs" role="group" aria-label={t('parse.gallery.thumbs')}>
              {imgs.map((url, i) => (
                <button
                  type="button"
                  className={'ig-thumb' + (i === current ? ' on' : '')}
                  key={url + '-' + i}
                  ref={(el) => { thumbRefs.current[i] = el }}
                  title={t('parse.gallery.thumb', { n: i + 1 })}
                  aria-label={t('parse.gallery.thumb', { n: i + 1 })}
                  aria-current={i === current ? 'true' : undefined}
                  onClick={() => setIndex(i)}
                >
                  {failed[url] ? (
                    <span className="ig-thumb-fail" title={t('parse.gallery.loadFailed')}>!</span>
                  ) : (
                    <img
                      src={srcFor(url)}
                      alt=""
                      loading="lazy"
                      decoding="async"
                      referrerPolicy="no-referrer"
                      onError={() => markFailed(url)}
                    />
                  )}
                </button>
              ))}
            </div>
          ) : null}
        </>
      )}

      {lightbox && currentUrl ? (
        <div
          className="ig-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={title || t('parse.gallery.fullscreen')}
          onClick={(e) => {
            if (e.target === e.currentTarget) setLightbox(false)
          }}
        >
          <button
            type="button"
            className="ig-lightbox-close"
            ref={closeRef}
            title={t('parse.gallery.close')}
            aria-label={t('parse.gallery.close')}
            onClick={() => setLightbox(false)}
          >
            ×
          </button>
          <button
            type="button"
            className="ig-nav ig-lightbox-prev"
            title={t('parse.gallery.prev')}
            aria-label={t('parse.gallery.prev')}
            disabled={total < 2}
            onClick={(e) => {
              e.stopPropagation()
              go(-1)
            }}
          >
            ‹
          </button>
          <div className="ig-lightbox-body" onClick={(e) => e.stopPropagation()}>
            {failed[currentUrl] ? (
              failPlaceholder(currentUrl, 'ig-error-lightbox')
            ) : (
              <img
                className="ig-lightbox-img"
                src={srcFor(currentUrl)}
                alt={altFor(current)}
                loading="lazy"
                decoding="async"
                referrerPolicy="no-referrer"
                onError={() => markFailed(currentUrl)}
              />
            )}
            <div className="ig-lightbox-meta">
              <span className="ig-counter" aria-live="polite">{counter}</span>
              {dims ? <span className="ig-dims">{dims}</span> : null}
            </div>
          </div>
          <button
            type="button"
            className="ig-nav ig-lightbox-next"
            title={t('parse.gallery.next')}
            aria-label={t('parse.gallery.next')}
            disabled={total < 2}
            onClick={(e) => {
              e.stopPropagation()
              go(1)
            }}
          >
            ›
          </button>
        </div>
      ) : null}
    </div>
  )
}
