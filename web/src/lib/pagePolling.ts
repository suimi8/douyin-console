/** Read-only polling only: stopping this scheduler never aborts an in-flight request. */
export interface PagePollingContext {
  /** False after cleanup (including dependency changes); use before committing a result. */
  isCurrent: () => boolean
}

export interface PagePollingGate {
  pending: Promise<void> | null
}

export interface PagePollingEnvironment {
  isVisible: () => boolean
  subscribeVisibility: (listener: () => void) => () => void
  setTimeout: (callback: () => void, delay: number) => number
  clearTimeout: (timer: number) => void
}

/**
 * A completion-based timer chain, with a gate shared across effect restarts.
 * The callback owns error presentation; a rejected read must not stop future polls.
 */
export function startPagePolling(
  callback: (context: PagePollingContext) => void | Promise<unknown>,
  intervalMs: number,
  environment: PagePollingEnvironment,
  gate: PagePollingGate = { pending: null },
): () => void {
  if (!Number.isFinite(intervalMs) || intervalMs <= 0) return () => {}

  let disposed = false
  let timer: number | null = null
  let waitingFor: Promise<void> | null = null
  let visible = environment.isVisible()
  const context: PagePollingContext = { isCurrent: () => !disposed }
  const allowed = () => !disposed && environment.isVisible()
  const clearTimer = () => {
    if (timer !== null) environment.clearTimeout(timer)
    timer = null
  }
  const schedule = () => {
    clearTimer()
    if (allowed()) timer = environment.setTimeout(run, intervalMs)
  }
  function run(): void {
    clearTimer()
    if (!allowed()) return
    if (gate.pending) {
      // A prior effect/request is still finishing. Queue at most one resume read.
      if (waitingFor !== gate.pending) {
        waitingFor = gate.pending
        void waitingFor.then(() => {
          waitingFor = null
          run()
        })
      }
      return
    }
    const pending = Promise.resolve()
      .then(() => {
        if (allowed()) return callback(context)
      })
      .then(() => {}, () => {})
    gate.pending = pending
    void pending.then(() => {
      if (gate.pending === pending) gate.pending = null
      schedule()
    })
  }
  const unsubscribe = environment.subscribeVisibility(() => {
    const nextVisible = environment.isVisible()
    if (visible === nextVisible) return
    visible = nextVisible
    if (visible) run()
    else clearTimer()
  })
  run()

  return () => {
    disposed = true
    clearTimer()
    unsubscribe()
  }
}
