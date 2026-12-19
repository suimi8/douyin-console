import { useEffect, useRef } from 'react'
import { usePageActive } from '../app/PageActivityContext'
import { startPagePolling } from '../lib/pagePolling'
import type { PagePollingContext, PagePollingGate } from '../lib/pagePolling'

/**
 * Suspend read-only refreshes while the kept page or browser document is hidden.
 * Refresh immediately on activation/visibility return, then wait intervalMs after
 * each completion. Return the entire read promise to prevent overlapping polls.
 * In-flight work is never aborted; guard result commits with context.isCurrent()
 * when dependency changes/unmount can make a response obsolete.
 */
export function usePagePolling(
  callback: (context: PagePollingContext) => void | Promise<unknown>,
  intervalMs: number,
  deps: readonly unknown[] = [],
  enabled = true,
): void {
  const pageActive = usePageActive()
  const callbackRef = useRef(callback)
  callbackRef.current = callback
  const gate = useRef<PagePollingGate>({ pending: null })

  useEffect(() => {
    if (!pageActive || !enabled || typeof document === 'undefined') return
    return startPagePolling(
      (context) => callbackRef.current(context),
      intervalMs,
      {
        isVisible: () => document.visibilityState !== 'hidden',
        subscribeVisibility: (listener) => {
          document.addEventListener('visibilitychange', listener)
          return () => document.removeEventListener('visibilitychange', listener)
        },
        setTimeout: (fn, delay) => window.setTimeout(fn, delay),
        clearTimeout: (timer) => window.clearTimeout(timer),
      },
      gate.current,
    )
    // Callers supply only read-scope dependencies, not the fresh callback identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pageActive, enabled, intervalMs, ...deps])
}
