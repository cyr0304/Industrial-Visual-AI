import { chromium } from 'playwright'
import { writeFile } from 'node:fs/promises'
import { baseURL,browserConfig } from './browser.mjs'
const browser=await chromium.launch(browserConfig)
const require=(v,description)=>{if(!v)throw new Error(description)}
try {
  const p=await browser.newPage()
  const routes=['/','/products','/products/concept-a','/products/concept-b','/products/concept-b2','/compare','/media','/about']
  const urls=new Set()
  for(const path of routes){
    await p.goto(baseURL+path)
    await p.locator('h1').first().waitFor()
    for(const url of await p.evaluate(()=>[...document.links,...document.images].map(node=>node.href??node.src))){
      require(new URL(url).origin===new URL(baseURL).origin,url)
      urls.add(url)
    }
  }
  for(const url of urls){
    const u=new URL(url)
    const res=await p.request.head(url)
    require(res.ok(),url+' '+res.status())
    if(u.pathname.endsWith('.webp'))require(res.headers()['content-type']?.includes('image/webp'),url+' 媒体类型错误')
    else require(routes.includes(u.pathname),url+' 页面路由未登记')
  }
  await p.close()
  const touch=await browser.newPage({viewport:{width:390,height:844},isMobile:true,hasTouch:true,deviceScaleFactor:1})
  await touch.goto(baseURL+'/products/concept-b2?qa=1&view=3d#viewer')
  await touch.locator('.stage[data-status=ready]').waitFor()
  const cdp=await touch.context().newCDPSession(touch)
  const box=await touch.locator('canvas').boundingBox()
  require(box,'触屏画布未加载')
  const before=await touch.evaluate(()=>window.bv02ViewerDiagnostics().camera)
  const point={x:Math.round(box.x+box.width*.4),y:Math.round(box.y+box.height*.5)}
  await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[point]})
  for(let i=1;i<=8;i++)await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:point.x+i*7,y:point.y+i*2}]})
  await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]})
  await touch.waitForFunction(prior=>window.bv02ViewerDiagnostics().camera.some((x,i)=>Math.abs(x-prior[i])>.01),before)
  const after=await touch.evaluate(()=>window.bv02ViewerDiagnostics().camera)
  const record={browser:browser.version(),pages:routes.length,linksAndImages:urls.size,results:'通过',touch:{viewport:[390,844],before,after}}
  await writeFile(new URL('../../qa/browser/links-and-touch.json',import.meta.url),JSON.stringify(record,null,2)+'\n')
  console.log(JSON.stringify(record,null,2))
}finally{await browser.close()}

