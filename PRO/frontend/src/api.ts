import type { MeetingDetail, MeetingResult, MeetingSummary, TypeDetection, User } from './types'

export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

function requestError(status: number, data: { detail?: string | Array<{ msg?: string }> } | null) {
  const detail = Array.isArray(data?.detail) ? data.detail.map(item => item.msg).join('. ') : data?.detail
  return new ApiError(detail || 'Не удалось выполнить запрос', status)
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    credentials: 'include',
    ...init,
    headers: init?.body instanceof FormData ? init.headers : { 'Content-Type': 'application/json', ...init?.headers },
  })
  if (response.status === 204) return undefined as T
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw requestError(response.status, data)
  return data as T
}

export type VideoUploadState = { phase: 'uploading'; percent: number | null } | { phase: 'submitting' | 'enqueuing' | 'processing' | 'importing' | 'queued' }
export type VideoProcessingMode = 'disabled' | 'offline' | 'live'
export const publicDemo = import.meta.env.MODE === 'hw7-demo'
export const cloudPreview = publicDemo || import.meta.env.MODE === 'hw7-cloud'
export type DemoAvailability = { limit: number; remaining: number; status: 'available' | 'paused' | 'exhausted' }

export type CloudJob = {
  id: string
  state: 'awaiting_upload' | 'queued' | 'running' | 'done' | 'failed'
  accepted: boolean
  meeting_id: number | null
  error: string | null
  error_status: number | null
  filename: string | null
  title: string | null
  origin: 'local_file' | 'yandex_disk'
  created_at: string
  expires_at: string
}

function cancelCloudUpload(id: string) {
  return request<CloudJob>(`/api/cloud/uploads/${id}/cancel`, { method: 'POST', signal: AbortSignal.timeout(10_000) })
}

async function waitForCloudJob(id: string, signal?: AbortSignal, onState?: (state: VideoUploadState) => void) {
  const deadline = Date.now() + 220_000
  while (Date.now() < deadline) {
    const job = await request<CloudJob>(`/api/cloud/jobs/${id}`, { signal })
    if (job.state === 'failed') throw new ApiError(job.error || 'Не удалось обработать файл', job.error_status || 503)
    if (job.meeting_id) return request<MeetingDetail>(`/api/meetings/${job.meeting_id}`, { signal })
    if (job.state === 'running') onState?.({ phase: job.origin === 'yandex_disk' ? 'importing' : 'processing' })
    else if (job.accepted) onState?.({ phase: 'queued' })
    else onState?.({ phase: 'enqueuing' })
    await new Promise(resolve => setTimeout(resolve, 1600))
  }
  throw new ApiError('Обработка ещё выполняется. Проверьте раздел «Мои встречи»', 408)
}

async function cloudUpload(kind: 'video' | 'audio' | 'document', data: FormData,
                           onState?: (state: VideoUploadState) => void, signal?: AbortSignal) {
  const file = data.get('file')
  if (!(file instanceof File)) throw new ApiError('Выберите файл', 422)
  onState?.({ phase: 'uploading', percent: null })
  const { id, pathname, media_type } = await request<{ id: string; pathname: string; media_type: string }>('/api/cloud/uploads', {
    method: 'POST', signal: publicDemo ? AbortSignal.timeout(20_000) : signal,
    body: JSON.stringify({ name: file.name, size: file.size, kind, title: data.get('title'),
      meeting_date: data.get('meeting_date') || null, selected_type: data.get('selected_type'),
      context_comment: data.get('context_comment') }),
  })
  const deadline = publicDemo ? AbortSignal.timeout(5 * 60_000) : undefined
  const transfer = signal && deadline ? AbortSignal.any([signal, deadline]) : deadline ?? signal
  try {
    const { upload } = await import('@vercel/blob/client')
    transfer?.throwIfAborted()
    await upload(pathname, file, {
      access: 'private', handleUploadUrl: '/api/cloud/blob/upload', clientPayload: JSON.stringify({ id }),
      contentType: media_type, multipart: file.size > 5_000_000, abortSignal: transfer,
      onUploadProgress: ({ percentage }) => onState?.({ phase: 'uploading', percent: Math.floor(percentage) }),
    })
  } catch (error) {
    if (!publicDemo) throw error
    let cancelled: CloudJob
    try {
      cancelled = await cancelCloudUpload(id)
    } catch (cancellation) {
      if (cancellation instanceof ApiError && cancellation.status === 409) {
        if (signal?.aborted) throw cancellation
        return waitForCloudJob(id, signal, onState)
      }
      throw new ApiError('Передача прервалась. Проверьте статус в «Моих встречах» и отмените незавершённую загрузку.', 503)
    }
    const message = signal?.aborted ? cancelled.error : deadline?.aborted
      ? 'Время передачи файла истекло. Попробуйте загрузить его снова.'
      : 'Передача файла прервалась. Попробуйте загрузить его снова.'
    throw new ApiError(message || 'Загрузка завершилась с ошибкой.', cancelled.error_status ?? 503)
  }
  onState?.({ phase: 'enqueuing' })
  return waitForCloudJob(id, signal, onState)
}

