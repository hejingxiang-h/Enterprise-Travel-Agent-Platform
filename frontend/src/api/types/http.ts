export interface ReadinessResponse {
  code: number
  data: { status: 'ready' }
}

export type HttpErrorKind =
  | 'unauthenticated'
  | 'forbidden'
  | 'not-found'
  | 'server'
  | 'timeout'
  | 'network'
  | 'cancelled'
  | 'unknown'

/** 页面可展示的安全错误；不携带响应正文、请求原文或凭据。 */
export class HttpError extends Error {
  constructor(
    public readonly kind: HttpErrorKind,
    message: string,
    public readonly status?: number,
  ) {
    super(message)
    this.name = 'HttpError'
  }
}
