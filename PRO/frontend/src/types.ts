export type MeetingType = 'automatic' | 'work_planning' | 'interview' | 'universal'

export interface User {
  id: number
  name: string
  email: string
  created_at: string
}

export interface MeetingSummary {
  id: number
  title: string
  meeting_date: string | null
  original_filename: string | null
  selected_type: MeetingType
  effective_type: Exclude<MeetingType, 'automatic'> | null
  source_type: 'text' | 'document' | 'audio' | 'video'
  source_origin?: 'local_file' | 'yandex_disk' | null
  status: string
  created_at: string
  updated_at: string
  error_message: string | null
}

export interface ActionItem {
  text: string
  assignee: string
  deadline: string
  status: 'not_started' | 'in_progress' | 'done' | 'cancelled'
  source_fragment: string
  needs_review: boolean
}

export interface MeetingResult {
  meeting_type: Exclude<MeetingType, 'automatic'>
  title: string
  meeting_date?: string | null
  participants: string[]
  summary: string
  topics: string[]
  decisions: string[]
  action_items: ActionItem[]
  open_questions: string[]
  next_steps: string[]
  warnings: string[]
  details: Record<string, unknown>
}

export interface MeetingDetail extends MeetingSummary {
  context_comment: string | null
  audio_duration_seconds: number | null
  original_text: string
  edited_text: string
  detected_type: Exclude<MeetingType, 'automatic'> | null
  detection_confidence: 'high' | 'medium' | 'low' | null
  detection_explanation: string | null
  confirmed_type: Exclude<MeetingType, 'automatic'> | null
  result: MeetingResult | null
  initial_result: MeetingResult | null
  result_version: number | null
}

export interface TypeDetection {
  meeting_type: Exclude<MeetingType, 'automatic'>
  confidence: 'high' | 'medium' | 'low'
  explanation: string
  requires_confirmation: boolean
}
