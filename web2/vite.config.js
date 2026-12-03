import fs from 'node:fs'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { fileURLToPath, URL } from 'node:url'

/**
 * web2 不提供登录页。开发时优先读取本地预览脚本生成的只读账号，
 * 由前端静默登录；如需指向其他环境，设置 VITE_DEMO_USERNAME / VITE_DEMO_PASSWORD。
 * 生产构建默认不注入任何凭据，避免把本地账号写进产物。
 */
function readDemoCredentials() {
  const username = process.env.VITE_DEMO_USERNAME
  const password = process.env.VITE_DEMO_PASSWORD
  if (username && password) return { username, password }
  try {
    const statePath = fileURLToPath(new URL('../data/local-preview/state.json', import.meta.url))
    const state = JSON.parse(fs.readFileSync(statePath, 'utf8'))
    if (state?.status === 'running' && state.username && state.password) {
      return { username: state.username, password: state.password }
    }
  } catch {
    // 没有本地预览状态时保持未注入
  }
  return null
}

export default defineConfig(({ command }) => {
  const explicitBuildCredentials = Boolean(
    process.env.VITE_DEMO_USERNAME && process.env.VITE_DEMO_PASSWORD
  )
  const demoCredentials = command === 'serve' || explicitBuildCredentials
    ? readDemoCredentials()
    : null

  return {
    plugins: [vue()],
    define: {
      __HSKB_DEMO_CREDENTIALS__: JSON.stringify(demoCredentials)
    },
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url))
      }
    },
    server: {
      host: '0.0.0.0',
      port: 5174,
      strictPort: true,
      proxy: {
        '/api': {
          target: process.env.VITE_API_PROXY_TARGET || 'http://127.0.0.1:8000',
          changeOrigin: true
        }
      }
    },
    preview: {
      port: 4174
    }
  }
})
