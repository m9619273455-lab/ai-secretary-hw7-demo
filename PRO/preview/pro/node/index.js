import { createHash } from 'node:crypto'
import { neon } from '@neondatabase/serverless'
import { del } from '@vercel/blob'
import { handleUpload } from '@vercel/blob/client'
import { QueueClient } from '@vercel/queue'
import express from 'express'
import { databaseName, demo, demoCheck, prefix, topic } from './preview-profile.js'
const idPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/

function database() {
  const target = new URL(process.env[demo ? 'HW7_DEMO_BLOB_DATABASE_URL' : 'HW7_PREVIEW_DATABASE_URL'] ?? '')
  if (!['postgres:', 'postgresql:'].includes(target.protocol) || !target.hostname.endsWith('.neon.tech') ||
      target.hostname.includes('-pooler.') || target.pathname !== '/' + (demo ? databaseName : 'hw7_preview')) {
    throw new Error('preview_database_unconfigured')
  }
  target.pathname = '/' + databaseName
  return neon(target.href)
}

function sessionHash(request) {
  const match = /(?:^|;\s*)ai_secretary_session=([A-Za-z0-9_-]{64})(?:;|$)/.exec(request.headers.cookie ?? '')
  if (!match) throw new Error('upload_not_allowed')
  return createHash('sha256').update(match[1], 'utf8').digest('hex')
}

function parseId(payload) {
  const { id } = JSON.parse(payload)
  if (typeof id !== 'string' || !idPattern.test(id)) throw new Error('invalid_job')
  return id
}

