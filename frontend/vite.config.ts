import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 仅开发服务器使用。浏览器仍按同源 /api 路径访问，不接收服务间地址。
function origin(name: string, fallback: string) {
  const raw = process.env[name] ?? fallback
  try {
    const url = new URL(raw)
    if (/^https?:\/\/[^\s\\/?#@]+\/?$/.test(raw) && url.hostname && url.port !== '0') {
      return url.origin
    }
  } catch {
    // 地址可能包含误填的口令，只报告变量名。
  }
  throw new Error(name + ' 需为 HTTP(S) 服务地址，仅含协议、主机和可选端口')
}

const store = origin('SALEGENT_STORE_URL', 'http://127.0.0.1:18080')
const knowledge = origin('SALEGENT_KNOWLEDGE_URL', 'http://127.0.0.1:18083')
const agent = origin('AGENT_URL', 'http://127.0.0.1:18081')

export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1', port: 5173, strictPort: true,
    proxy: { '/api/admin/knowledge': knowledge, '/api/user/agent/': agent, '/api': store }
  }
})
