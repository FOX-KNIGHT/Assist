import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  server: {
    // BUG-17 fix: no port was configured, so the dev server came up on vite's default 5173 while
    // README, docker-compose and main.py's CORS allowlist all assumed 3000. Every dashboard request
    // was blocked by the browser's CORS preflight before it reached FastAPI. Pinned to 3000 to match
    // the documented port map; main.py now allows both regardless.
    port: 3000,
    strictPort: false,
  },
})