export function createBlobApp({ sqlFactory = database, handle = handleUpload, env = process.env,
                               publicDemo = demo, checkPreview = demoCheck,
                               discard = (pathname) => del(pathname),
                               send = (id) => new QueueClient({ region: 'iad1' }).send(topic, { id }, {
                                 idempotencyKey: prefix + '-' + id, retentionSeconds: 3600,
                               }) } = {}) {
  const app = express()
  app.disable('x-powered-by')
  app.use((_request, response, next) => {
    response.set('Cache-Control', 'no-store')
    const active = checkPreview
      ? env.VERCEL_ENV === 'preview' && env.HW7_DEMO_CHECK_ENABLED === '1'
      : publicDemo ? env.VERCEL_ENV === 'production' && env.HW7_PUBLIC_DEMO_ENABLED === '1'
      : env.VERCEL_ENV === 'preview' && env.HW7_PRO_PREVIEW_ENABLED === '1'
    if (!active) {
      response.sendStatus(404)
      return
    }
    next()
  })
  app.use(express.json({ limit: '16kb' }))

  app.post('/api/cloud/blob/upload', async (request, response) => {
    const event = request.body?.type
    if (!['blob.generate-client-token', 'blob.upload-completed'].includes(event)) {
      response.status(400).json({ error: 'invalid_blob_event' })
      return
    }
    try {
      const output = await handle({
        request,
        body: request.body,
        onBeforeGenerateToken: async (pathname, payload) => {
          const id = parseId(payload)
          const deployment = (publicDemo && !checkPreview ? env.VERCEL_PROJECT_PRODUCTION_URL : env.VERCEL_URL) ?? ''
          if (publicDemo) {
            if (!deployment || request.headers.origin !== 'https://' + deployment) throw new Error('upload_not_allowed')
          }
          const tokenHash = sessionHash(request)
          const sql = sqlFactory()
          const [job] = publicDemo ? await sql`
            WITH candidate AS (
              SELECT job.id, job.expected_size, job.media_type, job.expires_at FROM hw7_pro_jobs job
              JOIN users ON users.id = job.owner_id AND users.is_active
              JOIN sessions ON sessions.user_id = job.owner_id
              WHERE job.id = ${id} AND job.pathname = ${pathname} AND job.state = 'awaiting_upload'
                AND job.expires_at > now() + interval '5 minutes'
                AND sessions.token_hash = ${tokenHash} AND sessions.is_active AND sessions.expires_at > now()
              FOR UPDATE OF job
            ), grant_row AS (
              INSERT INTO hw7_demo_upload_grants (job_id, expires_at)
              SELECT id, least(expires_at, now() + interval '6 minutes') FROM candidate
              ON CONFLICT (job_id) DO NOTHING RETURNING job_id
            )
            SELECT candidate.expected_size, candidate.media_type,
              least(candidate.expires_at, now() + interval '6 minutes') AS expires_at
            FROM candidate JOIN grant_row ON candidate.id = grant_row.job_id
          ` : await sql`
            SELECT job.expected_size, job.media_type FROM hw7_pro_jobs job
            JOIN users ON users.id = job.owner_id AND users.is_active
            JOIN sessions ON sessions.user_id = job.owner_id
            WHERE job.id = ${id} AND job.pathname = ${pathname} AND job.state = 'awaiting_upload'
              AND job.expires_at > now() + interval '5 minutes'
              AND sessions.token_hash = ${tokenHash} AND sessions.is_active AND sessions.expires_at > now()
          `
          if (!job) throw new Error('upload_not_allowed')
          if (!/^[a-z0-9-]+\.vercel\.app$/.test(deployment)) throw new Error('preview_url_unconfigured')
          const now = Date.now()
          const validUntil = publicDemo ? Math.min(now + 300_000, Date.parse(job.expires_at) - 60_000) : now + 300_000
          if (!Number.isFinite(validUntil) || validUntil <= now) throw new Error('upload_not_allowed')
          return {
            allowedContentTypes: [job.media_type], maximumSizeInBytes: job.expected_size,
            validUntil, addRandomSuffix: false, allowOverwrite: false,
            callbackUrl: 'https://' + deployment + '/api/cloud/blob/upload', tokenPayload: JSON.stringify({ id, validUntil }),
          }
        },
        onUploadCompleted: async ({blob, tokenPayload}) => {
          // The Blob SDK verifies the provider's signature before invoking this callback.
          const id = parseId(tokenPayload)
          const sql = sqlFactory()
          if (publicDemo) {
            await sql`
              UPDATE hw7_pro_jobs SET state = 'queued', expires_at = now() + interval '1 hour'
              WHERE id = ${id} AND pathname = ${blob.pathname} AND media_type = ${blob.contentType}
                AND state = 'awaiting_upload' AND expires_at > now()
            `
            const [claim] = await sql`
              UPDATE hw7_demo_upload_grants SET publish_after = now() + interval '15 seconds'
              WHERE job_id = ${id} AND (publish_after IS NULL OR publish_after <= now())
                AND EXISTS (SELECT 1 FROM hw7_pro_jobs WHERE id = ${id} AND pathname = ${blob.pathname}
                   AND media_type = ${blob.contentType} AND state = 'queued' AND accepted_at IS NULL AND expires_at > now())
              RETURNING job_id
            `
            if (!claim) {
              const [pending] = await sql`
                SELECT id FROM hw7_pro_jobs WHERE id = ${id} AND pathname = ${blob.pathname}
                  AND state = 'queued' AND accepted_at IS NULL AND expires_at > now()
              `
              if (pending) throw new Error('queue_claim_pending')
              const {validUntil} = JSON.parse(tokenPayload)
              // Only use the deadline carried by the authenticated callback. Older tokens used only the job id.
              const tokenExpired = Number.isSafeInteger(validUntil) && Date.now() >= validUntil + 60_000
              const [abandoned] = await sql`
                SELECT job.id FROM hw7_pro_jobs job
                WHERE job.id = ${id} AND job.pathname = ${blob.pathname} AND job.media_type = ${blob.contentType}
                  AND (job.state IN ('failed', 'done') OR
                       (job.state = 'awaiting_upload' AND job.expires_at <= now()))
                  AND (${tokenExpired} OR job.expires_at <= now())
              `
              // The verified callback can outlive the scheduled cleanup.
              if (abandoned && blob.pathname.startsWith(prefix + '/in/' + id + '.')) await discard(blob.pathname)
              return
            }
            try {
              await send(id)
              await sql`UPDATE hw7_pro_jobs SET accepted_at = now() WHERE id = ${id} AND accepted_at IS NULL`
            } catch (error) {
              await sql`UPDATE hw7_demo_upload_grants SET publish_after = NULL WHERE job_id = ${id}`
              throw error
            }
            return
          }
          await sql`
            UPDATE hw7_pro_jobs SET state = 'queued'
            WHERE id = ${id} AND pathname = ${blob.pathname} AND media_type = ${blob.contentType}
              AND state = 'awaiting_upload' AND expires_at > now()
          `
          const [job] = await sql`
            SELECT state, accepted_at FROM hw7_pro_jobs WHERE id = ${id} AND pathname = ${blob.pathname}
          `
          if (job?.state !== 'queued' || job.accepted_at) return
          await send(id)
          await sql`UPDATE hw7_pro_jobs SET accepted_at = now() WHERE id = ${id} AND accepted_at IS NULL`
        },
      })
      response.json(output)
    } catch {
      response.status(event === 'blob.upload-completed' ? 503 : 400).json({ error: 'blob_request_rejected' })
    }
  })
  return app
}

export default createBlobApp()
