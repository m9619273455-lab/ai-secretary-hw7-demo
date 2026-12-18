import { upload } from '@vercel/blob/client'
import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import './style.css'

type Scenario = 'normal' | 'retry' | 'long'
type Job = {
  id: string
  state: keyof typeof states
  accepted_at: string | null
  started_at: string | null
  finished_at: string | null
  cleaned_at: string | null
  error_code: string | null
  attempts: number
  mock_transcriptions: number
  mock_summaries: number
  transcript: string | null
  result: Record<string, unknown> | null
}

const states = {
  awaiting_upload: 'Ожидаем подтверждение Blob', enqueue_pending: 'Ожидаем очередь',
  queued: 'В очереди', running: 'Извлекаем звук', retry: 'Ожидаем повторную доставку',
  succeeded: 'Готово', failed: 'Обработка завершилась ошибкой',
}
const errors: Record<string, string> = {
  no_audio: 'В видео нет звуковой дорожки.', no_video: 'В файле нет видеодорожки.',
  unsupported_media: 'FFprobe не распознал видео.', unsupported_container: 'Контейнер не соответствует формату.',
  invalid_duration: 'Длительность должна быть больше нуля и не более пяти минут.',
  size_mismatch: 'Размер объекта отличается от заявленного.',
  controlled_retry: 'Вызван контролируемый сбой перед извлечением.',
  audio_extraction_failed: 'Не удалось извлечь звук.', upload_expired: 'Срок загрузки истёк.',
}
const jobsUrl = '/api/preview/jobs'
const blobUrl = '/api/preview/blob'

async function json<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, { cache: 'no-store', ...options })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  return response.json() as Promise<T>
}

function App() {
  const [id, setId] = useState(() => new URL(location.href).searchParams.get('job'))
  const [job, setJob] = useState<Job | null>(null)
  const [scenario, setScenario] = useState<Scenario>('normal')
  const [file, setFile] = useState<File | null>(null)
  const [working, setWorking] = useState(false)
  const [progress, setProgress] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState(false)

  useEffect(() => {
    if (!id) return
    const abort = new AbortController()
    let next = 0
    async function refresh() {
      try {
        const current = await json<Job>(`${jobsUrl}/${encodeURIComponent(id!)}`, { signal: abort.signal })
        setJob(current)
        setPollError(false)
        if (current.finished_at && current.cleaned_at) return
      } catch {
        if (abort.signal.aborted) return
        setPollError(true)
      }
      next = window.setTimeout(refresh, 2000)
    }
    void refresh()
    return () => { abort.abort(); window.clearTimeout(next) }
  }, [id])

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!file || working) return
    const type = file.name.toLowerCase().endsWith('.mp4') ? 'video/mp4' :
      file.name.toLowerCase().endsWith('.webm') ? 'video/webm' : null
    if (!type || file.size < 1 || file.size > 100_000_000) {
      setError('Выберите MP4 или WebM размером до 100 МБ.')
      return
    }
    setError(''); setWorking(true); setJob(null); setProgress(0)
    try {
      const fresh = await json<{ id: string; pathname: string }>(jobsUrl, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ media_type: type, size: file.size, scenario }),
      })
      const url = new URL(location.href)
      url.searchParams.set('job', fresh.id)
      history.replaceState(null, '', url)
      setId(fresh.id)
      await upload(fresh.pathname, file, {
        access: 'private', contentType: type, multipart: file.size > 4_500_000,
        handleUploadUrl: `${blobUrl}/upload`, clientPayload: JSON.stringify({ id: fresh.id }),
        onUploadProgress: ({ percentage }) => setProgress(Math.round(percentage)),
      })
    } catch {
      setError('Загрузка не подтверждена. Проверьте статус задания.')
    } finally {
      setWorking(false); setProgress(null)
    }
  }

  async function reconcile() {
    setError('')
    try {
      const response = await fetch(`${blobUrl}/reconcile`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }),
      })
      if (!response.ok) throw new Error()
    } catch { setError('Очередь пока недоступна.') }
  }

  return <main>
    <header><span>HW7-02B.3</span><span>MOCK</span></header>
    <h1>Проверка видео</h1>
    <p>Загрузите синтетический MP4 или WebM до 100 МБ и пяти минут.</p>
    <form onSubmit={submit}>
      <label>Видео<input type="file" accept=".mp4,.webm,video/mp4,video/webm" required disabled={working}
        onChange={event => setFile(event.currentTarget.files?.[0] ?? null)} /></label>
      <label>Сценарий<select value={scenario} disabled={working}
        onChange={event => setScenario(event.currentTarget.value as Scenario)}>
        <option value="normal">Обычная обработка</option>
        <option value="retry">Контролируемый сбой и повтор</option>
        <option value="long">Задержка 70 секунд</option>
      </select></label>
      <button disabled={!file || working}>Загрузить в Private Blob</button>
      {progress !== null && <progress value={progress} max="100" aria-label="Ход загрузки" />}
    </form>
    {error && <p role="alert">{error}</p>}
    {id && <section aria-label="Статус задания">
      <h2>{job ? states[job.state] : 'Загружаем статус'}</h2>
      <p><code>{id}</code></p>
      {pollError && <p role="status">Статус временно недоступен. Повторяем запрос.</p>}
      {job?.accepted_at && !job.finished_at && <p role="status">Задание принято очередью. Можно закрыть вкладку.</p>}
      {job?.state === 'enqueue_pending' && <button onClick={reconcile}>Повторить подтверждение очереди</button>}
      {job?.error_code && <p>{errors[job.error_code] ?? 'Обработка временно недоступна или попытки исчерпаны.'}</p>}
      {job?.finished_at && <p>{job.cleaned_at ? 'Входной объект удалён.' : 'Ожидаем удаления входного объекта.'}</p>}
      {job?.result && <>
        <h3>Результат MOCK</h3><p>{job.transcript}</p>
        <p>Попытки: {job.attempts}. Заглушки распознавания и конспекта: {job.mock_transcriptions} и {job.mock_summaries}.</p>
        <pre>{JSON.stringify(job.result, null, 2)}</pre>
      </>}
    </section>}
  </main>
}

createRoot(document.getElementById('root')!).render(<App />)
