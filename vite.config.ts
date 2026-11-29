import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  base: mode === 'production-site' ? '/-EnSound-UP/' : '/EnSound-UP-dev/',
}))
