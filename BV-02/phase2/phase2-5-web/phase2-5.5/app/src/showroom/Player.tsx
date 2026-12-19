import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { products } from './catalog'
import { exactDuration, formatTime, type Film } from './film-library'
import { Glyph } from './ui'

export default function Player({film,close}: {film:Film;close:()=>void}) {
  const panel=useRef<HTMLDialogElement>(null)
  const media=useRef<HTMLVideoElement>(null)
  const screen=useRef<HTMLDivElement>(null)
  const [attempt,setAttempt]=useState(0)
  const [time,setTime]=useState(0)
  const [duration,setDuration]=useState(film.duration)
  const [paused,setPaused]=useState(true)
  const [captions,setCaptions]=useState(true)
  const [captionLine,setCaptionLine]=useState('')
  const [captionFailed,setCaptionFailed]=useState(false)
  const [message,setMessage]=useState('')
  const [failure,setFailure]=useState('')
  const [ready,setReady]=useState(false)
  const [full,setFull]=useState(false)
  const p=products.find(p=>p.key===film.product)!
  useLayoutEffect(()=>{
    const d=panel.current!
    const prev=document.activeElement instanceof HTMLElement?document.activeElement:null
    d.showModal()
    const old=document.body.style.overflow
    document.body.style.overflow='hidden'
    return ()=>{
      d.close()
      document.body.style.overflow=old
      if(prev?.isConnected) prev.focus({preventScroll:true})
    }
  },[])
  useLayoutEffect(()=>{
    const el=media.current!
    const target=screen.current
    const trackElement=el.querySelector('track')!
    const track=trackElement.track
    const updateCaption=()=>{
      setCaptionLine(Array.from(track.activeCues ?? [],cue=>(cue as VTTCue).text).join(' '))
    }
    const onCaptionError=()=>setCaptionFailed(true)
    trackElement.addEventListener('error',onCaptionError)
    track.mode='hidden'
    track.addEventListener('cuechange',updateCaption)
    const onFull=()=>setFull(document.fullscreenElement===target)
    const onVisibility=()=>{
      if(document.hidden) el.pause()
    }
    const onMediaError=()=>{
      if(!el.error) return
      setFailure('无法播放这条影片。请检查本地文件或浏览器的 H.264 解码支持。')
      setPaused(true)
    }
    // 先监听媒体错误，再分配地址，避免错过本机请求的即时失败。
    el.addEventListener('error',onMediaError)
    document.addEventListener('fullscreenchange',onFull)
    document.addEventListener('visibilitychange',onVisibility)
    el.src=film.source
    if(!document.hidden) el.play().catch(onMediaError)
    return ()=>{
      el.removeEventListener('error',onMediaError)
      document.removeEventListener('fullscreenchange',onFull)
      document.removeEventListener('visibilitychange',onVisibility)
      el.pause()
      track.removeEventListener('cuechange',updateCaption)
      trackElement.removeEventListener('error',onCaptionError)
      track.mode='disabled'
      trackElement.removeAttribute('src')
      el.removeAttribute('poster')
      el.removeAttribute('src')
      el.load()
      if(document.fullscreenElement===target) void document.exitFullscreen().catch(()=>{})
    }
  },[attempt,film.source])
  useEffect(()=>{
    if(ready||failure) return
    const timer=window.setTimeout(()=>setFailure('影片加载超时。请重试，或返回视频中心选择其他影片。'),15000)
    return ()=>window.clearTimeout(timer)
  },[ready,attempt,failure])
  function retry(){setFailure('');setMessage('');setCaptionLine('');setCaptionFailed(false);setTime(0);setReady(false);setAttempt(x=>x+1)}
  function toggle(){
    const el=media.current
    if(!el) return
    if(el.paused) el.play().catch(()=>setMessage('无法开始播放。请重试。'))
    else el.pause()
  }
  function seek(value:number){const el=media.current;if(el && ready){el.currentTime=Math.min(value,el.duration);setTime(el.currentTime)}}
  async function fullscreen(){
    try{
      const el=screen.current!
      if(document.fullscreenElement) await document.exitFullscreen()
      else if(document.fullscreenEnabled && el.requestFullscreen) await el.requestFullscreen()
      else{
        const video=media.current as HTMLVideoElement & {webkitEnterFullscreen?:()=>void}
        if(video.webkitEnterFullscreen) video.webkitEnterFullscreen()
        else setMessage('此浏览器不支持全屏播放。')
      }
    }catch{setMessage('无法进入全屏，请使用浏览器的窗口模式。')}
  }
  return <dialog ref={panel} className="player-dialog" aria-labelledby="film-title" onCancel={e=>{e.preventDefault();close()}} onClick={e=>{if(e.target===e.currentTarget)close()}}>
    <div className="player-inner">
      <header className="player-head"><div><p className="eyebrow">{p.label} · {p.name} · {exactDuration(film.duration)}</p><h2 id="film-title">{film.title}</h2></div>
        <button type="button" className="icon-button" aria-label="关闭播放器" onClick={close} autoFocus><Glyph kind="close"/></button></header>
      <div ref={screen} className="player-screen">
        <div className="video-box">
          <video key={attempt} ref={media} poster={film.poster} preload="metadata" playsInline muted aria-label={p.name+'：'+film.title}
            onLoadedMetadata={e=>setDuration(e.currentTarget.duration)}
            onLoadedData={()=>{setReady(true);setFailure('')}}
            onTimeUpdate={e=>setTime(e.currentTarget.currentTime)}
            onCanPlay={()=>{setReady(true);setFailure('')}}
            onPlay={()=>{setPaused(false);setMessage('')}} onPlaying={()=>{setReady(true);setFailure('')}} onPause={()=>setPaused(true)} onEnded={()=>setPaused(true)}>
            <track kind="captions" label="简体中文导读" srcLang="zh-CN" src={film.captions}/>
          </video>
          {failure?<div className="film-feedback" role="alert"><p>{failure}</p><button className="action dark-outline" onClick={retry}>重试影片</button></div>:
            !ready?<p className="film-feedback" role="status">正在准备影片…</p>:null}
        </div>
        <div className="player-caption" role="group" hidden={!captions} aria-label="当前中文导读">
          {ready&&!failure&&(captionFailed?<span role="status">中文导读加载失败，仍可观看影片。</span>:captionLine)}
        </div>
        <div className="player-controls" role="group" aria-label="视频播放控制">
          <button type="button" onClick={toggle} disabled={!!failure}>{paused?'播放':'暂停'}</button>
          <span className="time-display" aria-label="当前时间与总时长">{formatTime(time)} / {formatTime(duration)}</span>
          <input type="range" aria-label="播放进度" min="0" max={duration} step=".01" value={Math.min(time,duration)} disabled={!ready||!!failure} onChange={e=>seek(Number(e.currentTarget.value))}/>
          <button type="button" aria-pressed={captions} onClick={()=>setCaptions(x=>!x)}>中文导读</button>
          <button type="button" onClick={()=>void fullscreen()} disabled={!ready||!!failure}>{full?'退出全屏':'全屏'}</button>
        </div>
        {message && <p className="player-status" role="status">{message}</p>}
      </div>
      <p className="film-description">{film.description} <span>简体中文版 · 无配音</span></p>
      <div className="film-chapters"><h3>中文章节导览</h3><div>{film.chapters.map((chapter,i)=><button key={chapter.time} type="button" disabled={!ready||!!failure} onClick={()=>seek(chapter.time)}
        aria-pressed={time>=chapter.time&&time<(film.chapters[i+1]?.time??duration+.1)}><span>{formatTime(chapter.time)}</span> {chapter.title}</button>)}</div></div>
    </div>
  </dialog>
}

