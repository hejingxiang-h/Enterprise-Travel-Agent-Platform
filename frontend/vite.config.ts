import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// Vite 只负责前端开发和打包，当前阶段不配置后端代理。
export default defineConfig({ plugins: [vue()] })
