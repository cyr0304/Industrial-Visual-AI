const selector = '.expansion-control input[type="range"]'

/** Range inputs render :focus-visible on pointer click in Chromium. Keep real keyboard
 * focus and native range behavior, but suppress the redundant pointer-only outline. */
export function installExpansionRangeFocus() {
  function setPointer(event: Event, pointer: boolean) {
    const input = event.target
    if (input instanceof HTMLInputElement && input.matches(selector)) {
      input.toggleAttribute('data-iva-pointer-focus', pointer)
    }
  }
  document.addEventListener('pointerdown', event => setPointer(event, true), true)
  document.addEventListener('keydown', event => setPointer(event, false), true)
  document.addEventListener('focusout', event => setPointer(event, false), true)
}
