export function resultMedia(film: HTMLVideoElement, host: HTMLElement, tools: HTMLElement, footer: HTMLElement) {
  let pendingTime: number | null = null

  function seek(time: number) {
    if (!Number.isFinite(time) || time < 0) return
    pendingTime = time
    if (film.readyState === 0) return
    if (time < film.duration) film.currentTime = time
    pendingTime = null
  }

  film.addEventListener('loadedmetadata', () => {
    if (pendingTime !== null) seek(pendingTime)
  })

  function showFilm(visible: boolean, modelReady = true) {
    film.hidden = !visible
    host.hidden = visible
    tools.hidden = visible || !modelReady
    footer.hidden = !visible
    if (!visible) film.pause()
  }

  function open(url: string, options: { time?: number; captions?: string } = {}) {
    if (film.getAttribute('src') !== url) {
      film.preload = 'metadata'
      if (options.captions) {
        const track = document.createElement('track')
        track.kind = 'captions'
        track.label = '简体中文'
        track.srclang = 'zh-CN'
        track.src = options.captions
        track.default = true
        film.append(track)
      }
      film.src = url
    }
    if (options.time !== undefined) seek(options.time)
  }

  return { showFilm, open }
}
