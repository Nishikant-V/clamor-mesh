import type { AiResponder } from '../types/incident'

export const AI_RESPONDERS: AiResponder[] = [
  'medical_ems',
  'fire_rescue',
  'law_enforcement',
  'technical_sar',
  'humanitarian_care',
  'coast_guard',
]

export const RESPONDER_SHORT: Record<AiResponder, string> = {
  medical_ems: 'EMS',
  fire_rescue: 'Fire',
  law_enforcement: 'Law',
  technical_sar: 'SAR',
  humanitarian_care: 'Care',
  coast_guard: 'Coast',
}

export const RESPONDER_LABEL: Record<AiResponder, string> = {
  medical_ems: 'Medical / EMS',
  fire_rescue: 'Fire / Rescue',
  law_enforcement: 'Law Enforcement',
  technical_sar: 'Technical SAR',
  humanitarian_care: 'Humanitarian Care',
  coast_guard: 'Coast Guard',
}

/** Theme-aware fill / text pairs for pill badges (tokens live in index.css). */
export const RESPONDER_COLOR: Record<AiResponder, { bg: string; fg: string }> = {
  medical_ems: { bg: 'var(--responder-medical-bg)', fg: 'var(--responder-medical-fg)' },
  fire_rescue: { bg: 'var(--responder-fire-bg)', fg: 'var(--responder-fire-fg)' },
  law_enforcement: { bg: 'var(--responder-law-bg)', fg: 'var(--responder-law-fg)' },
  technical_sar: { bg: 'var(--responder-sar-bg)', fg: 'var(--responder-sar-fg)' },
  humanitarian_care: { bg: 'var(--responder-care-bg)', fg: 'var(--responder-care-fg)' },
  coast_guard: { bg: 'var(--responder-coast-bg)', fg: 'var(--responder-coast-fg)' },
}
