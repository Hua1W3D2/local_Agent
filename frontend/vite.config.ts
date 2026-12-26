import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: { manualChunks: { 'react-runtime': ['react', 'react-dom'], markdown: ['react-markdown', 'remark-gfm'] } },
    },
  },
  server: {
    port: 5173,
    proxy: Object.fromEntries(
      ['/health', '/sessions', '/runs'].map(path => [path, 'http://127.0.0.1:8000']),
    ),
  },
})
