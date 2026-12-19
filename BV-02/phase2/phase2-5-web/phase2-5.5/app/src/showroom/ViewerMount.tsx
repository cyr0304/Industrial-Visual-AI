import { useEffect, useState } from 'react'
import { ProductViewer } from '../components/ProductViewer/ProductViewer'
import { loadProduct, loadRegistry, ViewerError, type ProductAdapter } from '../config/product'
import type { Product } from './catalog'

type Result = { adapter: ProductAdapter } | { error: string }
export default function ViewerMount({product}: {product:Product}) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<Result|null>(null)
  function retry() { setResult(null); setAttempt(n=>n+1) }

  useEffect(()=>{
    const controller=new AbortController()
    async function start() {
      const registry=await loadRegistry(controller.signal)
      const entry=registry.find(item=>item.id===product.id)
      if(!entry) throw new ViewerError('该产品未登记三维配置。')
      return loadProduct(entry,controller.signal)
    }
    start().then(adapter=>{if(!controller.signal.aborted) setResult({adapter})}).catch((e:unknown)=>{
      if(!controller.signal.aborted) setResult({error:e instanceof ViewerError?e.message:'无法读取三维配置。请重试。'})
    })
    return ()=>controller.abort()
  },[product.id,attempt])
  if (!result) return <div className="viewer-loading" role="status">正在读取{product.name}的三维配置…</div>
  if ('error' in result) return <div className="viewer-loading" role="alert"><p>{result.error}</p><button className="action dark-outline" onClick={retry}>重试</button></div>
  return <ProductViewer key={product.id+':'+attempt} product={result.adapter} onRetry={retry}/>
}

