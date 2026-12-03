import { expect, test } from '@playwright/test'
import process from 'node:process'

const baseURL = process.env.TEST_BASE_URL ?? 'http://127.0.0.1:8080'
test.use({ baseURL, channel: process.env.TEST_BROWSER_CHANNEL })

test('工作台经 Nginx 访问 FastAPI，登录路由可导航和刷新', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  const ready = page.waitForResponse('**/api/v1/health/ready')
  await page.goto('/')
  const response = await ready
  expect(response.status()).toBe(200)
  expect(response.headers()['x-request-id']).toBeTruthy()
  expect(await response.json()).toMatchObject({
    code: 0,
    data: {
      status: 'ready',
      checks: { postgresql: 'available', redis: 'available' },
    },
  })
  await expect(
    page.getByRole('heading', { name: '企业差旅智能平台' }),
  ).toBeVisible()
  await expect(page.getByRole('status')).toHaveText('后端服务就绪')
  await expect(page.getByText('访客')).toBeVisible()
  await expect(page.getByText('DEMO-003')).toBeVisible()
  await page.getByRole('link', { name: '登录入口' }).click()
  await expect(page).toHaveURL(/\/login$/)
  await page.reload()
  await expect(
    page.getByRole('heading', { name: '企业差旅平台登录' }),
  ).toBeVisible()
  await page.getByRole('link', { name: '进入演示工作台' }).click()
  await expect(page).toHaveURL(baseURL + '/')
  await page.reload()
  await expect(page.getByRole('status')).toHaveText('后端服务就绪')
  expect(errors).toEqual([])
})

// 在浏览器网络边界注入响应，验证真实 Axios 拦截器和页面反馈。
// 阶段 2.7 无登录接口，也无需公开故意触发异常的后端路由。
for (const [status, message] of [
  [401, '会话未通过验证，请登录后重试。'],
  [403, '当前账号没有此操作的权限。'],
  [404, '未找到所请求的资源。'],
  [500, '服务暂时不可用，请稍后重试。'],
] as const) {
  test(`Axios 显示 ${status} 安全提示`, async ({ page }) => {
    await page.route('**/api/v1/health/ready', (route) =>
      route.fulfill({ status, json: { message: 'internal-test-detail' } }),
    )
    await page.goto('/')
    await expect(page.getByRole('alert')).toHaveText(message)
    await expect(page.getByText('internal-test-detail')).toHaveCount(0)
  })
}
