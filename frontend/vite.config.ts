import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: {
    rollupOptions: {
      // redirect.html is the Microsoft sign-in pop-up's landing page.
      input: { index: 'index.html', redirect: 'redirect.html' },
      output: { manualChunks: { charts: ['echarts'] } },
    },
  },
})
