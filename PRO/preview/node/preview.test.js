import assert from 'node:assert/strict'
import { once } from 'node:events'
import test from 'node:test'
import app from './index.js'

test('only opt-in Preview exposes the routes; invalid input never accesses services', async () => {
  process.env.HW7_PREVIEW_ENABLED = '1'
  process.env.VERCEL_ENV = 'production'
  const server = app.listen(0, '127.0.0.1')
  try {
    await once(server, 'listening')
    const base = `http://127.0.0.1:${server.address().port}/api/preview/blob`
    assert.equal((await fetch(`${base}/version`)).status, 404)
    process.env.VERCEL_ENV = 'preview'
    const health = await fetch(`${base}/version`)
    assert.equal((await health.json()).mode, 'MOCK')
    assert.equal(health.headers.get('cache-control'), 'no-store')
    for (const route of ['upload', 'reconcile']) {
      const response = await fetch(`${base}/${route}`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
      })
      assert.equal(response.status, 400)
    }
  } finally {
    server.close()
    delete process.env.HW7_PREVIEW_ENABLED
    delete process.env.VERCEL_ENV
  }
})
