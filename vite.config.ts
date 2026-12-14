import { existsSync, readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const base = '/Air-Atlas-RO/'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), {
    name: 'public-observation-snapshot',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'observations.json', source: readFileSync('src/data/observations.json', 'utf8') })
    },
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0]?.endsWith('/observations.json')) {
          response.setHeader('Content-Type', 'application/json')
          response.setHeader('Cache-Control', 'no-store')
          response.end(readFileSync('src/data/observations.json', 'utf8'))
        } else next()
      })
    },
  }, {
    name: 'local-rnmca-preview',
    apply: 'serve',
    configureServer(server) {
      server.middlewares.use((request, response, next) => {
        if (request.url?.split('?')[0] !== `${base}rnmca-preview.json`) return next()
        const file = '.cache/rnmca-preview.json'
        if (!existsSync(file)) {
          response.statusCode = 404
          response.end()
          return
        }
        response.setHeader('Content-Type', 'application/json')
        response.setHeader('Cache-Control', 'no-store')
        response.end(readFileSync(file, 'utf8'))
      })
    },
  }],
  base,
})
