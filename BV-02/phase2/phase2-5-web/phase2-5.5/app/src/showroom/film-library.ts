import data from './media-data.json'
export type Film = (typeof data)[number]
export const films:Film[]=data
export const formatTime=(seconds:number) => {
  const n=Math.floor(Number.isFinite(seconds)?Math.max(0,seconds):0)
  return Math.floor(n/60)+':'+String(n%60).padStart(2,'0')
}
export const exactDuration=(seconds:number)=>seconds.toFixed(2).replace(/\.00$/,'')+' 秒'

