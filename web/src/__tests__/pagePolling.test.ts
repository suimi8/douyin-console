import { startPagePolling } from '../lib/pagePolling'
import type { PagePollingContext, PagePollingEnvironment, PagePollingGate } from '../lib/pagePolling'

function assert(condition: unknown, message: string): void {
  if (!condition) throw new Error(`pagePolling: ${message}`)
}

function deferred() {
  let resolve!: () => void
  const promise = new Promise<void>((done) => { resolve = done })
  return { promise, resolve }
}

async function flush(): Promise<void> {
  for (let i = 0; i < 12; i += 1) await Promise.resolve()
}

function harness(initiallyVisible = true) {
  let visible = initiallyVisible
  let nextId = 0
  const timers = new Map<number, { callback: () => void; delay: number }>()
  const listeners = new Set<() => void>()
  const environment: PagePollingEnvironment = {
    isVisible: () => visible,
    subscribeVisibility: (listener) => {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    setTimeout: (callback, delay) => {
      const id = ++nextId
      timers.set(id, { callback, delay })
      return id
    },
    clearTimeout: (id) => { timers.delete(id) },
  }
  return {
    environment,
    timers,
    listeners,
    visibility(value: boolean) {
      visible = value
      for (const listener of listeners) listener()
    },
    tick() {
      const entry = timers.entries().next().value
      if (!entry) throw new Error('pagePolling: expected a scheduled timer')
      timers.delete(entry[0])
      entry[1].callback()
    },
  }
}

/** Zero-network, zero-DOM async tests; runner must await this export. */
export async function checkPagePollingCases(): Promise<number> {
  let passed = 0
  {
    const h = harness()
    const calls: number[] = []
    const stop = startPagePolling(() => { calls.push(1) }, 8000, h.environment)
    await flush()
    assert(calls.length === 1, 'visible mount refreshes immediately')
    assert(h.timers.size === 1 && [...h.timers.values()][0].delay === 8000, 'completion schedules the configured delay')
    h.tick()
    await flush()
    assert(calls.length === 2, 'timer refreshes again')
    stop()
    assert(h.timers.size === 0 && h.listeners.size === 0, 'cleanup removes timer and listener')
    passed += 1
  }
  {
    const h = harness(false)
    const calls: number[] = []
    const stop = startPagePolling(() => { calls.push(1) }, 8000, h.environment)
    await flush()
    assert(calls.length === 0 && h.timers.size === 0, 'hidden mount performs no reads or timer work')
    h.visibility(true)
    await flush()
    assert(calls.length === 1, 'visibility return refreshes immediately')
    h.visibility(false)
    assert(h.timers.size === 0, 'hiding clears the next timer')
    h.visibility(true)
    await flush()
    assert(calls.length === 2, 'second visibility return refreshes immediately')
    stop()
    passed += 1
  }
  {
    const h = harness()
    const request = deferred()
    const calls: number[] = []
    const stop = startPagePolling(() => { calls.push(1); return request.promise }, 8000, h.environment)
    await flush()
    assert(calls.length === 1 && h.timers.size === 0, 'slow read has no overlapping interval')
    h.visibility(false)
    h.visibility(true)
    h.visibility(false)
    h.visibility(true)
    await flush()
    assert(calls.length === 1, 'repeated resume never overlaps an in-flight read')
    request.resolve()
    await flush()
    assert(calls.length === 2 && h.timers.size === 1, 'resume requests coalesce into one read after completion')
    stop()
    passed += 1
  }
  {
    const h = harness()
    const request = deferred()
    let context: PagePollingContext | undefined
    const stop = startPagePolling((current) => { context = current; return request.promise }, 8000, h.environment)
    await flush()
    assert(context?.isCurrent(), 'read context starts current')
    stop()
    assert(context && !context.isCurrent(), 'cleanup invalidates late result commits without cancelling work')
    request.resolve()
    await flush()
    assert(h.timers.size === 0 && h.listeners.size === 0, 'in-flight completion after cleanup cannot rearm timers')
    passed += 1
  }
  {
    const h = harness()
    const oldRead = deferred()
    const gate: PagePollingGate = { pending: null }
    const calls: string[] = []
    const stopOld = startPagePolling(() => { calls.push('old'); return oldRead.promise }, 8000, h.environment, gate)
    await flush()
    stopOld()
    const stopNew = startPagePolling(() => { calls.push('new') }, 8000, h.environment, gate)
    await flush()
    assert(calls.join(',') === 'old', 'dependency/page restart shares the in-flight gate')
    oldRead.resolve()
    await flush()
    assert(calls.join(',') === 'old,new', 'reactivation refreshes once old read settles')
    stopNew()
    passed += 1
  }
  {
    const h = harness()
    const request = deferred()
    const gate: PagePollingGate = { pending: null }
    const calls: string[] = []
    const stopOld = startPagePolling(() => request.promise, 8000, h.environment, gate)
    await flush()
    stopOld()
    const stopNew = startPagePolling(() => { calls.push('unexpected') }, 8000, h.environment, gate)
    stopNew()
    request.resolve()
    await flush()
    assert(calls.length === 0 && h.timers.size === 0, 'disposed queued resume cannot read or schedule')
    passed += 1
  }
  {
    const h = harness()
    const calls: number[] = []
    const stop = startPagePolling(() => { calls.push(1); throw new Error('expected read failure') }, 8000, h.environment)
    await flush()
    assert(h.timers.size === 1, 'synchronous failure does not kill polling')
    h.tick()
    await flush()
    assert(calls.length === 2, 'failed read is retried at the next interval')
    stop()
    const stopReject = startPagePolling(() => Promise.reject(new Error('expected rejection')), 8000, h.environment)
    await flush()
    assert(h.timers.size === 1, 'async rejection does not kill polling')
    stopReject()
    passed += 1
  }
  {
    const h = harness()
    const calls: string[] = []
    const current = { callback: () => { calls.push('old') } }
    const stop = startPagePolling(() => current.callback(), 8000, h.environment)
    await flush()
    current.callback = () => { calls.push('fresh') }
    h.tick()
    await flush()
    assert(calls.join(',') === 'old,fresh', 'callback indirection reads the fresh callback without restarting')
    stop()
    passed += 1
  }
  {
    const h = harness()
    const calls: number[] = []
    const stop = startPagePolling(() => { calls.push(1) }, 8000, h.environment)
    h.visibility(false)
    await flush()
    assert(calls.length === 0 && h.timers.size === 0, 'hide before queued initial read suppresses it')
    stop()
    passed += 1
  }
  {
    for (const interval of [0, -1, NaN, Infinity]) {
      const h = harness()
      const stop = startPagePolling(() => { throw new Error('disabled polling ran') }, interval, h.environment)
      await flush()
      assert(h.timers.size === 0 && h.listeners.size === 0, 'invalid/disabled interval creates no work')
      stop()
    }
    passed += 1
  }
  return passed
}
