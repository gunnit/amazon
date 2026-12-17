import { useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from '@/components/ui/dialog'
import { adsError, type AdsEvent, type AdsPreview } from '@/services/adsAutomation'
import { localDate } from './fields'

export type Confirmation =
  | { type: 'approve'; preview: AdsPreview }
  | { type: 'undo'; event: AdsEvent }
  | { type: 'import'; file: File; refresh: boolean }

const actions = {
  approve: ['Verifica la proposta', 'Approva in prova'],
  undo: ['Annulla operazione', 'Conferma annullamento'],
  import: ['Sostituisci i dati della campagna', 'Conferma importazione'],
}

export function ConfirmationDialog({ confirmation, title, timezone, disabled, error, onClose, onConfirm }: {
  confirmation: Confirmation; title: string; timezone: string; disabled: boolean
  error: unknown; onClose: () => void; onConfirm: () => void
}) {
  const expiry = confirmation.type === 'approve' ? Date.parse(confirmation.preview.expires_at) : Infinity
  const [expired, setExpired] = useState(() => !(expiry > Date.now()))
  useEffect(() => {
    if (!Number.isFinite(expiry)) return
    const timeout = window.setTimeout(() => setExpired(true), Math.max(expiry - Date.now(), 0))
    return () => window.clearTimeout(timeout)
  }, [expiry])
  const fileError = confirmation.type === 'import' &&
    (!confirmation.file.size || confirmation.file.size > 5 * 1024 * 1024)
  const [heading, button] = actions[confirmation.type]
  return (
    <Dialog open onOpenChange={open => { if (!open) onClose() }}>
      <DialogContent className="max-h-[90vh] w-[94vw] grid-cols-1 overflow-y-auto break-words rounded-lg">
        <DialogTitle className="pr-5 leading-snug">{heading}</DialogTitle>
        <DialogDescription>{title} · Nessuna modifica su Amazon.</DialogDescription>
        {confirmation.type === 'approve' && <>
          <p>{confirmation.preview.description}</p>
          <p className="text-sm text-muted-foreground">
            Scadenza {localDate(confirmation.preview.expires_at, timezone)} · {timezone}
          </p>
        </>}
        {confirmation.type === 'undo' && <>
          <p>{confirmation.event.description}</p>
          <p className="text-sm">Ripristina lo stato precedente a questa operazione nella prova.</p>
        </>}
        {confirmation.type === 'import' && <>
          <p>{confirmation.file.name}</p>
          <p className="text-sm">{confirmation.refresh
            ? 'La regola e le offerte di prova restano attive. Puoi aggiornare spesa e storico solo se prodotti, parole chiave, offerte di origine, stato e fuso orario sono invariati.'
            : 'L’importazione sostituisce i dati precedenti e azzera le modifiche simulate alle offerte.'}</p>
        </>}
        {fileError && <p role="alert" className="text-destructive">Seleziona un file non vuoto di massimo 5 MB.</p>}
        {expired && <p role="alert" className="text-destructive">Proposta scaduta. Chiudi e richiedi una nuova anteprima.</p>}
        {!!error && <p role="alert" className="text-destructive">{adsError(error)}</p>}
        <DialogFooter className="gap-2">
          <Button variant="outline" onClick={onClose}>Chiudi</Button>
          <Button disabled={disabled || expired || fileError || !!error}
            onClick={() => expiry > Date.now() ? onConfirm() : setExpired(true)}>{button}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
