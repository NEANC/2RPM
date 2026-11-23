import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// 生产入口与分块全部相对引用，便于离线加载本地 dist。
export default defineConfig({
  base: './',
  plugins: [vue()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
