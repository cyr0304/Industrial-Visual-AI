export function mountExpansion(host: HTMLElement, title: string, change: (value: number) => void, restore: () => void) {
  const id = `${host.id}-range`
  host.classList.add('expansion-control')
  host.innerHTML = `<h3></h3>
    <div class="range-head"><label for="${id}">展开程度</label><output for="${id}">0%</output></div>
    <input type="range" id="${id}" min="0" max="100" value="0" step="1">
    <button type="button" class="restore-expansion">复原</button>`
  host.querySelector('h3')!.textContent = title
  const range = host.querySelector('input')!
  const value = host.querySelector('output')!
  function paint(percent: number) {
    range.value = String(percent)
    value.value = `${percent}%`
    range.setAttribute('aria-valuetext', value.value)
  }
  range.addEventListener('input', () => change(Number(range.value)))
  host.querySelector('button')!.addEventListener('click', restore)
  return paint
}
