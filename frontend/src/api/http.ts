import axios from 'axios'
import { apiBaseUrl, apiTimeoutMs } from '../config/http'
import { HttpError } from './types/http'

const http = axios.create({ baseURL: apiBaseUrl, timeout: apiTimeoutMs })

// 保留 Axios 对 JSON 和 FormData 的 Content-Type 推断，仅统一期望的响应格式。
http.interceptors.request.use((config) => {
  config.headers.set('Accept', 'application/json')
  return config
})

/** 把传输异常转换为稳定分类，页面可据此决定提示和恢复动作。 */
function normalizeError(error: unknown): HttpError {
  if (axios.isCancel(error)) return new HttpError('cancelled', '请求已取消。')
  if (!axios.isAxiosError(error))
    return new HttpError('unknown', '请求处理失败。')
  const status = error.response?.status
  switch (status) {
    case 401:
      return new HttpError(
        'unauthenticated',
        '会话未通过验证，请登录后重试。',
        status,
      )
    case 403:
      return new HttpError('forbidden', '当前账号没有此操作的权限。', status)
    case 404:
      return new HttpError('not-found', '未找到所请求的资源。', status)
  }
  if (status !== undefined && status >= 500) {
    return new HttpError('server', '服务暂时不可用，请稍后重试。', status)
  }
  if (error.code === 'ECONNABORTED' || error.code === 'ETIMEDOUT') {
    return new HttpError('timeout', '请求超时，请稍后重试。')
  }
  if (error.code === 'ERR_NETWORK' || (error.request && !error.response)) {
    return new HttpError('network', '网络连接失败，请检查连接后重试。')
  }
  return new HttpError('unknown', '请求失败，请检查输入后重试。', status)
}

// 拦截器只处理传输错误，接入真实登录后由会话流程决定是否导航。
http.interceptors.response.use(
  (response) => response,
  (error: unknown) => Promise.reject(normalizeError(error)),
)

export default http
