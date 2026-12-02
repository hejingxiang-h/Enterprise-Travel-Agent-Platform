// 浏览器只接收公开 API 路径，凭据应始终留在服务器端。
interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string
}
