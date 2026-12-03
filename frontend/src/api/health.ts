import http from './http'
import type { ReadinessResponse } from './types/http'

/** 通过统一 Axios 入口查询 FastAPI 就绪状态。 */
export async function getReadiness(): Promise<void> {
  const { data } = await http.get<ReadinessResponse>('/v1/health/ready')
  if (data.code !== 0 || data.data?.status !== 'ready') {
    throw new Error('Unexpected readiness response')
  }
}
