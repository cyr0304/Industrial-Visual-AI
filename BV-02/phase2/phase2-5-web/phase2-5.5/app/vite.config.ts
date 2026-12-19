import { existsSync } from 'node:fs'
import { posix, resolve } from 'node:path'
import { defineConfig, type Connect } from 'vite'

const assetDirectory = /^\/(?:assets|captions|images|models|posters|videos)(?:\/|$)/

const pageFallback: Connect.NextHandleFunction = (request, _response, next) => {
  const accept = request.headers.accept ?? '*/*'
  if ((request.method === 'GET' || request.method === 'HEAD') &&
      (accept.includes('text/html') || accept.includes('*/*'))) {
    const pathname = request.url?.split('?', 1)[0] ?? '/'
    if (!assetDirectory.test(pathname) && !posix.extname(pathname.replace(/\/+$/, ''))) {
      request.url = '/index.html'
    }
  }
  next()
}

export default defineConfig({
  appType: 'mpa',
  plugins: [{
    name: 'showroom-page-fallback',
    // 静态文件先由 Vite 提供，只有页面地址才回退到展厅入口。
    configureServer: ({middlewares}) => () => middlewares.use(pageFallback),
    configurePreviewServer: ({config, middlewares}) => {
      if (!existsSync(resolve(config.root, config.build.outDir))) {
        throw new Error('找不到生产构建目录。请先运行 npm.cmd run build。')
      }
      return () => middlewares.use(pageFallback)
    },
  }],
})
