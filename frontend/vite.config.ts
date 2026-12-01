import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const token = process.env.CHIMRAR_API_TOKEN ?? env.CHIMRAR_API_TOKEN
  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      proxy: {
        '/api': {
          target: process.env.CHIMRAR_API_URL ?? env.CHIMRAR_API_URL ?? 'http://127.0.0.1:8000',
          rewrite: (path) => path.replace(/^\/api/, ''),
          configure: (proxy) => {
            proxy.on('proxyReq', (request) => {
              request.removeHeader('authorization')
              if (token) request.setHeader('Authorization', `Bearer ${token}`)
            })
          },
        },
      },
    },
  }
})
