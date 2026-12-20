import type { Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

// Proxy /api to IPv4 loopback. `fastapi dev` binds 127.0.0.1; "localhost" is often ::1.
// Bind to 0.0.0.0 so phones on Clamor Mesh can reach the portal through the laptop IP.
// Default to port 80 so http://help works without a port, while /api still proxies to FastAPI.
//
// Captive-portal detection: Node 1 resolves help/help.com and known OS probe hosts
// (Android, Windows, iOS/macOS, Firefox, Ubuntu) to the laptop IP. Requests for those
// probe hosts are redirected to http://help/; normal portal requests are untouched.
const captiveProbeHosts = new Set([
  'connectivitycheck.gstatic.com',
  'clients3.google.com',
  'clients4.google.com',
  'www.msftconnecttest.com',
  'ipv6.msftconnecttest.com',
  'www.msftncsi.com',
  'dns.msftncsi.com',
  'captive.apple.com',
  'detectportal.firefox.com',
  'connectivity-check.ubuntu.com',
  'nmcheck.gnome.org',
])

const captiveProbePaths = new Set([
  '/generate_204',
  '/gen_204',
  '/connecttest.txt',
  '/ncsi.txt',
  '/hotspot-detect.html',
  '/library/test/success.html',
  '/success.txt',
  '/canonical.html',
])

const portalHosts = new Set(['help', 'help.com', 'www.help.com'])

function requestHost(hostHeader: string | undefined): string {
  return (hostHeader || '').split(':')[0].toLowerCase()
}

function isCaptiveProbe(hostHeader: string | undefined, url: string | undefined): boolean {
  const host = requestHost(hostHeader)
  if (portalHosts.has(host)) return false
  if (captiveProbeHosts.has(host)) return true
  const path = (url || '').split('?')[0].toLowerCase()
  return captiveProbePaths.has(path)
}

const captivePortalPlugin: Plugin = {
  name: 'clamor-captive-portal',
  configureServer(server) {
    server.middlewares.use((req, res, next) => {
      if (isCaptiveProbe(req.headers.host, req.url)) {
        res.statusCode = 302
        res.setHeader('Location', 'http://help/')
        res.setHeader('Cache-Control', 'no-store')
        res.end()
        return
      }
      next()
    })
  },
  configurePreviewServer(server) {
    server.middlewares.use((req, res, next) => {
      if (isCaptiveProbe(req.headers.host, req.url)) {
        res.statusCode = 302
        res.setHeader('Location', 'http://help/')
        res.setHeader('Cache-Control', 'no-store')
        res.end()
        return
      }
      next()
    })
  },
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = env.VITE_API_PROXY || 'http://127.0.0.1:8000'
  const port = Number(env.PORTAL_PORT || 80)
  const proxy = {
    '/api': { target, changeOrigin: true },
  }
  const allowedHosts = [
    'help',
    'help.com',
    'www.help.com',
    ...captiveProbeHosts,
  ]
  return {
    plugins: [react(), captivePortalPlugin],
    server: { host: '0.0.0.0', port, strictPort: true, allowedHosts, proxy },
    preview: { host: '0.0.0.0', port, strictPort: true, allowedHosts, proxy },
  }
})
