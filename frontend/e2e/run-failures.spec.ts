import { expect, test } from '@playwright/test'
import { join } from 'node:path'

const thread = '12f4e814-434e-4f59-9bfa-1c3059ce14cf'
const run = 'run_budget_fixture'
const code = 'budget_exhausted:max_llm_tokens'
const message =
  '本次运行的模型请求与上下文保守用量预算已达上限，已停止执行。此前成功读取的数据仍保留，系统不会自动重试。'

test('budget failure remains visible after refresh and in conversation history', async ({
  page,
}, info) => {
  let posts = 0
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (entry) => {
    if (['error', 'warning'].includes(entry.type())) errors.push(entry.text())
  })
  await page.route('**/portal-session', (route) =>
    route.fulfill({ json: { username: 'qa', owner_id: 'budget-qa', role: 'user' } }),
  )
  await page.route('**/api/v1/hermes/**', (route) => {
    const request = route.request(),
      path = new URL(request.url()).pathname
    if (request.method() === 'POST') posts++
    if (path.endsWith('/threads'))
      return route.fulfill({
        status: request.method() === 'POST' ? 201 : 200,
        json:
          request.method() === 'POST'
            ? { thread_id: thread }
            : {
                items: [{ thread_id: thread, title: '预算失败测试', created_at: 1 }],
                next_cursor: null,
              },
      })
    if (path.endsWith('/runs'))
      return route.fulfill({ status: 202, json: { run_id: run, status: 'started' } })
    if (path.endsWith('/messages'))
      return route.fulfill({
        json: {
          items: [
            {
              id: 1,
              request_id: thread,
              run_id: run,
              input: '查询全部509点',
              input_available: true,
              output: '已读取250/509点',
              status: 'failed',
              created_at: 1,
              updated_at: 2,
              last_sequence: 1,
              error_code: code,
              error_message: message,
            },
          ],
          next_cursor: null,
        },
      })
    if (path.endsWith('/events'))
      return route.fulfill({
        contentType: 'text/event-stream',
        body:
          'data: ' +
          JSON.stringify({
            event: 'message.delta',
            run_id: run,
            sequence: 0,
            delta: '已读取250/509点',
          }) +
          '\n\ndata: ' +
          JSON.stringify({
            event: 'run.failed',
            run_id: run,
            sequence: 1,
            error_code: code,
            error_message: message,
          }) +
          '\n\n',
      })
    if (path.endsWith('/' + run)) return route.fulfill({ json: { run_id: run, status: 'running' } })
    return route.fulfill({ json: { items: [], enabled: false } })
  })
  await page.goto('/assistant')
  await page.getByLabel('你的问题').fill('查询全部509点')
  await page.getByRole('button', { name: '发送问题' }).click()
  await expect(page.getByText(message, { exact: false })).toBeVisible()
  await expect(page.getByText(/budget_exhausted:max_llm_tokens/)).toBeVisible()
  const before = posts
  await page.reload()
  await expect(page.getByText(message, { exact: false })).toBeVisible()
  expect(posts).toBe(before)
  await page.goto('/history')
  await page.getByRole('button', { name: /预算失败测试/ }).click()
  await expect(page.getByText(message, { exact: false })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(errors).toEqual([])
  if (process.env.SCAT_VIS_QA_DIR)
    await page.screenshot({
      path: join(process.env.SCAT_VIS_QA_DIR, `run-budget-history-${info.project.name}.png`),
      fullPage: false,
    })
})
