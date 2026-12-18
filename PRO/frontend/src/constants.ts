import type { MeetingType } from './types'

export const TYPE_LABELS: Record<MeetingType, string> = {
  automatic: 'Определить автоматически',
  work_planning: 'Рабочая планёрка',
  interview: 'Собеседование',
  universal: 'Универсальная встреча',
}

export const STATUS_LABELS: Record<string, string> = {
  draft: 'Черновик',
  material_uploaded: 'Материал загружен',
  audio_extracted: 'Аудио извлечено',
  transcribing: 'Идёт расшифровка',
  transcription_ready: 'Расшифровка готова',
  analyzing: 'Идёт анализ',
  result_ready: 'Результат готов',
  processing_error: 'Ошибка обработки',
  transcription_error: 'Ошибка расшифровки',
  analysis_error: 'Ошибка анализа',
}

export const ACTION_STATUS_LABELS: Record<string, string> = {
  not_started: 'Не начато',
  in_progress: 'В работе',
  done: 'Выполнено',
  cancelled: 'Отменено',
}
