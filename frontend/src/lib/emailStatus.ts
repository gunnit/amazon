const issueKeys = {
  sender_unverified: 'emailStatus.senderUnverified',
  check_unavailable: 'emailStatus.checkUnavailable',
  credits_exhausted: 'emailStatus.creditsExhausted',
  access_denied: 'emailStatus.accessDenied',
  missing_credentials: 'emailStatus.missingCredentials',
} as const

export type EmailIssue = keyof typeof issueKeys

export function emailIssueDescriptions(
  t: (key: string) => string,
  { email_issue: issue, sender_verified: verified }: {
    email_issue?: EmailIssue | null
    sender_verified?: boolean | null
  },
  detail: string | null,
  missingCredentials: boolean,
): string[] {
  const key = issue && issueKeys[issue]
  const fallback = missingCredentials ? 'missing_credentials'
    : verified === false ? 'sender_unverified' : 'check_unavailable'
  const primary = key ? t(key) : detail?.trim() || t(issueKeys[fallback])
  return issue === 'credits_exhausted' && verified === false
    ? [primary, t(issueKeys.sender_unverified)]
    : [primary]
}
