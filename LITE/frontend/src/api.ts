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

export type VideoUploadState = { phase: 'uploading'; percent: number | null } | { phase: 'processing' }
export type VideoProcessingMode = 'disabled' | 'offline' | 'live'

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
  videoProcessingMode: (signal: AbortSignal) => request<{ mode: VideoProcessingMode }>('/api/video/processing-mode', { signal }),
  me: () => request<User>('/api/auth/me'),
  register: (payload: object) => request<User>('/api/auth/register', { method: 'POST', body: JSON.stringify(payload) }),
  login: (payload: object) => request<User>('/api/auth/login', { method: 'POST', body: JSON.stringify(payload) }),
  logout: () => request<void>('/api/auth/logout', { method: 'POST' }),
  meetings: (params: URLSearchParams) => request<MeetingSummary[]>(`/api/meetings?${params}`),
  meeting: (id: number | string) => request<MeetingDetail>(`/api/meetings/${id}`),
  createText: (payload: object) => request<MeetingDetail>('/api/meetings', { method: 'POST', body: JSON.stringify(payload) }),
  uploadDocument: (data: FormData) => request<MeetingDetail>('/api/meetings/upload', { method: 'POST', body: data }),
  uploadAudio: (data: FormData) => request<MeetingDetail>('/api/meetings/upload-audio', { method: 'POST', body: data }),
  uploadVideo,
  retryTranscription: (id: number) => request<MeetingDetail>(`/api/meetings/${id}/transcribe`, { method: 'POST' }),
  updateText: (id: number, payload: object) => request<MeetingDetail>(`/api/meetings/${id}/text`, { method: 'PATCH', body: JSON.stringify(payload) }),
  detectType: (id: number) => request<TypeDetection>(`/api/meetings/${id}/detect-type`, { method: 'POST' }),
  confirmType: (id: number, meeting_type: string) => request<MeetingDetail>(`/api/meetings/${id}/confirm-type`, { method: 'PATCH', body: JSON.stringify({ meeting_type }) }),
  analyze: (id: number, confirmReplace = false) => request<MeetingDetail>(`/api/meetings/${id}/analyze${confirmReplace ? '?confirm_replace=true' : ''}`, { method: 'POST' }),
  saveResult: (id: number, result: MeetingResult) => request<MeetingDetail>(`/api/meetings/${id}/result`, { method: 'PUT', body: JSON.stringify({ result }) }),
  exportMeeting: (id: number, format: 'pdf' | 'docx', includeSource: boolean) => download(`/api/meetings/${id}/export?format=${format}&include_source=${includeSource}`),
}
