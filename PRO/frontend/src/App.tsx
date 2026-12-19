import { FormEvent, ReactNode, useEffect, useMemo, useRef, useState } from 'react'
import { Link, Navigate, Route, Routes, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, ApiError, cloudPreview, publicDemo, type CloudJob, type DemoAvailability, type VideoProcessingMode, type VideoUploadState } from './api'
import { ACTION_STATUS_LABELS, STATUS_LABELS, TYPE_LABELS } from './constants'
import type { ActionItem, MeetingDetail, MeetingResult, MeetingSummary, MeetingType, TypeDetection, User } from './types'

function App() {
  const [user, setUser] = useState<User | null>(null)
  const [checking, setChecking] = useState(true)

  useEffect(() => {
    api.me().then(setUser).catch(() => setUser(null)).finally(() => setChecking(false))
  }, [])

  if (checking) return <FullPageLoading label="Проверяем сессию…" />

  const protectedPage = (content: ReactNode) => user ? <AppLayout user={user} setUser={setUser}>{content}</AppLayout> : <Navigate to="/login" replace />

  return (
    <Routes>
      <Route path="/login" element={user ? <Navigate to="/meetings" replace /> : <AuthPage mode="login" onAuth={setUser} />} />
      <Route path="/register" element={user ? <Navigate to="/meetings" replace /> : <AuthPage mode="register" onAuth={setUser} />} />
      <Route path="/meetings" element={protectedPage(<MeetingsPage />)} />
      <Route path="/meetings/new" element={protectedPage(<NewMeetingPage />)} />
      <Route path="/meetings/:id/review" element={protectedPage(<ReviewPage />)} />
      <Route path="/meetings/:id" element={protectedPage(<ResultPage />)} />
      <Route path="/profile" element={protectedPage(<ProfilePage user={user!} />)} />
      <Route path="*" element={<Navigate to={user ? '/meetings' : '/login'} replace />} />
    </Routes>
  )
}

