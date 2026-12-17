import path from 'node:path'
import { fileURLToPath } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const __dirname = path.dirname(fileURLToPath(import.meta.url))

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, 'src'),
    },
  },
  base: '/',
  build: {
    outDir: path.resolve(__dirname, '../airtap/ui/dist'),
    emptyOutDir: true,
    rollupOptions: {
      input: {
        desktop: path.resolve(__dirname, 'desktop.html'),
        mobile: path.resolve(__dirname, 'mobile.html'),
      },
    },
  },
})
