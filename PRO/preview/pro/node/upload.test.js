import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { once } from 'node:events'
import test from 'node:test'
import { createBlobApp } from './index.js'

const id = '68b583a1-4be5-448b-89dd-b8f9bb1d470c'
const pathname = 'hw7-07/in/' + id + '.webm'
const session = 'a'.repeat(64)
const ownerHash = createHash('sha256').update(session).digest('hex')
const env = {
  VERCEL_ENV: 'preview', HW7_PRO_PREVIEW_ENABLED: '1', VERCEL_URL: 'isolated-demo.vercel.app',
}

async function withServer(app, run) {
  const server = app.listen(0, '127.0.0.1')
  await once(server, 'listening')
  try {
    await run((type, cookie, origin) => fetch('http://127.0.0.1:' + server.address().port + '/api/cloud/blob/upload', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(cookie ? { Cookie: 'ai_secretary_session=' + cookie } : {}),
        ...(origin ? { Origin: origin } : {}) },
      body: JSON.stringify({type}),
    }))
  } finally {
    server.close()
  }
}

test('Blob token is scoped to the active owner, path, content type and size', async () => {
  const app = createBlobApp({
    env,
    sqlFactory: () => async (_query, ...values) => values.join('|') === [id, pathname, ownerHash].join('|')
      ? [{expected_size: 1447, media_type: 'video/webm'}] : [],
    handle: async ({onBeforeGenerateToken}) => onBeforeGenerateToken(pathname, JSON.stringify({id})),
  })
  await withServer(app, async (post) => {
    assert.equal((await post('blob.generate-client-token')).status, 400)
    assert.equal((await post('blob.generate-client-token', 'b'.repeat(64))).status, 400)
    const response = await post('blob.generate-client-token', session)
    assert.equal(response.status, 200)
    const token = await response.json()
    assert.deepEqual(token.allowedContentTypes, ['video/webm'])
    assert.equal(token.maximumSizeInBytes, 1447)
    assert.equal(token.callbackUrl, 'https://isolated-demo.vercel.app/api/cloud/blob/upload')
    assert.equal(token.allowOverwrite, false)
  })
})

test('repeated trusted callback retries a failed queue publication and then becomes a no-op', async () => {
  let state = 'awaiting_upload'
  let accepted = false
  let publishes = 0
  const app = createBlobApp({
    env,
    handle: async ({onUploadCompleted}) => {
      await onUploadCompleted({blob: {pathname, contentType: 'video/webm'}, tokenPayload: JSON.stringify({id})})
      return {handled: true}
    },
    sqlFactory: () => async (query) => {
      const statement = query.join('').trim()
      if (statement.startsWith("UPDATE hw7_pro_jobs SET state") && state === 'awaiting_upload') state = 'queued'
      if (statement.startsWith('SELECT')) return [{state, accepted_at: accepted ? 'recorded' : null}]
      if (statement.startsWith('UPDATE hw7_pro_jobs SET accepted_at')) accepted = true
      return []
    },
    send: async () => {
      if (++publishes === 1) throw new Error('simulated queue interruption')
    },
  })
  await withServer(app, async (post) => {
    assert.equal((await post('blob.upload-completed')).status, 503)
    assert.equal((await post('blob.upload-completed')).status, 200)
    state = 'done'
    assert.equal((await post('blob.upload-completed')).status, 200)
    assert.equal(publishes, 2)
  })
})

test('the token endpoint is disabled outside explicitly enabled Preview', async () => {
  const app = createBlobApp({ env: {...env, VERCEL_ENV: 'production'} })
  await withServer(app, async (post) => assert.equal((await post('blob.generate-client-token', session)).status, 404))
})

