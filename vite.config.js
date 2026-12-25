import { defineConfig } from 'vite'
export default defineConfig({
  server: { proxy: { '/v1': process.env.SNIPPETCOMPAT_DEV_API || 'http://127.0.0.1:8765' } },
})
