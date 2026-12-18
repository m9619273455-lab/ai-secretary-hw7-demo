import { neon } from '@neondatabase/serverless'
import { del } from '@vercel/blob'
import { handleUpload } from '@vercel/blob/client'
import { QueueClient } from '@vercel/queue'
import express from 'express'

const app = express()
const topic = 'hw7-02b3-preview'
const validId = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

app.disable('x-powered-by')
app.use((_request, response, next) => {
  response.set('Cache-Control', 'no-store')
  if (process.env.VERCEL_ENV !== 'preview' || process.env.HW7_PREVIEW_ENABLED !== '1') {
    response.sendStatus(404)
    return
  }
  next()
})
app.use(express.json({ limit: '16kb' }))

function database() {
  const target = new URL(process.env.HW7_PREVIEW_DATABASE_URL ?? '')
  if (!['postgres:', 'postgresql:'].includes(target.protocol) || !target.hostname.endsWith('.neon.tech') ||
      target.hostname.includes('-pooler.') || target.pathname !== '/hw7_preview') {
    throw new Error('preview_database_unconfigured')
  }
  return neon(target.href)
}

function parseJobId(payload) {
  let id
  try { id = JSON.parse(payload).id } catch { return null }
  return typeof id === 'string' && validId.test(id) ? id : null
}

async function publishPending(sql, id) {
  const [job] = await sql`SELECT state FROM hw7_preview_jobs WHERE id = ${id} AND expires_at > now()`
  if (job?.state !== 'enqueue_pending') return
  const queue = new QueueClient({ region: 'iad1' })
  const receipt = await queue.send(topic, { id, stage: 'extract' }, {
    idempotencyKey: `hw7-02b3-${id}`, retentionSeconds: 1800,
  })
  await sql`
    UPDATE hw7_preview_jobs SET accepted_at = COALESCE(accepted_at, now()),
      message_id = COALESCE(message_id, ${receipt.messageId}),
      state = CASE WHEN state = 'enqueue_pending' THEN 'queued' ELSE state END, updated_at = now()
    WHERE id = ${id} AND state <> 'awaiting_upload'
  `
}

app.get('/api/preview/blob/version', (_request, response) => {
  response.json({ build: 'HW7-02B.3', runtime: 'node', mode: 'MOCK' })
})

app.post('/api/preview/blob/upload', async (request, response) => {
  const event = request.body?.type
  if (!['blob.generate-client-token', 'blob.upload-completed'].includes(event)) {
    response.status(400).json({ error: 'invalid_blob_event' })
    return
  }
  try {
    const result = await handleUpload({
      request,
      body: request.body,
      onBeforeGenerateToken: async (pathname, clientPayload) => {
        const id = parseJobId(clientPayload)
        if (!id) throw new Error('invalid_job')
        const sql = database()
        const [job] = await sql`
          SELECT media_type, expected_size FROM hw7_preview_jobs
          WHERE id = ${id} AND pathname = ${pathname} AND state = 'awaiting_upload'
            AND expires_at > now() + interval '5 minutes'
        `
        if (!job) throw new Error('upload_not_allowed')
        const deployment = process.env.VERCEL_URL ?? ''
        if (!/^[a-z0-9-]+\.vercel\.app$/.test(deployment)) throw new Error('preview_url_unconfigured')
        return {
          allowedContentTypes: [job.media_type], maximumSizeInBytes: job.expected_size,
          validUntil: Date.now() + 300_000, addRandomSuffix: false, allowOverwrite: false,
          callbackUrl: `https://${deployment}/api/preview/blob/upload`,
          tokenPayload: JSON.stringify({ id }),
        }
      },
      onUploadCompleted: async ({ blob, tokenPayload }) => {
        // handleUpload verifies the notification before invoking this function.
        const id = parseJobId(tokenPayload)
        if (!id) throw new Error('invalid_job')
        const sql = database()
        await sql`
          UPDATE hw7_preview_jobs SET state = 'enqueue_pending', updated_at = now()
          WHERE id = ${id} AND pathname = ${blob.pathname} AND media_type = ${blob.contentType}
            AND state = 'awaiting_upload' AND expires_at > now()
        `
        const [job] = await sql`
          SELECT state FROM hw7_preview_jobs WHERE id = ${id} AND pathname = ${blob.pathname}
        `
        if (!job) throw new Error('unexpected_object')
        if (['succeeded', 'failed'].includes(job.state)) await del(blob.pathname)
        else if (job.state === 'enqueue_pending') await publishPending(sql, id)
      },
    })
    response.json(result)
  } catch {
    const code = event === 'blob.upload-completed' ? 503 : 400
    response.status(code).json({ error: 'blob_request_rejected' })
  }
})

app.post('/api/preview/blob/reconcile', async (request, response) => {
  const id = request.body?.id
  if (typeof id !== 'string' || !validId.test(id)) {
    response.status(400).json({ error: 'invalid_job' })
    return
  }
  try {
    // Only a verified callback can establish enqueue_pending.
    await publishPending(database(), id)
    response.sendStatus(204)
  } catch {
    response.status(503).json({ error: 'queue_unavailable' })
  }
})

app.use((_error, _request, response, _next) => {
  response.status(400).json({ error: 'invalid_request' })
})

export default app
