import { createContext, useContext, type AnchorHTMLAttributes } from 'react'

export type Route = { pathname: string; search: string; hash: string }
export const readRoute = (): Route => ({pathname: location.pathname.replace(/\/+$/, '') || '/', search: location.search, hash: location.hash})
export const Router = createContext<{route: Route; navigate: (href: string, replace?: boolean) => void}>({route: {pathname:'/',search:'',hash:''},navigate:()=>{}})
export const useRoute = () => useContext(Router)
export function Link({href, onClick, ...rest}: AnchorHTMLAttributes<HTMLAnchorElement> & {href:string}) {
  const {navigate} = useRoute()
  return <a {...rest} href={href} onClick={event => {
    onClick?.(event)
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || rest.target || !href.startsWith('/')) return
    event.preventDefault()
    navigate(href)
  }} />
}
export function withQuery(route: Route, key: string, value?: string) {
  const q = new URLSearchParams(route.search)
  if (value) q.set(key,value)
  else q.delete(key)
  return route.pathname + (q.size ? '?' + q.toString() : '') + route.hash
}

