import { defineConfig } from 'vite'

export default defineConfig({
  base: './',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    rollupOptions: {
      output: { manualChunks: id => id.includes('/node_modules/three/') ? 'three' : undefined },
    },
    chunkSizeWarningLimit: 740,
  },
})
