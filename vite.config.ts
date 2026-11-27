import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { execSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { hostname } from 'node:os'

// What the status line shows in the desktop app. A snapshot built on a cluster node has no .git,
// so scripts/build-mac.sh passes the commit in.
const commit = () => {
  if (process.env.NEXUS_BUILD_COMMIT) return process.env.NEXUS_BUILD_COMMIT
  try {
    return execSync('git describe --always --dirty --abbrev=7', { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim()
  } catch {
    return 'unknown'
  }
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  define: {
    __BUILD__: JSON.stringify({ commit: commit(), host: hostname().split('.')[0], at: new Date().toISOString() }),
  },
  server: {
    port: 9000,
    ...(process.env.VITE_COORDINATOR_PROXY
      ? {
          proxy: {
            '/v1': { target: process.env.VITE_COORDINATOR_PROXY, changeOrigin: true },
            '/llm': { target: process.env.VITE_COORDINATOR_PROXY, changeOrigin: true },
            '/img': { target: process.env.VITE_COORDINATOR_PROXY, changeOrigin: true },
            '/healthz': { target: process.env.VITE_COORDINATOR_PROXY, changeOrigin: true },
          },
        }
      : {}),
  },
  build: {
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      // desktop-signin.html: the browser half of the desktop app's Google
      // sign-in (see src/desktopSignin.ts). Inert on the hosted site.
      input: {
        main: 'index.html',
        ...(existsSync('desktop-signin.html') ? { 'desktop-signin': 'desktop-signin.html' } : {}),
      },
    },
  }
})
