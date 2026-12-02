// VITE_ 前缀内容会进入浏览器包，仅用于公开配置。
export const apiBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim() || '/api'
export const apiTimeoutMs = 10_000
