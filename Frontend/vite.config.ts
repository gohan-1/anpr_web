import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // Send /api/* to Django during development, so fetch("/api/...") just works.
    proxy: {
      // ANPR_API lets a test sandbox point the app at another Django (default: the normal one).
      '/api': process.env.ANPR_API ?? 'http://127.0.0.1:8000',
    },
  },
})