async function importVideo(payload: object, signal: AbortSignal, onState?: (state: VideoUploadState) => void) {
  const init = { method: 'POST', body: JSON.stringify(payload), signal }
  if (!cloudPreview) return request<MeetingDetail>('/api/meetings/import-video', init)
  const job = await request<CloudJob>('/api/cloud/import-video', init)
  return waitForCloudJob(job.id, signal, onState)
}

function uploadVideo(data: FormData, onState: (state: VideoUploadState) => void, signal: AbortSignal) {
  return new Promise<MeetingDetail>((resolve, reject) => {
    const request = new XMLHttpRequest()
    const abort = () => request.abort()
    const aborted = () => reject(new DOMException('Загрузка прервана', 'AbortError'))
    if (signal.aborted) { aborted(); return }
    request.open('POST', '/api/meetings/upload-video')
    request.withCredentials = true
    request.responseType = 'json'
    request.upload.onprogress = event => onState({
      phase: 'uploading', percent: event.lengthComputable ? Math.floor(event.loaded / event.total * 100) : null,
    })
    request.upload.onload = () => onState({ phase: 'processing' })
    request.onload = () => {
      if (request.status === 201 && request.response) resolve(request.response as MeetingDetail)
      else reject(requestError(request.status, request.response))
    }
    request.onerror = () => reject(new ApiError('Связь с сервером прервалась. Попробуйте загрузить видео ещё раз', 0))
    request.onabort = aborted
    request.onloadend = () => signal.removeEventListener('abort', abort)
    signal.addEventListener('abort', abort, { once: true })
    onState({ phase: 'uploading', percent: null })
    request.send(data)
  })
}

async function download(url: string): Promise<{ blob: Blob; filename: string }> {
  const response = await fetch(url, { credentials: 'include' })
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    throw new ApiError(data.detail || 'Не удалось подготовить документ', response.status)
  }
  const disposition = response.headers.get('Content-Disposition') || ''
  const utfName = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  const plainName = disposition.match(/filename=([^;]+)/i)?.[1]?.replace(/^"|"$/g, '')
  const filename = utfName ? decodeURIComponent(utfName) : plainName || 'result-vstrechi'
  return { blob: await response.blob(), filename }
}

export const api = {
  demoAvailability: (signal: AbortSignal) => request<DemoAvailability>('/api/demo', { signal }),
  videoProcessingMode: (signal: AbortSignal) => request<{ mode: VideoProcessingMode }>('/api/video/processing-mode', { signal }),
  me: () => request<User>('/api/auth/me'),
  register: (payload: object) => request<User>('/api/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
  login: (payload: object) => request<User>('/api/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  logout: () => request<void>('/api/auth/logout', { method: 'POST' }),
  meetings: (params: URLSearchParams, signal?: AbortSignal) => request<MeetingSummary[]>(`/api/meetings?${params}`, { signal }),
  cloudJobs: (signal?: AbortSignal) => cloudPreview ? request<CloudJob[]>('/api/cloud/jobs', { signal }) : Promise.resolve([]),
  cancelCloudUpload,
  meeting: (id: number | string) => request<MeetingDetail>(`/api/meetings/${id}`),
  createText: (payload: object) => request<MeetingDetail>('/api/meetings', { method: 'POST', body: JSON.stringify(payload) }),
  uploadDocument: (data: FormData) => cloudPreview ? cloudUpload('document', data) : request<MeetingDetail>('/api/meetings/upload', { method: 'POST', body: data }),
  uploadAudio: (data: FormData) => cloudPreview ? cloudUpload('audio', data) : request<MeetingDetail>('/api/meetings/upload-audio', { method: 'POST', body: data }),
  uploadVideo: (data: FormData, onState: (state: VideoUploadState) => void, signal: AbortSignal) =>
    cloudPreview ? cloudUpload('video', data, onState, signal) : uploadVideo(data, onState, signal),
  importVideo,
  retryTranscription: (id: number) => request<MeetingDetail>(`/api/meetings/${id}/transcribe`, { method: 'POST' }),
  updateText: (id: number, payload: object) => request<MeetingDetail>(`/api/meetings/${id}/text`, { method: 'PATCH', body: JSON.stringify(payload) }),
  detectType: (id: number) => request<TypeDetection>(`/api/meetings/${id}/detect-type`, { method: 'POST' }),
  confirmType: (id: number, meeting_type: string) => request<MeetingDetail>(`/api/meetings/${id}/confirm-type`, { method: 'PATCH', body: JSON.stringify({ meeting_type }) }),
  analyze: (id: number, confirmReplace = false) => request<MeetingDetail>(`/api/meetings/${id}/analyze${confirmReplace ? '?confirm_replace=true' : ''}`, { method: 'POST' }),
  saveResult: (id: number, result: MeetingResult) => request<MeetingDetail>(`/api/meetings/${id}/result`, { method: 'PUT', body: JSON.stringify({ result }) }),
  exportMeeting: (id: number, format: 'pdf' | 'docx', includeSource: boolean) => download(`/api/meetings/${id}/export?format=${format}&include_source=${includeSource}`),
}