test('a public upload token is bound to the production origin and issued only once', async () => {
  const host = 'classroom-demo.vercel.app'
  const expiresAt = new Date(Date.now() + 240_000).toISOString()
  let issued = false
  const app = createBlobApp({
    publicDemo: true,
    env: { VERCEL_ENV: 'production', HW7_PUBLIC_DEMO_ENABLED: '1', VERCEL_PROJECT_PRODUCTION_URL: host },
    sqlFactory: () => async (query, ...values) => {
      assert.match(query.join(''), /ON CONFLICT \(job_id\) DO NOTHING/)
      if (issued || values[2] !== ownerHash) return []
      issued = true
      return [{expected_size: 100_000_000, media_type: 'video/webm', expires_at: expiresAt}]
    },
    handle: async ({onBeforeGenerateToken}) => onBeforeGenerateToken(pathname, JSON.stringify({id})),
  })
  await withServer(app, async post => {
    assert.equal((await post('blob.generate-client-token', session, 'https://example.test')).status, 400)
    assert.equal((await post('blob.generate-client-token', 'b'.repeat(64), 'https://' + host)).status, 400)
    const responses = await Promise.all([
      post('blob.generate-client-token', session, 'https://' + host),
      post('blob.generate-client-token', session, 'https://' + host),
    ])
    assert.deepEqual(responses.map(response => response.status).sort(), [200, 400])
    const token = await responses.find(response => response.ok).json()
    assert.equal(token.maximumSizeInBytes, 100_000_000)
    assert.equal(token.callbackUrl, 'https://' + host + '/api/cloud/blob/upload')
    assert.equal(token.validUntil, Date.parse(expiresAt) - 60_000)
  })
})

test('the offline upload accepts only the explicitly enabled preview and owns its callback', async () => {
  const origin = 'https://' + env.VERCEL_URL
  const config = {
    publicDemo: true,
    checkPreview: true,
    env: { ...env, HW7_DEMO_CHECK_ENABLED: '1', VERCEL_PROJECT_PRODUCTION_URL: 'public-demo.vercel.app' },
    sqlFactory: () => async () => [{ expected_size: 1024, media_type: 'video/webm', expires_at: new Date(Date.now() + 720_000) }],
    handle: async ({ onBeforeGenerateToken }) => onBeforeGenerateToken(pathname, JSON.stringify({ id })),
  }
  await withServer(createBlobApp(config), async post => {
    assert.equal((await post('blob.generate-client-token', session, 'https://public-demo.vercel.app')).status, 400)
    const response = await post('blob.generate-client-token', session, origin)
    assert.equal(response.status, 200)
    const { callbackUrl } = await response.json()
    assert.equal(callbackUrl, origin + '/api/cloud/blob/upload')
  })
  await withServer(createBlobApp({ ...config, env: { ...config.env, VERCEL_ENV: 'production' } }), async post => {
    assert.equal((await post('blob.generate-client-token', session, origin)).status, 404)
  })
})

test('signed late callbacks discard a retired private input without publishing', async () => {
  const input = pathname
  let expired = false
  let fail = true
  let discarded = 0
  const app = createBlobApp({
    publicDemo: true,
    env: { VERCEL_ENV: 'production', HW7_PUBLIC_DEMO_ENABLED: '1' },
    handle: async ({onUploadCompleted}) => {
      const validUntil = Date.now() + (expired ? -61_000 : 60_000)
      await onUploadCompleted({blob: {pathname: input, contentType: 'video/webm'}, tokenPayload: JSON.stringify({id, validUntil})})
      return {handled: true}
    },
    sqlFactory: () => async (query, ...values) => values[3] === true && query.join('').includes("job.state IN ('failed', 'done')") ? [{id}] : [],
    discard: async (path) => {
      assert.equal(path, input)
      discarded++
      if (fail) throw new Error('Temporary Blob failure')
    },
    send: async () => assert.fail('cancelled or expired upload must not publish'),
  })
  await withServer(app, async post => {
    assert.equal((await post('blob.upload-completed')).status, 200)
    assert.equal(discarded, 0)
    expired = true
    assert.equal((await post('blob.upload-completed')).status, 503)
    fail = false
    assert.equal((await post('blob.upload-completed')).status, 200)
    assert.equal(discarded, 2)
  })
})
