import type { GuidePoint, View } from '../src/runtime'

export type Shot = { label: string; time: number; direction?: GuidePoint; view?: View }

export function mountShots(panel: HTMLElement, shots: Shot[], open: (time: number) => void, view: (shot: Shot) => void) {
  panel.innerHTML = `<h2>影片章节</h2>
    <div class="steps film-steps" role="group" aria-label="影片章节"></div>
    <button type="button" class="primary" hidden>用三维查看这个方向</button>`
  const list = panel.querySelector<HTMLElement>('.steps')!
  const action = panel.querySelector<HTMLButtonElement>('.primary')!
  let current = 0

  function choose(index: number) {
    current = index
    const shot = shots[index]
    buttons.forEach((button, i) => button.setAttribute('aria-pressed', String(i === index)))
    action.hidden = !shot.direction && !shot.view
    open(shot.time)
  }

  const buttons = shots.map((shot, index) => {
    const button = document.createElement('button')
    button.type = 'button'
    const name = document.createElement('span')
    name.textContent = shot.label
    const time = document.createElement('time')
    time.textContent = `${shot.time} 秒`
    button.append(name, time)
    button.addEventListener('click', () => choose(index))
    return button
  })
  list.append(...buttons)
  action.addEventListener('click', () => { if (shots[current]) view(shots[current]) })

  return { seek: (time?: number) => {
    const index = time === undefined ? -1 : shots.findIndex(shot => shot.time === time)
    if (shots[current]) choose(index >= 0 ? index : current)
  } }
}
