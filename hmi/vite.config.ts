import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import type { ProxyOptions } from 'vite'

const BACKEND = 'http://127.0.0.1:8000'

// changeOrigin rewrites Host only; the browser's Origin stays :5173, which the
// backend's demo CSRF gate (Origin host must equal Host) rejects on writes.
// The dev proxy is same-machine plumbing — rewrite Origin to the target too.
// Dev-only: the production SPA is served by FastAPI itself (already same-origin).
const devProxy: ProxyOptions = {
  target: BACKEND,
  changeOrigin: true,
  configure(proxy) {
    proxy.on('proxyReq', (proxyReq) => {
      if (proxyReq.getHeader('origin')) {
        proxyReq.setHeader('origin', BACKEND)
      }
    })
  },
}

// base '/dist/' so the built SPA is served by FastAPI at /dist (the SPA root).
// In dev, proxy API + SSE to the local backend so `npm run dev` works out of the box.
export default defineConfig({
  base: '/dist/',
  plugins: [vue()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': devProxy,
      '/stream': { ...devProxy, ws: false },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 1500,
    rollupOptions: {
      output: {
        // Split heavy vendors out of the entry chunk: echarts (+zrender) only
        // loads with MetricChart; marked/dompurify ride the async MarkdownView
        // chunk. Keeps the initial route paint small on shopfloor tablets.
        manualChunks(id) {
          if (id.includes('node_modules')) {
            if (id.includes('echarts') || id.includes('zrender')) return 'echarts'
            if (id.includes('marked') || id.includes('dompurify')) return 'markdown'
          }
        },
      },
    },
  },
})