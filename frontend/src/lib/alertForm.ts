import type { AlertRule } from '@/types'

export function recipientList(text: string) {
  return [...new Set(text.split(',').map(value => value.trim().toLowerCase()).filter(Boolean))]
}

export function submittedNumber(text: string, fallback: number) {
  return text.trim() === '' ? fallback : Number(text)
}

export function matchesRulePreview(
  saved: AlertRule,
  expected: Pick<AlertRule, 'name' | 'alert_type' | 'conditions' | 'notification_emails'>,
) {
  const actual = recipientList((saved.notification_emails ?? []).join(','))
  const wanted = expected.notification_emails ?? []
  return saved.name === expected.name && saved.alert_type === expected.alert_type
    && actual.length === wanted.length && wanted.every(address => actual.includes(address))
    && Object.entries(expected.conditions).every(([key, value]) =>
      (saved.conditions[key] ?? null) === (value ?? null))
}
