import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 后端在 127.0.0.1:8848, dev server 走 proxy, 构建产物落到 console/static 由 FastAPI 托管。
export default defineConfig({
  plugins: [react()],
  base: './',
  // 仓库里同时存在 TS 源与历史生成的同名 .js (Vite 默认优先 .js)。
  // 这里显式优先 TS/TSX，避免改了源码却仍在跑旧 JS。
  resolve: {
    extensions: ['.mjs', '.tsx', '.ts', '.jsx', '.js', '.json'],
  },
  build: {
    outDir: '../console/static',
    emptyOutDir: true,
    sourcemap: false,
    chunkSizeWarningLimit: 600,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules')) {
            if (id.includes('react') || id.includes('react-dom') || id.includes('react-router-dom')) {
              return 'vendor-react'
            }
            // The players import only the decoder for the selected stream format.
            if (id.includes('hls.js')) return 'vendor-hls'
            if (id.includes('mpegts.js')) return 'vendor-mpegts'
            if (id.includes('marked') || id.includes('dompurify')) {
              return 'vendor-markdown'
            }
            if (id.includes('qrcode')) {
              return 'vendor-qrcode'
            }
            return 'vendor-libs'
          }
        },
      },
    },
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8848', changeOrigin: false },
    },
  },
})
