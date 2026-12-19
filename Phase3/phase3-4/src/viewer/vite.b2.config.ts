import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'

const pathFromHere = (path: string) => fileURLToPath(new URL(path, import.meta.url))

export default defineConfig({
  base: '/results-assets/',
  plugins: [{
    name: 'iva-theme-for-workbench',
    generateBundle() {
      this.emitFile({
        type: 'asset',
        fileName: 'assets/iva-theme-v1.css',
        source: readFileSync(pathFromHere('./src/iva-theme.css'), 'utf8'),
      })
      this.emitFile({
        type: 'asset',
        fileName: 'assets/iva-theme-preference-v1.js',
        source: readFileSync(pathFromHere('./src/theme-preference.js'), 'utf8'),
      })
    },
  }],
  resolve: {
    alias: { '@bv02': pathFromHere('../../../../BV-02/phase2/phase2-5-web/phase2-5.5/app') },
    dedupe: ['three'],
  },
  build: {
    outDir: pathFromHere('../../work/results-view'),
    emptyOutDir: true,
    rollupOptions: { input: pathFromHere('./b2-demo/index.html') },
    chunkSizeWarningLimit: 740,
  },
})
