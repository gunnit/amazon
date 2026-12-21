import { useState } from 'react'
import { Check, Loader2, Send, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { ChangeRequest } from '@/types'
import { ConfirmDialog } from '@/components/catalog/ConfirmDialog'
import type { TabProps } from '@/components/catalog/types'
import { AdminButton } from './AdminButton'
import { willSubmit } from './changeLabels'

interface Props {
  /** The selected requests among the visible ones. */
  chosen: ChangeRequest[]
  pending: { approve: boolean; reject: boolean; submit: boolean }
  busy: boolean
  onApprove: (ids: string[]) => void
  onReject: (ids: string[]) => void
  onSubmit: (ids: string[]) => void
  t: TabProps['t']
}

function Spinner({ on, icon: Icon }: { on: boolean; icon: typeof Check }) {
  return on ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Icon className="mr-2 h-4 w-4" />
}

/** A confirmation covers only the exact IDs eligible when the dialog opens. */
export function ApprovalActions({ chosen, pending, busy, onApprove, onReject, onSubmit, t }: Props) {
  const [confirmIds, setConfirmIds] = useState<string[]>([])
  const ids = chosen.map((r) => r.id)
  const sendable = chosen.filter(willSubmit).map((r) => r.id)
  const ready = confirmIds.filter(id => sendable.includes(id))
  const body = ready.length === 1
    ? t('cm.approvals.confirmBodyOne')
    : t('cm.approvals.confirmBody', { count: ready.length })

  return (
    <div className="sticky top-0 z-10 flex flex-wrap items-center justify-between gap-3 rounded-md border bg-background px-4 py-2">
      <span className="text-sm text-muted-foreground">
        {t('cm.approvals.selected', { count: chosen.length })}
      </span>
      <div className="flex flex-wrap gap-2">
        <AdminButton
          adminOnlyTitle={t('cm.approvals.adminOnly')}
          onClick={() => onApprove(ids)}
          disabled={!chosen.some(r => r.status === 'valid' || r.status === 'file_only') || busy}
        >
          <Spinner on={pending.approve} icon={Check} />
          {t('cm.approvals.approve')}
        </AdminButton>
        <Button variant="outline" onClick={() => onReject(ids)} disabled={chosen.length === 0 || busy}>
          <Spinner on={pending.reject} icon={X} />
          {t('cm.approvals.reject')}
        </Button>
        <AdminButton
          adminOnlyTitle={t('cm.approvals.adminOnly')}
          onClick={() => setConfirmIds(sendable)}
          disabled={sendable.length === 0 || busy}
        >
          <Spinner on={pending.submit} icon={Send} />
          {t('cm.approvals.submit')}
        </AdminButton>
      </div>
      <ConfirmDialog
        open={ready.length > 0}
        onOpenChange={open => { if (!open) setConfirmIds([]) }}
        title={t('cm.approvals.confirmTitle')}
        description={
          <>
            {body}
            {chosen.length > ready.length && (
              <span className="mt-2 block">
                {t('cm.approvals.confirmSkipped', { count: chosen.length - ready.length })}
              </span>
            )}
          </>
        }
        confirmLabel={t('cm.approvals.submit')}
        cancelLabel={t('common.cancel')}
        onConfirm={() => {
          setConfirmIds([])
          if (ready.length && !busy) onSubmit(ready)
        }}
      />
    </div>
  )
}
