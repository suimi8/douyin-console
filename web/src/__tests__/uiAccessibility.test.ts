import { registerModal } from '../lib/uiAccessibility'

/** Offline synthetic DOM: no browser packages, backend, timers or network. */
export function checkUiAccessibilityCases(): number {
  let passed = 0
  const assert = (value: unknown, message: string) => {
    if (!value) throw new Error(message)
    passed++
  }
  class Style {
    values = new Map<string, string>()
    priorities = new Map<string, string>()
    zIndex = ''
    visibility = 'visible'
    display = 'block'
    getPropertyValue(name: string) { return this.values.get(name) ?? '' }
    getPropertyPriority(name: string) { return this.priorities.get(name) ?? '' }
    setProperty(name: string, value: string, priority = '') { this.values.set(name, value); this.priorities.set(name, priority) }
    removeProperty(name: string) { this.values.delete(name); this.priorities.delete(name) }
  }
  const doc = new EventTarget() as EventTarget & { activeElement: Element | null; body: Element }
  class Element {
    style = new Style()
    attrs = new Map<string, string>()
    children: Element[] = []
    parent: Element | null = null
    isConnected = true
    disabled = false
    tabIndex = 0
    append(child: Element) { this.children.push(child); child.parent = this }
    getAttribute(name: string) { return this.attrs.get(name) ?? null }
    setAttribute(name: string, value: string) { this.attrs.set(name, value) }
    removeAttribute(name: string) { this.attrs.delete(name) }
    contains(node: unknown): boolean { return this === node || this.children.some((child) => child.contains(node)) }
    closest(_selector: string): Element | null {
      return ['inert', 'hidden'].some((key) => this.attrs.has(key)) || this.attrs.get('aria-hidden') === 'true'
        ? this : this.parent?.closest(_selector) ?? null
    }
    matches(_selector: string) { return this.disabled }
    getClientRects() { return this.style.display === 'none' ? [] : [{}] }
    querySelector(_selector: string) { return null }
    querySelectorAll(_selector: string): Element[] { return this.children.flatMap((child) => [child, ...child.querySelectorAll(_selector)]) }
    focus(_options?: unknown) { doc.activeElement = this }
  }
  doc.body = new Element()
  doc.activeElement = null
  const win = new EventTarget()
  const globals: Record<string, unknown> = {
    document: doc, window: win, HTMLElement: Element, Node: Element,
    getComputedStyle: (element: Element) => element.style,
  }
  const saved = new Map(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]))
  Object.entries(globals).forEach(([key, value]) => Object.defineProperty(globalThis, key, { configurable: true, value }))
  const cleanups: (() => void)[] = []
  const open = (dialog: Element, close = () => {}) => {
    const layer = new Element()
    layer.append(dialog)
    const cleanup = registerModal(dialog as unknown as HTMLElement, layer as unknown as HTMLElement, close)
    cleanups.push(cleanup)
    return cleanup
  }
  const key = (value: string, shiftKey = false) => {
    const event = new Event('keydown', { cancelable: true })
    Object.assign(event, { key: value, shiftKey, repeat: false, isComposing: false })
    win.dispatchEvent(event)
    return event
  }
  try {
    const opener = new Element()
    opener.focus()
    doc.body.style.setProperty('overflow', 'auto', 'important')
    const parent = new Element()
    const parentButton = new Element()
    parent.append(parentButton)
    let parentClosed = 0
    const closeParent = open(parent, () => parentClosed++)
    assert(doc.activeElement === parent, 'opening focuses the dialog, not an action')
    assert(doc.body.style.getPropertyValue('overflow') === 'hidden', 'opening locks body scrolling')
    parentButton.focus()
    const child = new Element()
    const first = new Element()
    const last = new Element()
    child.append(first); child.append(last)
    let childClosed = 0
    const closeChild = open(child, () => childClosed++)
    assert(parent.getAttribute('inert') === '', 'underlying modal is inert')
    assert(parent.getAttribute('aria-hidden') === 'true', 'underlying modal is hidden from accessibility tree')
    const escape = key('Escape')
    assert(childClosed === 1 && parentClosed === 0 && escape.defaultPrevented, 'Escape closes only the top modal')
    last.focus(); key('Tab')
    assert(doc.activeElement === first, 'Tab wraps from final control')
    first.focus(); key('Tab', true)
    assert(doc.activeElement === last, 'Shift+Tab wraps from first control')
    closeChild()
    assert(doc.activeElement === parentButton, 'child close restores its parent opener')
    assert(parent.getAttribute('inert') === null, 'parent becomes interactive again')
    assert(doc.body.style.getPropertyValue('overflow') === 'hidden', 'body stays locked while parent remains')
    closeParent()
    assert(doc.activeElement === opener, 'last close restores original opener')
    assert(doc.body.style.getPropertyValue('overflow') === 'auto' && doc.body.style.getPropertyPriority('overflow') === 'important', 'body overflow and priority are restored')
    closeParent()
    assert(doc.body.style.getPropertyValue('overflow') === 'auto', 'cleanup is idempotent')

    opener.focus()
    const lower = new Element()
    const nestedOpener = new Element()
    lower.append(nestedOpener)
    const closeLower = open(lower)
    nestedOpener.focus()
    const upper = new Element()
    const closeUpper = open(upper)
    closeLower()
    lower.isConnected = false; nestedOpener.isConnected = false
    assert(doc.activeElement === upper, 'out-of-order lower close does not steal focus')
    assert(doc.body.style.getPropertyValue('overflow') === 'hidden', 'out-of-order close retains scroll lock')
    closeUpper()
    assert(doc.activeElement === opener, 'out-of-order close transfers opener chain')

    opener.focus()
    opener.setAttribute('inert', '')
    const closeMenuModal = open(new Element())
    closeMenuModal()
    assert(opener.getAttribute('inert') === '', 'modal cleanup never removes external menu inert state')
    assert(doc.activeElement !== opener, 'restoration does not focus an inert opener')
    opener.removeAttribute('inert')

    // React mounts descendant layout effects first; render activation order must win.
    const outer = new Element()
    const inner = new Element()
    const innerLayer = new Element()
    const outerLayer = new Element()
    innerLayer.append(inner); outerLayer.append(outer)
    first.focus() // Simulate child autoFocus stealing document.activeElement before registration.
    const unregisterInner = registerModal(inner as unknown as HTMLElement, innerLayer as unknown as HTMLElement, () => {}, opener as unknown as HTMLElement, 10000)
    cleanups.push(unregisterInner)
    const unregisterOuter = registerModal(outer as unknown as HTMLElement, outerLayer as unknown as HTMLElement, () => {}, opener as unknown as HTMLElement, 9999)
    cleanups.push(unregisterOuter)
    assert(outer.getAttribute('inert') === '' && inner.getAttribute('inert') === null && doc.activeElement === inner, 'render order wins over child-first layout effects')
    unregisterInner(); unregisterOuter()
    assert(doc.activeElement === opener, 'explicit precommit opener survives React autoFocus')
    return passed
  } finally {
    cleanups.reverse().forEach((cleanup) => cleanup())
    saved.forEach((descriptor, name) => {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else Reflect.deleteProperty(globalThis, name)
    })
  }
}
