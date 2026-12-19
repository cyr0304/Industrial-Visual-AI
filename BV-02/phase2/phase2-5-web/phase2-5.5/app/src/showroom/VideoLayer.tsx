import { useLayoutEffect, useRef } from 'react'
import { films } from './film-library'
import Player from './Player'

function MissingFilm({close}:{close:()=>void}) {
  const dialog=useRef<HTMLDialogElement>(null)
  useLayoutEffect(()=>{const el=dialog.current!;el.showModal();return ()=>el.close()},[])
  return <dialog className="player-dialog missing-film" ref={dialog} aria-labelledby="missing-film-title" onCancel={e=>{e.preventDefault();close()}}>
    <h2 id="missing-film-title">未找到影片</h2><p>这条影片没有登记在正式视频库中。</p><button className="action dark-outline" onClick={close}>关闭播放器</button>
  </dialog>
}
export default function VideoLayer({id,close}:{id:string;close:()=>void}) {
  const film=films.find(f=>f.id===id)
  return film?<Player key={id} film={film} close={close}/>:<MissingFilm close={close}/>
}

