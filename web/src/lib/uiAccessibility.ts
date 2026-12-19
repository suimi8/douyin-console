/** DOM-only modal coordination; deliberately does not modify app/menu inert state. */
type ModalEntry = {
  dialog: HTMLElement
  layer: HTMLElement
  opener: HTMLElement | null
  close: () => void
  hidden: string | null
  inert: string | null
  zIndex: string
  order: number
}

let activationOrder = 0
/** Reserve during render: nested React layout effects run child-first. */
export function nextModalOrder(): number { return ++activationOrder }

const modalStack: ModalEntry[] = []
let savedOverflow = ''
let savedOverflowPriority = ''

function available(element: HTMLElement): boolean {
  const style = getComputedStyle(element)
  return element.isConnected && !element.closest('[inert], [hidden], [aria-hidden="true"]')
    && !element.matches(':disabled') && style.visibility !== 'hidden'
    && style.display !== 'none' && element.getClientRects().length > 0
}

function focusable(dialog: HTMLElement): HTMLElement[] {
  return Array.from(dialog.querySelectorAll<HTMLElement>(
    'a[href], area[href], button, input:not([type="hidden"]), select, textarea, iframe, audio[controls], video[controls], [contenteditable="true"], [tabindex]',
  )).filter((element) => element.tabIndex >= 0 && available(element))
}

function focusDialog(entry: ModalEntry) {
  const autofocus = entry.dialog.querySelector<HTMLElement>('[autofocus]')
  const target = autofocus && available(autofocus) ? autofocus : entry.dialog
  target.focus({ preventScroll: true })
}

function syncLayers() {
  modalStack.forEach((entry, index) => {
    entry.layer.style.zIndex = String(1300 + index)
    if (index === modalStack.length - 1) {
      restoreAttribute(entry.dialog, 'aria-hidden', entry.hidden)
      restoreAttribute(entry.dialog, 'inert', entry.inert)
    } else {
      entry.dialog.setAttribute('aria-hidden', 'true')
      entry.dialog.setAttribute('inert', '')
    }
  })
}

function restoreAttribute(element: HTMLElement, name: string, value: string | null) {
  if (value === null) element.removeAttribute(name)
  else element.setAttribute(name, value)
}

function onKeyDown(event: KeyboardEvent) {
  const top = modalStack.at(-1)
  if (!top || event.defaultPrevented || event.isComposing) return
  if (event.key === 'Escape') {
    // Capture before the app's bubbling Escape listener, so one key closes one layer.
    event.preventDefault()
    event.stopImmediatePropagation()
    if (!event.repeat) top.close()
  } else if (event.key === 'Tab') {
    const elements = focusable(top.dialog)
    const active = document.activeElement
    const index = elements.indexOf(active as HTMLElement)
    if (!elements.length || index < 0 || (!event.shiftKey && index === elements.length - 1)
      || (event.shiftKey && index === 0)) {
      event.preventDefault()
      const target = event.shiftKey ? elements.at(-1) : elements[0]
      ;(target ?? top.dialog).focus({ preventScroll: true })
    }
  }
}

function onFocusIn(event: FocusEvent) {
  const top = modalStack.at(-1)
  if (top && event.target instanceof Node && !top.dialog.contains(event.target)) focusDialog(top)
}

/** Registers one open modal; cleanup supports LIFO and out-of-order unmounts. */
export function registerModal(
  dialog: HTMLElement,
  layer: HTMLElement,
  close: () => void,
  opener: HTMLElement | null = document.activeElement instanceof HTMLElement ? document.activeElement : null,
  order = nextModalOrder(),
): () => void {
  const entry: ModalEntry = {
    dialog, layer, opener, close,
    hidden: dialog.getAttribute('aria-hidden'), inert: dialog.getAttribute('inert'),
    zIndex: layer.style.zIndex, order,
  }
  if (!modalStack.length) {
    savedOverflow = document.body.style.getPropertyValue('overflow')
    savedOverflowPriority = document.body.style.getPropertyPriority('overflow')
    document.body.style.setProperty('overflow', 'hidden')
    window.addEventListener('keydown', onKeyDown, true)
    document.addEventListener('focusin', onFocusIn, true)
  }
  modalStack.push(entry)
  modalStack.sort((a, b) => a.order - b.order)
  syncLayers()
  // Keep a descendant's React autoFocus, otherwise focus the named dialog, not a destructive action.
  if (modalStack.at(-1) === entry && !dialog.contains(document.activeElement)) focusDialog(entry)

  let removed = false
  return () => {
    if (removed) return
    removed = true
    const index = modalStack.indexOf(entry)
    const wasTop = index === modalStack.length - 1
    // If a lower modal disappears first, pass its original opener up the chain.
    modalStack.forEach((other) => {
      if (other !== entry && other.opener && dialog.contains(other.opener)) other.opener = entry.opener
    })
    modalStack.splice(index, 1)
    restoreAttribute(dialog, 'aria-hidden', entry.hidden)
    restoreAttribute(dialog, 'inert', entry.inert)
    layer.style.zIndex = entry.zIndex
    syncLayers()
    const top = modalStack.at(-1)
    if (!top) {
      window.removeEventListener('keydown', onKeyDown, true)
      document.removeEventListener('focusin', onFocusIn, true)
      if (document.body.style.getPropertyValue('overflow') === 'hidden') {
        if (savedOverflow) document.body.style.setProperty('overflow', savedOverflow, savedOverflowPriority)
        else document.body.style.removeProperty('overflow')
      }
    }
    if (wasTop) {
      if (entry.opener && available(entry.opener) && (!top || top.dialog.contains(entry.opener))) {
        entry.opener.focus({ preventScroll: true })
      } else if (top) focusDialog(top)
    }
  }
}