function AuthPage({ mode, onAuth }: { mode: 'login' | 'register'; onAuth: (user: User) => void }) {
  const navigate = useNavigate()
  const [form, setForm] = useState({ name: '', email: '', password: '', password_repeat: '' })
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const register = mode === 'register'

  async function submit(event: FormEvent) {
    event.preventDefault()
    setError('')
    if (register && form.password !== form.password_repeat) {
      setError('Пароли не совпадают')
      return
    }
    setBusy(true)
    try {
      const user = register ? await api.register(form) : await api.login({ email: form.email, password: form.password })
      onAuth(user)
      navigate('/meetings')
    } catch (err) {
      setError(messageOf(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="auth-shell">
      <section className="auth-visual" aria-label="AI-секретарь встреч">
        <Brand light />
        <div className="auth-pitch">
          <span className="eyebrow">Ваш помощник после встреч</span>
          <h1>Меньше записывайте.<br />Больше <em>решайте.</em></h1>
          <p>Превращаем встречи в понятные итоги, поручения и решения — без потери исходных материалов.</p>
        </div>
      </section>
      <section className="auth-form-panel">
        <form className="auth-form" onSubmit={submit} noValidate>
          <span className="eyebrow">{register ? 'Начнём' : 'С возвращением'}</span>
          <h2>{register ? 'Создайте аккаунт' : 'Войдите в аккаунт'}</h2>
          <p>{register ? 'Все ваши встречи будут доступны только вам.' : 'Продолжите работу со своими встречами.'}</p>
          {error && <InlineAlert kind="error">{error}</InlineAlert>}
          {register && <Field label="Имя"><input required autoComplete="name" value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} placeholder="Анна" /></Field>}
          <Field label="Email"><input required type="email" autoComplete="email" value={form.email} onChange={e => setForm({ ...form, email: e.target.value })} placeholder="name@company.ru" /></Field>
          <Field label="Пароль"><input required minLength={8} type="password" autoComplete={register ? 'new-password' : 'current-password'} value={form.password} onChange={e => setForm({ ...form, password: e.target.value })} placeholder="Не менее 8 символов" /></Field>
          {register && <Field label="Повторите пароль"><input required minLength={8} type="password" autoComplete="new-password" value={form.password_repeat} onChange={e => setForm({ ...form, password_repeat: e.target.value })} placeholder="Введите пароль ещё раз" /></Field>}
          <button className="button primary wide" disabled={busy}>{busy ? 'Подождите…' : register ? 'Создать аккаунт' : 'Войти'} <span>→</span></button>
          <p className="auth-switch">{register ? 'Уже есть аккаунт?' : 'Нет аккаунта?'} <Link to={register ? '/login' : '/register'}>{register ? 'Войти' : 'Зарегистрироваться'}</Link></p>
        </form>
      </section>
    </main>
  )
}

function AppLayout({ user, setUser, children }: { user: User; setUser: (user: User | null) => void; children: ReactNode }) {
  const [menuOpen, setMenuOpen] = useState(false)
  const location = useLocation()
  const navigate = useNavigate()
  useEffect(() => setMenuOpen(false), [location.pathname])

  async function logout() {
    await api.logout().catch(() => undefined)
    setUser(null)
    navigate('/login')
  }

  return (
    <div className="app-shell">
      <header className="mobile-header"><button className="icon-button" onClick={() => setMenuOpen(true)} aria-label="Открыть меню">☰</button><Brand /><span className="avatar">{initials(user.name)}</span></header>
      {menuOpen && <button className="drawer-backdrop" onClick={() => setMenuOpen(false)} aria-label="Закрыть меню" />}
      <aside className={`sidebar ${menuOpen ? 'open' : ''}`}>
        <div className="sidebar-top"><Brand /><button className="drawer-close" onClick={() => setMenuOpen(false)} aria-label="Закрыть меню">×</button></div>
        <span className="nav-label">Рабочее пространство</span>
        <nav>
          <NavLink to="/meetings" icon="⌂">Мои встречи</NavLink>
          <NavLink to="/meetings/new" icon="＋">Новая встреча</NavLink>
          <NavLink to="/profile" icon="○">Профиль</NavLink>
        </nav>
        <div className="sidebar-user">
          <span className="avatar">{initials(user.name)}</span>
          <div><strong>{user.name}</strong><small>{user.email}</small></div>
          <button className="icon-button" onClick={logout} title="Выйти" aria-label="Выйти">↪</button>
        </div>
      </aside>
      <main className="workspace">{publicDemo && <DemoNotice />}{children}</main>
    </div>
  )
}

function DemoNotice() {
  const [available, setAvailable] = useState<DemoAvailability | null>(null)
  const location = useLocation()
  useEffect(() => {
    const controller = new AbortController()
    async function refresh() {
      try {
        const state = await api.demoAvailability(controller.signal)
        if (!controller.signal.aborted) setAvailable(state)
      } catch {
        if (!controller.signal.aborted) setAvailable(null)
      }
    }
    void refresh()
    const timer = window.setInterval(() => { if (!document.hidden) void refresh() }, 15_000)
    return () => { controller.abort(); window.clearInterval(timer) }
  }, [location.pathname])
  const blocked = available?.status === 'exhausted'
  return <div className="demo-notice" role="status">
    <strong>{blocked ? 'Лимит демонстрационных обработок исчерпан' : 'Демонстрационная версия'}</strong>
    <div>{blocked
      ? 'Новые AI-обработки недоступны. Ранее созданные встречи доступны в разделе «Мои встречи».'
      : available?.status === 'available'
        ? `Осталось ${available.remaining} из ${available.limit} обработок на всех пользователей.`
        : 'AI-обработка временно недоступна. Ранее созданные встречи доступны.'}</div>
    <small>Материалы, отправленные на AI-анализ, передаются OpenAI. Используйте только учебные записи без конфиденциальных данных.</small>
  </div>
}

const CLOUD_VIDEO_STAGE_LABELS: Partial<Record<string, string>> = {
  transcribing: 'Распознавание речи',
  analyzing: 'AI-анализ',
}

function cloudJobLabel(job: CloudJob) {
  if (job.state === 'awaiting_upload') return 'Ожидаем загрузку файла'
  if (job.state === 'failed') return 'Ошибка'
  if (job.state === 'running') return job.origin === 'yandex_disk' ? 'Получение файла' : 'Подготовка файла'
  return job.accepted ? 'В очереди' : 'Передача в очередь'
}

function MeetingsPage() {
  const [items, setItems] = useState<MeetingSummary[]>([])
  const [jobs, setJobs] = useState<CloudJob[]>([])
  const [query, setQuery] = useState('')
  const [type, setType] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [filtersOpen, setFiltersOpen] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [cancelError, setCancelError] = useState('')
  const [cancelling, setCancelling] = useState<string | null>(null)
  const [refreshVersion, setRefreshVersion] = useState(0)
  const hasFilters = Boolean(query || type || statusFilter)
  const visibleJobs = hasFilters ? [] : jobs
  const refresh = () => setRefreshVersion(version => version + 1)

  async function cancelUpload(job: CloudJob) {
    setCancelling(job.id)
    setCancelError('')
    try { await api.cancelCloudUpload(job.id) }
    catch (error) { setCancelError(messageOf(error)) }
    finally { setCancelling(null); refresh() }
  }

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    setLoading(true); setError('')
    const params = new URLSearchParams()
    if (query) params.set('q', query)
    if (type) params.set('meeting_type', type)
    if (statusFilter) params.set('meeting_status', statusFilter)
    let timer: number
    async function load(background = false) {
      let follow = background
      try {
        const pending = hasFilters ? [] : await api.cloudJobs(signal)
        const meetings = await api.meetings(params, signal)
        if (signal.aborted) return
        setItems(meetings)
        setJobs(pending)
        follow = cloudPreview && (pending.some(job => job.state === 'awaiting_upload' || job.state === 'queued' || job.state === 'running') ||
          meetings.some(item => item.source_type === 'video' && CLOUD_VIDEO_STAGE_LABELS[item.status]))
      } catch (err) {
        if (!signal.aborted && !background) setError(messageOf(err))
      } finally {
        if (!signal.aborted) setLoading(false)
      }
      if (!signal.aborted && follow) timer = window.setTimeout(() => void load(true), 1600)
    }
    timer = window.setTimeout(() => void load(), 180)
    return () => { controller.abort(); window.clearTimeout(timer) }
  }, [query, type, statusFilter, hasFilters, refreshVersion])

  return (
    <Page>
      <PageHeader eyebrow="Обзор" title="Мои встречи" subtitle="Все встречи, решения и поручения — в одном месте." action={<Link className="button primary" to="/meetings/new">＋ Новая встреча</Link>} />
      <section className="content-card meetings-card">
        <div className="list-toolbar">
          <div><h2>Встречи</h2>{!loading && !error && <p>
            {items.length} {plural(items.length, 'встреча', 'встречи', 'встреч')}
            {visibleJobs.length > 0 && ` · ${visibleJobs.length} ${plural(visibleJobs.length, 'задание', 'задания', 'заданий')}`}
          </p>}</div>
          <button className="button secondary mobile-filter" onClick={() => setFiltersOpen(!filtersOpen)}>Фильтры</button>
          <div className={`filters ${filtersOpen ? 'open' : ''}`}>
            <input aria-label="Поиск по встречам" value={query} onChange={e => setQuery(e.target.value)} placeholder="Поиск по названию" />
            <select aria-label="Тип встречи" value={type} onChange={e => setType(e.target.value)}><option value="">Все типы</option><option value="work_planning">Рабочая планёрка</option><option value="interview">Собеседование</option><option value="universal">Универсальная</option></select>
            <select aria-label="Статус встречи" value={statusFilter} onChange={e => setStatusFilter(e.target.value)}><option value="">Все статусы</option>{Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select>
          </div>
        </div>
        {!loading && !error && visibleJobs.length > 0 && <div className="meeting-list" aria-label="Облачные задания">
          {cancelError && <InlineAlert kind="error">{cancelError}</InlineAlert>}
          {visibleJobs.map(job => <div className="meeting-row" key={job.id}>
            <div className="meeting-icon">⇧</div>
            <div className="meeting-main">
              <strong>{job.title || job.filename || 'Импорт видео'}</strong>
              <span>{job.origin === 'yandex_disk' ? 'Яндекс Диск' : 'Файл с компьютера'}</span>
              {job.error && <span>{job.error}</span>}
              {job.state === 'awaiting_upload' && <span>Срок загрузки до {addedDateFormat.format(new Date(job.expires_at))}</span>}
            </div>
            <span>{cloudJobLabel(job)}</span>
            <div className="meeting-added"><span>Добавлено</span><time dateTime={job.created_at}>{addedDateFormat.format(new Date(job.created_at))}</time></div>
            {publicDemo && job.state === 'awaiting_upload' && <button type="button" className="button secondary compact" disabled={cancelling !== null} onClick={() => void cancelUpload(job)}>Отменить загрузку</button>}
          </div>)}
          <button className="button secondary compact" onClick={refresh}>Обновить статус</button>
        </div>}
        {loading && <LoadingBlock label="Загружаем встречи…" />}
        {!loading && error && <StateBlock icon="!" title="Не удалось загрузить встречи" text={error} action={<button className="button secondary" onClick={refresh}>Повторить</button>} />}
        {!loading && !error && items.length === 0 && visibleJobs.length === 0 && (
          hasFilters
            ? <StateBlock icon="✦" title="Подходящих встреч нет" text="Попробуйте изменить параметры поиска." />
            : <StateBlock icon="✦" title="Встреч пока нет" text="Добавьте материалы первой встречи. Результат сохранится в вашем аккаунте." action={<Link className="button primary" to="/meetings/new">Создать встречу</Link>} />
        )}
        {!loading && !error && items.length > 0 && <div className="meeting-list">{items.map(item => <MeetingRow key={item.id} item={item} />)}</div>}
      </section>
    </Page>
  )
}

const addedDateFormat = new Intl.DateTimeFormat('ru-RU', { dateStyle: 'medium', timeStyle: 'short' })

function MeetingRow({ item }: { item: MeetingSummary }) {
  const target = item.status === 'result_ready' ? `/meetings/${item.id}` : `/meetings/${item.id}/review`
  const source = item.source_origin === 'yandex_disk' ? 'Яндекс Диск'
    : item.source_type === 'video' ? item.source_origin === 'local_file' ? 'Видео с компьютера' : 'Видео'
    : { document: 'Документ', audio: 'Аудио', text: 'Вставленный текст' }[item.source_type]
  return <Link className="meeting-row" to={target}>
    <div className="meeting-icon">{item.source_type === 'video' ? '▶' : item.source_type === 'audio' ? '◉' : item.source_type === 'document' ? '▤' : '¶'}</div>
    <div className="meeting-main">
      <strong>{item.title}</strong>
      {item.original_filename && <span className="meeting-filename">{item.original_filename}</span>}
      <span>{source} · {item.meeting_date ? `Дата встречи · ${dateText(item.meeting_date)}` : 'Дата встречи не указана'} · {TYPE_LABELS[item.effective_type || item.selected_type]}</span>
    </div>
    <StatusBadge status={item.status} label={cloudPreview && item.source_type === 'video' ? CLOUD_VIDEO_STAGE_LABELS[item.status] : undefined} />
    <div className="meeting-added">
      <span>Добавлено</span>
      <time dateTime={item.created_at}>{addedDateFormat.format(new Date(item.created_at))}</time>
    </div>
    <span className="arrow">›</span>
  </Link>
}

const SOURCE_TABS = {
  text: 'Вставить текст', document: 'Загрузить документ', audio: 'Загрузить аудио', video: 'Загрузить видео',
}

const VIDEO_MODE_LABELS: Record<VideoProcessingMode, string> = {
  disabled: 'AI отключён. Из видео можно извлечь WAV.',
  offline: 'Офлайн. Расшифровка и конспект создаются тестовой заглушкой.',
  live: 'LIVE. Расшифровка и конспект обрабатываются через OpenAI.',
}

function NewMeetingPage() {
  const navigate = useNavigate()
  const [tab, setTab] = useState<keyof typeof SOURCE_TABS>('text')
  const [form, setForm] = useState({ title: '', meeting_date: '', selected_type: 'automatic' as MeetingType, context_comment: '', text: '' })
  const [file, setFile] = useState<File | null>(null)
  const [videoSource, setVideoSource] = useState<'file' | 'yandex'>('file')
  const [videoLink, setVideoLink] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [videoState, setVideoState] = useState<VideoUploadState | null>(null)
  const [videoMode, setVideoMode] = useState<VideoProcessingMode | 'unknown' | null>(null)
  const videoUpload = useRef<AbortController | null>(null)
  const importFromYandex = tab === 'video' && videoSource === 'yandex'
  useEffect(() => () => videoUpload.current?.abort(), [])
  useEffect(() => {
    if (tab !== 'video') return
    const controller = new AbortController()
    api.videoProcessingMode(controller.signal)
      .then(({ mode }) => { if (!controller.signal.aborted) setVideoMode(mode) })
      .catch(() => { if (!controller.signal.aborted) setVideoMode('unknown') })
    return () => controller.abort()
  }, [tab])

  function selectSource(source: keyof typeof SOURCE_TABS) {
    if (tab === source) return
    setVideoMode(null)
    setTab(source); setFile(null); setError('')
  }

  function selectVideoSource(source: 'file' | 'yandex') {
    if (videoSource === source) return
    setVideoSource(source); setFile(null); setError('')
  }

  async function submit(event: FormEvent) {
    event.preventDefault(); setError('')
    if (busy || videoUpload.current) return
    if (tab === 'text' && form.text.trim().length < 20) { setError('Добавьте не менее 20 символов текста встречи'); return }
    if (tab === 'document' && !file) { setError('Выберите файл TXT, DOCX или PDF'); return }
    if (tab === 'audio' && !file) { setError('Выберите аудиофайл MP3, WAV или M4A'); return }
    if (importFromYandex && !videoLink.trim()) { setError('Вставьте публичную ссылку на видео с Яндекс Диска'); return }
    if (tab === 'video' && !importFromYandex) {
      if (!file || !/\.(mp4|webm)$/i.test(file.name)) { setError('Выберите один файл MP4 или WebM'); return }
      if (!file.size) { setError('Видеофайл пуст'); return }
      if (file.size > 100_000_000) { setError('Видео превышает лимит 100 МБ'); return }
    }
    const controller = tab === 'video' ? new AbortController() : null
    videoUpload.current = controller
    setBusy(true)
    if (controller && !importFromYandex) setVideoState({ phase: 'uploading', percent: null })
    try {
      let meeting: MeetingDetail
      if (tab === 'text') meeting = await api.createText({
        ...form,
        meeting_date: form.meeting_date || null,
        title: form.title.trim() || null,
        context_comment: form.context_comment.trim() || null,
      })
      else if (importFromYandex && controller) {
        setVideoState({ phase: cloudPreview ? 'submitting' : 'importing' })
        meeting = await api.importVideo({
          url: videoLink.trim(), title: form.title, meeting_date: form.meeting_date || null,
          selected_type: form.selected_type, context_comment: form.context_comment,
        }, controller.signal, setVideoState)
      }
      else {
        const data = new FormData(); data.append('file', file!); data.append('title', form.title); data.append('meeting_date', form.meeting_date); data.append('selected_type', form.selected_type); data.append('context_comment', form.context_comment)
        if (controller) meeting = await api.uploadVideo(data, setVideoState, controller.signal)
        else meeting = tab === 'document' ? await api.uploadDocument(data) : await api.uploadAudio(data)
      }
      if (!controller?.signal.aborted) navigate(`/meetings/${meeting.id}/review`)
    } catch (err) {
      if (!controller?.signal.aborted || publicDemo && err instanceof ApiError) {
        const fallback = importFromYandex && err instanceof ApiError && [403, 404, 422, 502, 503, 504].includes(err.status)
        const message = messageOf(err)
        setError(fallback ? `${message.replace(/[.!?]?$/, '.')} Если файл можно скачать вручную, выберите «С компьютера» и загрузите его.` : message)
      }
    } finally {
      videoUpload.current = null
      setVideoState(null); setBusy(false)
    }
  }

  const videoSubtitle = videoMode === null ? 'Проверяем режим обработки видео…'
    : videoMode === 'unknown' ? 'Режим обработки видео не удалось определить.'
    : VIDEO_MODE_LABELS[videoMode] ?? 'Режим обработки видео не удалось определить.'

  return <Page narrow>
    <PageHeader eyebrow="Новая встреча" title="Добавьте материал" subtitle={tab === 'video' ? videoSubtitle : 'Проверьте текст перед запуском AI-анализа.'} />
    <form className="content-card form-card" onSubmit={submit}>
      <section className="form-section"><SectionTitle number="01" title="Основная информация" text="Название и дата помогут быстрее найти встречу." />
        <div className="form-grid"><Field label="Название встречи (необязательно)"><input value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} placeholder="Например, синхронизация продукта" /></Field><Field label="Дата (необязательно)"><input type="date" value={form.meeting_date} onChange={e => setForm({ ...form, meeting_date: e.target.value })} /></Field></div>
        <Field label="Тип встречи"><select value={form.selected_type} onChange={e => setForm({ ...form, selected_type: e.target.value as MeetingType })}>{Object.entries(TYPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
        <Field label="Комментарий с контекстом (необязательно)"><textarea rows={3} maxLength={3000} value={form.context_comment} onChange={e => setForm({ ...form, context_comment: e.target.value })} placeholder="Например: еженедельная встреча продуктовой команды" /><small>{form.context_comment.length} / 3000</small></Field>
      </section>
      <section className="form-section"><SectionTitle number="02" title="Источник" text="Выберите один основной материал встречи." />
        <div className="tabs source-tabs">{(Object.keys(SOURCE_TABS) as Array<keyof typeof SOURCE_TABS>).map(source => <button key={source} type="button" className={tab === source ? 'active' : ''} aria-pressed={tab === source} disabled={busy} onClick={() => selectSource(source)}>{SOURCE_TABS[source]}</button>)}</div>
        {tab === 'text' && <Field label="Текст встречи"><textarea className="material-textarea" rows={12} maxLength={200000} value={form.text} onChange={e => setForm({ ...form, text: e.target.value })} placeholder="Вставьте текст встречи сюда…" /><small>{form.text.length.toLocaleString('ru-RU')} / 200 000 символов</small></Field>}
        {tab === 'document' && <label className="dropzone"><input type="file" accept=".txt,.docx,.pdf" onChange={e => setFile(e.target.files?.[0] || null)} /><span className="drop-icon">⇧</span><strong>{file ? file.name : 'Выберите документ'}</strong><span>TXT, DOCX или PDF с текстовым слоем · до 20 МБ</span></label>}
        {tab === 'audio' && <label className="dropzone"><input type="file" accept=".mp3,.wav,.m4a,audio/mpeg,audio/wav,audio/mp4" onChange={e => setFile(e.target.files?.[0] || null)} /><span className="drop-icon">◉</span><strong>{file ? file.name : 'Выберите аудиозапись'}</strong><span>MP3, WAV или M4A · до 100 МБ · до 90 минут</span>{file && <small>{(file.size / 1024 / 1024).toFixed(1)} МБ</small>}</label>}
        {tab === 'video' && <>
          <div className="tabs" role="group" aria-label="Способ добавления видео">
            <button className={videoSource === 'file' ? 'active' : ''} type="button" aria-pressed={videoSource === 'file'} disabled={busy} onClick={() => selectVideoSource('file')}>С компьютера</button>
            <button className={videoSource === 'yandex' ? 'active' : ''} type="button" aria-pressed={videoSource === 'yandex'} disabled={busy} onClick={() => selectVideoSource('yandex')}>С Яндекс Диска</button>
          </div>
          {importFromYandex ? <Field label="Публичная ссылка Яндекс Диска">
            <input type="url" maxLength={2048} value={videoLink} disabled={busy} onChange={e => { setVideoLink(e.target.value); setError('') }} placeholder="https://disk.yandex.ru/d/…" />
            <small>Ссылка на один скачиваемый файл MP4 или WebM · до 100 МБ · до 5 минут</small>
          </Field> : <label className="dropzone">
            <input type="file" accept=".mp4,.webm,video/mp4,video/webm" aria-label="Выберите видео" disabled={busy} onChange={e => { setFile(e.target.files?.[0] || null); setError('') }} />
            <span className="drop-icon" aria-hidden="true">▶</span><strong>{file ? file.name : 'Выберите видео'}</strong><span>MP4 или WebM · до 100 МБ · до 5 минут</span>
          </label>}
        </>}
      </section>
      {videoState?.phase === 'uploading' && <div className="video-progress">
        <span role="status" id="video-transfer-status">Загружаем видео. Повторная отправка доступна после завершения или отмены.</span>
        <progress aria-label="Загрузка видео" max={100} value={videoState.percent ?? undefined} />
        {videoState.percent !== null && <span>{videoState.percent}%</span>}
        {publicDemo && <button type="button" className="button secondary compact" onClick={() => videoUpload.current?.abort()}>Отменить загрузку</button>}
      </div>}
      {videoState?.phase === 'enqueuing' && <InlineAlert kind="info">Файл передаётся в очередь обработки…</InlineAlert>}
      {videoState?.phase === 'processing' && <InlineAlert kind="info">Проверяем видео и извлекаем аудио…</InlineAlert>}
      {videoState?.phase === 'submitting' && <InlineAlert kind="info">Передаём ссылку в очередь…</InlineAlert>}
      {videoState?.phase === 'importing' && <InlineAlert kind="info">Скачиваем и проверяем видео с Яндекс Диска…</InlineAlert>}
      {videoState?.phase === 'queued' && <InlineAlert kind="info">Задание принято. Можно закрыть вкладку и проверить результат в «Моих встречах».</InlineAlert>}
      {error && <InlineAlert kind="error">{error}</InlineAlert>}
      <div className="form-actions"><Link className="button ghost" to="/meetings">Отмена</Link><button className="button primary" disabled={busy} aria-describedby={videoState?.phase === 'uploading' ? 'video-transfer-status' : undefined}>{videoState?.phase === 'uploading' ? 'Загружаем…' : busy ? 'Обрабатываем…' : importFromYandex ? 'Импортировать видео' : tab === 'video' ? 'Обработать видео' : 'Продолжить'} →</button></div>
    </form>
  </Page>
}

function ReviewPage() {
  const { id = '' } = useParams(); const meetingId = Number(id); const navigate = useNavigate()
  const [meeting, setMeeting] = useState<MeetingDetail | null>(null)
  const [text, setText] = useState(''); const [selectedType, setSelectedType] = useState<MeetingType>('automatic')
  const [detection, setDetection] = useState<TypeDetection | null>(null); const [confirmType, setConfirmType] = useState<Exclude<MeetingType, 'automatic'>>('universal')
  const [busy, setBusy] = useState(''); const [error, setError] = useState('')

  async function load() {
    try {
      const data = await api.meeting(meetingId)
      setMeeting(data); setText(data.edited_text); setSelectedType(data.selected_type)
      if (data.source_type === 'video') return
      if (data.status === 'result_ready') navigate(`/meetings/${meetingId}`, { replace: true })
      else if (data.status === 'analyzing') { setBusy('analyze'); await pollResult() }
      else if (data.source_type === 'audio' && (data.status === 'material_uploaded' || data.status === 'transcribing')) { setBusy('transcribe'); await pollTranscription() }
    } catch (err) { setError(messageOf(err)) }
  }
  useEffect(() => { load() }, [meetingId])

  async function saveText() {
    const data = await api.updateText(meetingId, { text, selected_type: selectedType }); setMeeting(data); return data
  }
  async function pollTranscription() {
    for (let attempt = 0; attempt < 180; attempt++) {
      const current = await api.meeting(meetingId); setMeeting(current); setText(current.edited_text)
      if (current.status === 'transcription_ready') { setBusy(''); return }
      if (current.status === 'processing_error') { setError(current.error_message || 'Ошибка расшифровки'); setBusy(''); return }
      await wait(1000)
    }
    setError('Расшифровка ещё выполняется. Встреча сохранена — откройте её позже.')
    setBusy('')
  }
  async function retryTranscription() {
    setBusy('transcribe'); setError('')
    try { await api.retryTranscription(meetingId); await pollTranscription() } catch (err) { setError(messageOf(err)); setBusy('') }
  }
  async function saveTranscriptionText() {
    setBusy('save'); setError('')
    try { const data = await saveText(); setMeeting(data); setText(data.edited_text) } catch (err) { setError(messageOf(err)) } finally { setBusy('') }
  }
  async function detect() {
    setBusy('detect'); setError('')
    try { await saveText(); const found = await api.detectType(meetingId); setDetection(found); setConfirmType(found.meeting_type); await load() } catch (err) { setError(messageOf(err)) } finally { setBusy('') }
  }
  async function analyze() {
    setBusy('analyze'); setError('')
    try {
      const saved = await saveText()
      if (!publicDemo && saved.selected_type === 'automatic' && !saved.detected_type) { const found = await api.detectType(meetingId); setDetection(found); setConfirmType(found.meeting_type); if (found.requires_confirmation) { setBusy(''); await load(); return } }
      await api.analyze(meetingId); await pollResult()
    } catch (err) { setError(messageOf(err)); setBusy('') }
  }
  async function confirmAndAnalyze() {
    setBusy('analyze'); setError('')
    try { await api.confirmType(meetingId, confirmType); setDetection(null); await api.analyze(meetingId); await pollResult() } catch (err) { setError(messageOf(err)); setBusy('') }
  }
  async function pollResult() {
    for (let attempt = 0; attempt < 180; attempt++) {
      const current = await api.meeting(meetingId); setMeeting(current)
      if (current.status === 'result_ready') { navigate(`/meetings/${meetingId}`); return }
      if (current.status === 'processing_error') { setError(current.error_message || 'Ошибка анализа'); setBusy(''); return }
      await wait(1000)
    }
    try {
      const finalState = await api.meeting(meetingId); setMeeting(finalState)
      if (finalState.status === 'result_ready') { navigate(`/meetings/${meetingId}`); return }
      if (finalState.status === 'processing_error') { setError(finalState.error_message || 'Ошибка анализа'); return }
      setError('Анализ ещё выполняется. Встреча сохранена — откройте её позже.')
    } catch (err) { setError(messageOf(err)) }
    setBusy('')
  }

  if (!meeting && !error) return <LoadingBlock label="Загружаем материал…" />
  if (!meeting) return <StateBlock icon="!" title="Встреча недоступна" text={error} action={<Link className="button secondary" to="/meetings">К списку</Link>} />
  if (meeting.source_type === 'video') return <VideoReview key={meeting.id} initial={meeting} />
  const shownDetection = detection || (meeting.detected_type ? { meeting_type: meeting.detected_type, confidence: meeting.detection_confidence!, explanation: meeting.detection_explanation || '', requires_confirmation: meeting.detection_confidence !== 'high' } : null)
  const displayError = error || (meeting.status === 'processing_error' ? meeting.error_message || 'Ошибка анализа' : '')
  const isAudio = meeting.source_type === 'audio'
  const transcriptionFailed = isAudio && meeting.status === 'processing_error' && !text.trim()
  return <Page narrow>
    <PageHeader eyebrow={meeting.title} title={isAudio ? 'Проверьте расшифровку' : 'Проверьте текст'} subtitle={isAudio ? 'Проверьте расшифрованный материал и подтвердите тип до анализа.' : 'Исправьте извлечённый текст и подтвердите тип до анализа.'} action={<StatusBadge status={meeting.status} />} />
    <section className="content-card review-card">
      <div className="source-info"><span className="meeting-icon">{isAudio ? '◉' : meeting.source_type === 'document' ? '▤' : '¶'}</span><div><strong>{meeting.original_filename || 'Вставленный текст'}</strong><span>{isAudio && meeting.audio_duration_seconds ? `Длительность: ${formatDuration(meeting.audio_duration_seconds)} · ` : ''}Исходный материал сохранён</span></div>{meeting.original_filename && <a className="button secondary compact" href={`/api/meetings/${meeting.id}/source`}>Скачать</a>}</div>
      {isAudio && <AudioPlayer meetingId={meeting.id} duration={meeting.audio_duration_seconds} />}
      <Field label={isAudio ? 'Расшифрованный текст' : 'Текст встречи'}><textarea className="material-textarea" rows={18} maxLength={200000} value={text} onChange={e => setText(e.target.value)} disabled={!!busy || transcriptionFailed} /><small>{text.length.toLocaleString('ru-RU')} / 200 000 символов</small></Field>
      <div className="type-panel"><Field label="Тип встречи"><select value={selectedType} onChange={e => { setSelectedType(e.target.value as MeetingType); setDetection(null) }}>{Object.entries(TYPE_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>{selectedType === 'automatic' && <button className="button secondary" onClick={detect} disabled={!!busy}>{busy === 'detect' ? 'Определяем…' : 'Определить тип'}</button>}</div>
      {shownDetection && <div className={`detection ${shownDetection.confidence}`}><div><span className="eyebrow">AI определил тип</span><h3>{TYPE_LABELS[shownDetection.meeting_type]}</h3><p>{shownDetection.explanation}</p></div><span className="confidence">Уверенность: {confidenceLabel(shownDetection.confidence)}</span></div>}
      {shownDetection?.requires_confirmation && !meeting.confirmed_type && <div className="confirmation"><strong>Подтвердите тип перед анализом</strong><select value={confirmType} onChange={e => setConfirmType(e.target.value as Exclude<MeetingType, 'automatic'>)}><option value="work_planning">Рабочая планёрка</option><option value="interview">Собеседование</option><option value="universal">Универсальная встреча</option></select><button className="button primary" onClick={confirmAndAnalyze} disabled={!!busy}>Подтвердить и начать анализ</button></div>}
      {displayError && <InlineAlert kind="error">{displayError}</InlineAlert>}
      {meeting.status === 'transcribing' && <InlineAlert kind="info">Идёт расшифровка. Страница обновляет состояние автоматически.</InlineAlert>}
      {meeting.status === 'analyzing' && <InlineAlert kind="info">Идёт анализ. Страница обновляет состояние автоматически.</InlineAlert>}
      <div className="form-actions"><Link className="button ghost" to="/meetings/new">Назад</Link>{isAudio && <button type="button" className="button secondary" onClick={saveTranscriptionText} disabled={!!busy || text.trim().length < 20}>{busy === 'save' ? 'Сохраняем…' : 'Сохранить текст'}</button>}<button className="button primary" onClick={transcriptionFailed ? retryTranscription : analyze} disabled={!!busy || (!transcriptionFailed && text.trim().length < 20)}>{busy === 'transcribe' ? 'Идёт расшифровка…' : transcriptionFailed ? 'Повторить расшифровку' : busy === 'analyze' ? 'Идёт анализ…' : 'Начать анализ'} →</button></div>
    </section>
  </Page>
}

function VideoReview({ initial }: { initial: MeetingDetail }) {
  const [meeting, setMeeting] = useState(initial)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmRetry, setConfirmRetry] = useState(false)
  const active = meeting.status === 'transcribing' || meeting.status === 'analyzing'
  const retryTranscription = meeting.status === 'transcription_error' || meeting.status === 'audio_extracted'
  const retryAnalysis = meeting.status === 'analysis_error' || meeting.status === 'transcription_ready'

  useEffect(() => {
    if (!active) return
    let stopped = false
    let timer: number
    async function refresh() {
      try {
        const current = await api.meeting(meeting.id)
        if (!stopped) { setMeeting(current); setError('') }
      } catch (err) {
        if (!stopped) setError(messageOf(err))
      }
      if (!stopped) timer = window.setTimeout(refresh, 1000)
    }
    timer = window.setTimeout(refresh, 1000)
    return () => { stopped = true; window.clearTimeout(timer) }
  }, [active, meeting.id])

  async function retry() {
    setBusy(true); setError('')
    try {
      setMeeting(await (retryTranscription ? api.retryTranscription(meeting.id) : api.analyze(meeting.id, !!meeting.result)))
    } catch (err) { setError(messageOf(err)) } finally { setBusy(false) }
  }

  if (meeting.status === 'result_ready') return <Navigate to={`/meetings/${meeting.id}`} replace />
  const statusLabel = (cloudPreview && CLOUD_VIDEO_STAGE_LABELS[meeting.status]) || STATUS_LABELS[meeting.status] || meeting.status
  return <Page narrow>
    <PageHeader eyebrow={meeting.title} title={statusLabel} subtitle={meeting.original_filename || ''} />
    {active && <InlineAlert kind="info">{meeting.status === 'transcribing' ? 'Аудио извлечено. Идёт расшифровка.' : 'Расшифровка сохранена. Готовим конспект.'}</InlineAlert>}
    {(error || meeting.error_message) && <InlineAlert kind="error">{error || meeting.error_message}</InlineAlert>}
    <VideoAudio meeting={meeting} />
    {meeting.original_text && <details className="content-card source-details" open><summary>Расшифровка</summary><pre>{meeting.original_text}</pre></details>}
    <div className="form-actions">
      <Link className="button ghost" to="/meetings">К списку встреч</Link>
      {retryTranscription && <button className="button primary" disabled={busy} onClick={retry}>{meeting.status === 'audio_extracted' ? 'Расшифровать видео' : 'Повторить расшифровку'}</button>}
      {retryAnalysis && <button className="button primary" disabled={busy} onClick={() => meeting.result ? setConfirmRetry(true) : void retry()}>Повторить анализ</button>}
    </div>
    {confirmRetry && <ConfirmReanalysis onCancel={() => setConfirmRetry(false)} onConfirm={() => { setConfirmRetry(false); void retry() }} />}
  </Page>
}

function ConfirmReanalysis({ onCancel, onConfirm }: { onCancel: () => void; onConfirm: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    dialog.current?.showModal()
  }, [])
  return <dialog ref={dialog} className="export-modal confirm-reanalysis" aria-labelledby="confirm-reanalysis-title" onCancel={onCancel}>
    <h2 id="confirm-reanalysis-title">Повторить анализ?</h2>
    <p>Новый конспект заменит текущий результат вместе с ручными исправлениями. Исходный материал сохранится.</p>
    <div className="modal-actions">
      <button className="button ghost" onClick={onCancel} autoFocus>Отмена</button>
      <button className="button primary" onClick={onConfirm}>Повторить анализ</button>
    </div>
  </dialog>
}

function VideoAudio({ meeting }: { meeting: MeetingDetail }) {
  return <>
    <AudioPlayer meetingId={meeting.id} duration={meeting.audio_duration_seconds} />
    <a className="button secondary compact" href={`/api/meetings/${meeting.id}/source`}>Скачать WAV</a>
  </>
}

function ResultPage() {
  const { id = '' } = useParams(); const meetingId = Number(id); const navigate = useNavigate()
  const [meeting, setMeeting] = useState<MeetingDetail | null>(null); const [draft, setDraft] = useState<MeetingResult | null>(null)
  const [editing, setEditing] = useState(false); const [loading, setLoading] = useState(true); const [busy, setBusy] = useState(false); const [error, setError] = useState('')
  const [exportFormat, setExportFormat] = useState<'pdf' | 'docx' | null>(null); const [includeSource, setIncludeSource] = useState(false)
  const [exportBusy, setExportBusy] = useState(false); const [exportError, setExportError] = useState('')
  const [confirmRetry, setConfirmRetry] = useState(false)
  async function load() { setLoading(true); try { const data = await api.meeting(meetingId); setMeeting(data); setDraft(data.result ? structuredClone(data.result) : null) } catch (err) { setError(messageOf(err)) } finally { setLoading(false) } }
  useEffect(() => { load() }, [meetingId])
  function startEditing() {
    if (!meeting?.result) return
    setDraft({ ...structuredClone(meeting.result), title: meeting.title, meeting_date: meeting.meeting_date })
    setEditing(true)
  }
  async function save() { if (!draft) return; setBusy(true); setError(''); try { const data = await api.saveResult(meetingId, draft); setMeeting(data); setDraft(structuredClone(data.result)); setEditing(false) } catch (err) { setError(messageOf(err)) } finally { setBusy(false) } }
  async function reanalyze() {
    setBusy(true); setError('')
    try { await api.analyze(meetingId, true); navigate(`/meetings/${meetingId}/review`) }
    catch (err) { setError(messageOf(err)); setBusy(false) }
  }
  function openExport(format: 'pdf' | 'docx') { setExportFormat(format); setIncludeSource(false); setExportError('') }
  function closeExport() { if (!exportBusy) { setExportFormat(null); setExportError('') } }
  async function downloadExport() {
    if (!exportFormat) return
    setExportBusy(true); setExportError('')
    try {
      const { blob, filename } = await api.exportMeeting(meetingId, exportFormat, includeSource)
      const url = URL.createObjectURL(blob); const link = document.createElement('a')
      link.href = url; link.download = filename; document.body.appendChild(link); link.click(); link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      setExportFormat(null)
    } catch (err) { setExportError(messageOf(err)) }
    finally { setExportBusy(false) }
  }
  if (loading) return <LoadingBlock label="Загружаем результат…" />
  if (!meeting) return <StateBlock icon="!" title="Встреча недоступна" text={error} action={<Link className="button secondary" to="/meetings">К списку</Link>} />
  if (!draft) return <StateBlock icon="…" title={meeting.status === 'processing_error' ? 'Не удалось выполнить анализ' : 'Результат ещё не готов'} text={meeting.error_message || 'Вернитесь к проверке материала и запустите анализ.'} action={<Link className="button primary" to={`/meetings/${meeting.id}/review`}>Проверить материал</Link>} />
  return <Page>
    <PageHeader eyebrow={`${meeting.meeting_date ? dateText(meeting.meeting_date) + ' · ' : ''}${TYPE_LABELS[draft.meeting_type]}`} title={editing ? 'Редактирование результата' : draft.title} subtitle={`Версия ${meeting.result_version || 1} · ${meeting.original_filename || 'Вставленный текст'}`} action={<div className="header-actions">{editing ? <button className="button ghost" onClick={() => { setDraft(structuredClone(meeting.result)); setEditing(false) }}>Отменить изменения</button> : <><button className="button ghost" onClick={() => setConfirmRetry(true)} disabled={busy}>↻ Повторить анализ</button><button className="button secondary" onClick={startEditing}>✎ Редактировать</button><button className="button secondary" onClick={() => openExport('pdf')}>Экспорт в PDF</button><button className="button primary" onClick={() => openExport('docx')}>Экспорт в DOCX</button></>}</div>} />
    {confirmRetry && <ConfirmReanalysis onCancel={() => setConfirmRetry(false)} onConfirm={() => { setConfirmRetry(false); void reanalyze() }} />}
    {error && <InlineAlert kind="error">{error}</InlineAlert>}
    {editing ? <ResultEditor result={draft} setResult={setDraft} /> : <ResultView result={draft} meeting={meeting} />}
    {editing && <div className="sticky-save"><button className="button ghost" onClick={() => { setDraft(structuredClone(meeting.result)); setEditing(false) }}>Отменить</button><button className="button primary" disabled={busy} onClick={save}>{busy ? 'Сохраняем…' : 'Сохранить изменения'}</button></div>}
    {exportFormat && <div className="modal-backdrop" onMouseDown={closeExport}><section className="export-modal" role="dialog" aria-modal="true" aria-labelledby="export-title" onMouseDown={event => event.stopPropagation()}><span className="eyebrow">Экспорт результата</span><h2 id="export-title">Скачать {exportFormat.toUpperCase()}</h2><p>Документ будет сформирован из текущей сохранённой версии результата.</p><Field label="Формат"><select value={exportFormat} onChange={event => setExportFormat(event.target.value as 'pdf' | 'docx')} disabled={exportBusy}><option value="pdf">PDF — для просмотра и печати</option><option value="docx">DOCX — для редактирования</option></select></Field><label className="export-toggle"><input type="checkbox" checked={includeSource} onChange={event => setIncludeSource(event.target.checked)} disabled={exportBusy} /><span><strong>Добавить исходный текст встречи</strong><small>Будет добавлен с новой страницы. По умолчанию выключено.</small></span></label>{exportError && <InlineAlert kind="error">{exportError}</InlineAlert>}<div className="modal-actions"><button className="button ghost" onClick={closeExport} disabled={exportBusy}>Отмена</button><button className="button primary" onClick={downloadExport} disabled={exportBusy}>{exportBusy ? 'Готовим документ…' : exportError ? 'Повторить' : 'Скачать'}</button></div></section></div>}
  </Page>
}

function ResultView({ result, meeting }: { result: MeetingResult; meeting: MeetingDetail }) {
  const isVideo = meeting.source_type === 'video'
  return <div className="result-layout">
    <div className="result-main">
      {meeting.source_type === 'audio' && <AudioPlayer meetingId={meeting.id} duration={meeting.audio_duration_seconds} />}
      {isVideo && <VideoAudio meeting={meeting} />}
      {result.warnings.length > 0 && <InlineAlert kind="warning">{result.warnings.join(' ')}</InlineAlert>}
      <ResultSection title="Краткое содержание"><p className="summary-text">{result.summary}</p></ResultSection>
      {!isVideo && <ResultList title="Темы встречи" items={result.topics} empty="В материалах встречи темы не выделены" />}
      <ResultList title="Решения" items={result.decisions} empty="В материалах встречи решения не найдены" />
      {!isVideo && <TypeDetails result={result} />}
      <ResultList title="Открытые вопросы" items={result.open_questions} empty="Открытых вопросов не найдено" />
      {!isVideo && <ResultList title="Следующие шаги" items={result.next_steps} empty="Следующие шаги не указаны" />}
      <details className="content-card source-details"><summary>{isVideo ? 'Расшифровка' : 'Исходный текст встречи'}</summary><pre>{meeting.original_text}</pre></details>
    </div>
    <aside className="actions-panel content-card"><div className="section-heading">{isVideo ? <h2>Задачи · {result.action_items.length}</h2> : <><span className="eyebrow">Поручения</span><h2>{result.action_items.length}</h2></>}</div>{result.action_items.length === 0 ? <EmptyInline text={isVideo ? 'В расшифровке задачи не найдены' : 'В материалах встречи поручения не найдены'} /> : <div className="action-cards">{result.action_items.map((item, index) => <article className="action-card" key={index}><StatusPill status={item.status} /><strong>{item.text}</strong><dl><div><dt>Ответственный</dt><dd>{item.assignee || 'Не указан'}</dd></div><div><dt>Срок</dt><dd>{item.deadline || 'Не указан'}</dd></div></dl>{item.needs_review && <span className="review-flag">Требует проверки</span>}{item.source_fragment && <blockquote>«{item.source_fragment}»</blockquote>}</article>)}</div>}</aside>
  </div>
}

function ResultEditor({ result, setResult }: { result: MeetingResult; setResult: (result: MeetingResult) => void }) {
  function patch<K extends keyof MeetingResult>(key: K, value: MeetingResult[K]) { setResult({ ...result, [key]: value }) }
  return <div className="editor-stack">
    <section className="content-card form-card"><div className="form-grid"><Field label="Название"><input value={result.title} onChange={e => patch('title', e.target.value)} /></Field><Field label="Тип встречи"><select value={result.meeting_type} onChange={e => patch('meeting_type', e.target.value as MeetingResult['meeting_type'])}><option value="work_planning">Рабочая планёрка</option><option value="interview">Собеседование</option><option value="universal">Универсальная встреча</option></select></Field></div><Field label="Дата"><input type="date" value={result.meeting_date || ''} onChange={e => patch('meeting_date', e.target.value || null)} /></Field><ListEditor title="Участники" items={result.participants} setItems={items => patch('participants', items)} /><Field label="Краткое содержание"><textarea rows={5} value={result.summary} onChange={e => patch('summary', e.target.value)} /></Field></section>
    <section className="content-card form-card"><ListEditor title="Темы встречи" items={result.topics} setItems={items => patch('topics', items)} /><ListEditor title="Решения" items={result.decisions} setItems={items => patch('decisions', items)} /><ListEditor title="Открытые вопросы" items={result.open_questions} setItems={items => patch('open_questions', items)} /><ListEditor title="Следующие шаги" items={result.next_steps} setItems={items => patch('next_steps', items)} /></section>
    <section className="content-card form-card"><ActionItemsEditor items={result.action_items} setItems={items => patch('action_items', items)} /></section>
    <section className="content-card form-card"><h2>Поля типа встречи</h2><DetailsEditor details={result.details} setDetails={details => patch('details', details)} /></section>
  </div>
}

function ListEditor({ title, items, setItems }: { title: string; items: string[]; setItems: (items: string[]) => void }) {
  return <div className="list-editor"><div className="editor-title"><h3>{title}</h3><button type="button" className="button secondary compact" onClick={() => setItems([...items, ''])}>＋ Добавить</button></div>{items.length === 0 && <EmptyInline text="Пунктов пока нет" />}{items.map((item, index) => <div className="editor-row" key={index}><span>{index + 1}</span><input value={item} onChange={e => setItems(items.map((value, i) => i === index ? e.target.value : value))} /><button type="button" className="delete-button" onClick={() => setItems(items.filter((_, i) => i !== index))} aria-label="Удалить">×</button></div>)}</div>
}

function ActionItemsEditor({ items, setItems }: { items: ActionItem[]; setItems: (items: ActionItem[]) => void }) {
  const empty: ActionItem = { text: '', assignee: 'Не указан', deadline: 'Не указан', status: 'not_started', source_fragment: '', needs_review: false }
  function change(index: number, patch: Partial<ActionItem>) { setItems(items.map((item, i) => i === index ? { ...item, ...patch } : item)) }
  return <div className="list-editor"><div className="editor-title"><div><h2>Поручения</h2><p>Добавляйте, изменяйте и удаляйте пункты.</p></div><button type="button" className="button secondary" onClick={() => setItems([...items, { ...empty }])}>＋ Добавить</button></div>{items.length === 0 && <EmptyInline text="Поручений пока нет" />}{items.map((item, index) => <article className="action-edit-card" key={index}><Field label="Поручение"><input value={item.text} onChange={e => change(index, { text: e.target.value })} /></Field><div className="form-grid three"><Field label="Ответственный"><input value={item.assignee} onChange={e => change(index, { assignee: e.target.value || 'Не указан' })} /></Field><Field label="Срок"><input value={item.deadline} onChange={e => change(index, { deadline: e.target.value || 'Не указан' })} /></Field><Field label="Статус"><select value={item.status} onChange={e => change(index, { status: e.target.value as ActionItem['status'] })}>{Object.entries(ACTION_STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field></div><Field label="Фрагмент источника"><textarea rows={2} value={item.source_fragment} onChange={e => change(index, { source_fragment: e.target.value })} /></Field><label className="checkbox"><input type="checkbox" checked={item.needs_review} onChange={e => change(index, { needs_review: e.target.checked })} /> Требует проверки</label><button type="button" className="delete-link" onClick={() => setItems(items.filter((_, i) => i !== index))}>Удалить поручение</button></article>)}</div>
}

function DetailsEditor({ details, setDetails }: { details: Record<string, unknown>; setDetails: (details: Record<string, unknown>) => void }) {
  const entries = Object.entries(details)
  if (!entries.length) return <EmptyInline text="Дополнительных полей нет" />
  return <div className="details-editor">{entries.map(([key, value]) => <Field key={key} label={detailLabel(key)}><textarea rows={Array.isArray(value) ? 3 : 2} value={Array.isArray(value) ? value.join('\n') : String(value ?? '')} onChange={e => setDetails({ ...details, [key]: Array.isArray(value) ? e.target.value.split('\n').filter(Boolean) : e.target.value })} /></Field>)}</div>
}

function TypeDetails({ result }: { result: MeetingResult }) {
  const entries = Object.entries(result.details).filter(([, value]) => Array.isArray(value) ? value.length : String(value || '').trim())
  if (!entries.length) return null
  return <ResultSection title={result.meeting_type === 'interview' ? 'Данные собеседования' : 'Дополнительные сведения'}><div className="detail-grid">{entries.map(([key, value]) => <div key={key}><h3>{detailLabel(key)}</h3>{Array.isArray(value) ? <ul>{value.map((item, i) => <li key={i}>{String(item)}</li>)}</ul> : <p>{String(value)}</p>}</div>)}</div></ResultSection>
}

function ProfilePage({ user }: { user: User }) {
  return <Page narrow><PageHeader eyebrow="Аккаунт" title="Профиль" subtitle="Данные аккаунта доступны только после входа." /><section className="content-card profile-card"><div className="profile-avatar">{initials(user.name)}</div><dl><div><dt>Имя</dt><dd>{user.name}</dd></div><div><dt>Email</dt><dd>{user.email}</dd></div><div><dt>Дата регистрации</dt><dd>{dateTimeText(user.created_at)}</dd></div></dl><InlineAlert kind="info">Изменение email не входит в первую версию приложения.</InlineAlert></section></Page>
}

function Brand({ light = false }: { light?: boolean }) { return <Link to="/meetings" className={`brand ${light ? 'light' : ''}`}><span className="brand-mark">✦</span><strong>Встреча</strong></Link> }
function NavLink({ to, icon, children }: { to: string; icon: string; children: ReactNode }) { const active = useLocation().pathname === to; return <Link className={active ? 'active' : ''} to={to}><span>{icon}</span>{children}</Link> }
function Page({ children, narrow = false }: { children: ReactNode; narrow?: boolean }) { return <div className={`page ${narrow ? 'narrow' : ''}`}>{children}</div> }
function PageHeader({ eyebrow, title, subtitle, action }: { eyebrow: string; title: string; subtitle: string; action?: ReactNode }) { return <header className="page-header"><div><span className="eyebrow">{eyebrow}</span><h1>{title}</h1><p>{subtitle}</p></div>{action}</header> }
function Field({ label, children }: { label: string; children: ReactNode }) { return <label className="field"><span>{label}</span>{children}</label> }
function SectionTitle({ number, title, text }: { number: string; title: string; text: string }) { return <div className="section-title"><span>{number}</span><div><h2>{title}</h2><p>{text}</p></div></div> }
function StatusBadge({ status, label }: { status: string; label?: string }) { return <span className={`status status-${status}`}>{label || STATUS_LABELS[status] || status}</span> }
function StatusPill({ status }: { status: string }) { return <span className={`status action-${status}`}>{ACTION_STATUS_LABELS[status] || status}</span> }
function InlineAlert({ kind, children }: { kind: 'error' | 'warning' | 'info'; children: ReactNode }) { return <div className={`alert ${kind}`} role={kind === 'error' ? 'alert' : 'status'}><strong>{kind === 'error' ? 'Ошибка' : kind === 'warning' ? 'Обратите внимание' : 'Информация'}</strong><span>{children}</span></div> }
function LoadingBlock({ label }: { label: string }) { return <div className="loading-block"><span className="spinner" />{label}</div> }
function FullPageLoading({ label }: { label: string }) { return <main className="full-loading"><Brand /><LoadingBlock label={label} /></main> }
function StateBlock({ icon, title, text, action }: { icon: string; title: string; text: string; action?: ReactNode }) { return <div className="state-block"><span className="state-icon">{icon}</span><h2>{title}</h2><p>{text}</p>{action}</div> }
function EmptyInline({ text }: { text: string }) { return <div className="empty-inline">{text}</div> }
function ResultSection({ title, children }: { title: string; children: ReactNode }) { return <section className="content-card result-section"><h2>{title}</h2>{children}</section> }
function ResultList({ title, items, empty }: { title: string; items: string[]; empty: string }) { return <ResultSection title={title}>{items.length ? <ul className="result-list">{items.map((item, index) => <li key={index}><span>✓</span>{item}</li>)}</ul> : <EmptyInline text={empty} />}</ResultSection> }
function AudioPlayer({ meetingId, duration }: { meetingId: number; duration: number | null }) { return <div className="audio-player content-card"><span className="meeting-icon">◉</span><div><strong>Аудиозапись встречи</strong><small>{duration ? `Длительность: ${formatDuration(duration)}` : 'Длительность определяется плеером'}</small><audio controls preload="metadata" src={`/api/meetings/${meetingId}/source?inline=true`} /></div></div> }

function messageOf(error: unknown) { return error instanceof ApiError || error instanceof Error ? error.message : 'Произошла неизвестная ошибка' }
function initials(name: string) { return name.split(/\s+/).slice(0, 2).map(part => part[0]?.toUpperCase()).join('') }
function wait(ms: number) { return new Promise(resolve => setTimeout(resolve, ms)) }
function dateText(value: string) { return new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }).format(new Date(`${value}T12:00:00`)) }
function dateTimeText(value: string) { return new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }).format(new Date(value)) }
function formatDuration(value: number) { const minutes = Math.floor(value / 60); const seconds = value % 60; return `${minutes}:${String(seconds).padStart(2, '0')}` }
function plural(value: number, one: string, few: string, many: string) { const mod10 = value % 10, mod100 = value % 100; return mod10 === 1 && mod100 !== 11 ? one : mod10 >= 2 && mod10 <= 4 && !(mod100 >= 12 && mod100 <= 14) ? few : many }
function confidenceLabel(value: string) { return value === 'high' ? 'высокая' : value === 'medium' ? 'средняя' : 'низкая' }
const DETAIL_LABELS: Record<string, string> = { problems_risks: 'Проблемы и риски', next_meeting_mention: 'Следующая встреча', vacancy: 'Вакансия', candidate_name: 'Кандидат', experience: 'Опыт', skills: 'Навыки', evidenced_strengths: 'Подтверждённые сильные стороны', concerns: 'Вопросы и спорные моменты', salary_expectations: 'Зарплатные ожидания', possible_start_date: 'Возможная дата выхода', candidate_questions: 'Вопросы кандидата', agreements: 'Договорённости' }
function detailLabel(key: string) { return DETAIL_LABELS[key] || key.replaceAll('_', ' ') }

export default App
