import type { ReactNode } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ClipboardList, FileDown, Loader2, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import type { TabProps } from '@/components/catalog/types'
import { useTranslation } from '@/i18n'
import { catalogMonitorApi } from '@/services/api'
import type { ChangeRequest } from '@/types'
import { fieldLabel, kindLabel, manualImageRemoval, requestFields, requestStatusLabel } from './changeLabels'
import { saveBlob } from './download'

type Account = TabProps['accounts'][number]
type Result = Awaited<ReturnType<typeof catalogMonitorApi.checkVendorFile>>
type Check = Result['checks'][number]

function instruction(reason: string, it: boolean) {
  switch (reason) {
    case 'sku': return it ? 'Verifica lo SKU univoco della scheda in Vendor Central.' : 'Verify the unique listing SKU in Vendor Central.'
    case 'type': return it ? 'Conferma il tipo di prodotto della scheda.' : 'Confirm the listing product type.'
    case 'parent': return it ? 'Verifica il parent e il suo SKU nella famiglia di varianti.' : 'Verify the parent and its SKU in the variation family.'
    case 'identity': return it ? 'Verifica il codice Vendor e i permessi del marketplace.' : 'Check the Vendor code and marketplace access.'
    case 'conflict': return it ? 'I dati Amazon non coincidono con la richiesta. Ricontrolla la scheda.' : 'Amazon identifiers differ from the request. Review the listing.'
    case 'duplicate': return it ? 'Più richieste approvate per la stessa scheda. Controlla le modifiche insieme.' : 'Several approved requests target this listing. Review their changes together.'
    case 'approval': return it ? 'Serve l’approvazione di un amministratore.' : 'Admin approval is required.'
    case 'manual': return it ? 'Controlla i campi e il marketplace con la lista di verifica.' : 'Review fields and marketplace in the checklist.'
    default: return it ? 'Verifica Amazon non disponibile. Usa la lista di verifica.' : 'Amazon check unavailable. Use the checklist.'
  }
}

function checklist(account: Account, rows: ChangeRequest[], checks: Check[], t: TabProps['t'], it: boolean) {
  const lines = [
    it ? 'Lista di verifica manuale · NON caricare questo documento su Amazon' : 'Manual checklist · DO NOT upload this document to Amazon',
    [account.account_name, account.marketplace_country, rows[0].batch_id].filter(Boolean).join(' · '),
    it ? 'Nessun invio. Conferma account, marketplace, approvazione e valori correnti prima di intervenire.'
      : 'Nothing sent. Confirm account, marketplace, approval and current values before taking action.',
    it ? 'Non usare EAN, ASIN o codici ordine come SKU.' : 'Never substitute an EAN, ASIN or order code for a listing SKU.',
  ]
  for (const row of rows) {
    const check = checks.find(c => c.id === row.id)
    const summary = row.summary ?? {}
    const unknown = it ? 'da verificare' : 'verify manually'
    lines.push('', [row.asin, kindLabel(t, row.kind), requestStatusLabel(t, row.status), row.id].join(' · '))
    if (row.status !== 'approved') lines.push(it ? 'BOZZA · Non applicare senza approvazione.' : 'DRAFT · Do not apply without approval.')
    if (check?.reason && check.reason !== 'approval') lines.push(instruction(check.reason, it))
    if (check?.reason === null) lines.push(it ? 'Inclusa nel file verificato. Evita modifiche duplicate.' : 'Included in the checked file. Avoid duplicate changes.')
    lines.push('[ ] SKU · ' + (check?.sku || unknown), '[ ] ' + (it ? 'Tipo di prodotto' : 'Product type') + ' · ' + (check?.product_type || unknown))
    if (row.kind === 'variation_restore') {
      lines.push((it ? '[ ] ASIN parent · ' : '[ ] Parent ASIN · ') + (summary.parent_asin || unknown), (it ? '[ ] SKU parent · ' : '[ ] Parent SKU · ') + (check?.parent_sku || unknown),
        '[ ] ' + (it ? 'Tema variante' : 'Variation theme') + ' · ' + (summary.variation_theme || unknown))
    }
    for (const edit of requestFields(row)) {
      lines.push('[ ] ' + fieldLabel(t, edit.field), '    ' + (it ? 'Rilevato' : 'Observed') + ' · ' + JSON.stringify(edit.before),
        '    ' + (it ? 'Proposto' : 'Proposed') + ' · ' + JSON.stringify(edit.after))
    }
    for (const path of manualImageRemoval(row)) {
      lines.push('[ ] ' + (it ? 'Rimozione immagine manuale' : 'Manual image removal') + ' · ' + path)
    }
  }
  saveBlob(new Blob([lines.join('\n')], { type: 'text/plain;charset=utf-8' }), 'checklist-' + rows[0].batch_id + '.txt')
}

/** Only an explicit check reads Amazon. A download neither sends a feed nor records an upload. */
export function VendorFileTools({ account, rows, onDownloaded, children }: {
  children: (hints: Record<string, string>) => ReactNode
  account: Account
  rows: ChangeRequest[]
  onDownloaded: (ids: string[]) => void
}) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const batchId = rows[0].batch_id
  const lookup = useMutation({
    mutationFn: () => catalogMonitorApi.checkVendorFile(account.id, batchId),
    retry: false,
  })
  const checks = lookup.data?.checks ?? []
  const feed = lookup.data?.feed
  const included = checks.filter(c => c.reason === null)
  const ready = !!feed?.header?.sellerId && included.length > 0 && feed.messages.length === included.length &&
    included.every((check, index) => rows.some(row => row.id === check.id && row.status === 'approved') &&
      feed.messages[index].sku === check.sku && feed.messages[index].productType === check.product_type)

  const hints: Record<string, string> = {}
  for (const row of rows) {
    const check = checks.find(c => c.id === row.id)
    if (!check) {
      const missing = [
        !row.sku && 'SKU',
        !row.product_type && (it ? 'tipo di prodotto' : 'product type'),
        row.summary?.parent_sku_missing && (it ? 'SKU parent' : 'parent SKU'),
      ].filter(Boolean).join(', ')
      hints[row.id] = (it ? 'Da verificare' : 'Check required') + ' · ' + (missing || (it ? 'scheda Amazon' : 'Amazon listing'))
      continue
    }
    const details = [check.sku && 'SKU ' + check.sku, check.product_type,
      check.parent_sku && (it ? 'SKU parent ' : 'Parent SKU ') + check.parent_sku]
    const result = check.reason || !ready ? instruction(check.reason ?? 'unavailable', it)
      : it ? 'Inclusa nel file' : 'Included in file'
    hints[row.id] = [...details, result].filter(Boolean).join(' · ')
  }

  return <>
  <div className="space-y-2 border-b px-4 py-3 text-sm">
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={lookup.isPending} onClick={() => { onDownloaded([]); lookup.mutate() }}>
        {lookup.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Search className="mr-2 h-4 w-4" />}
        {it ? 'Verifica SKU su Amazon' : 'Check SKUs on Amazon'}
      </Button>
      <Button size="sm" variant="outline" onClick={() => checklist(account, rows, checks, t, it)}>
        <ClipboardList className="mr-2 h-4 w-4" />
        {it ? 'Scarica lista di verifica' : 'Download checklist'}
      </Button>
      {ready && feed && <Button size="sm" onClick={() => {
        saveBlob(new Blob([JSON.stringify(feed, null, 2)], { type: 'application/json' }), 'listings-feed-' + batchId + '.json')
        onDownloaded(included.map(c => c.id))
      }}>
        <FileDown className="mr-2 h-4 w-4" />
        {t('cm.approvals.download')} ({included.length})
      </Button>}
    </div>
    <p className="text-xs text-muted-foreground">
      {it ? 'Verifica in sola lettura per il lotto. Solo le richieste approvate con identificativi verificati entrano nel file. Nessun invio ad Amazon.'
        : 'Read-only batch check. Only approved requests with verified identifiers go into the file. Nothing is submitted to Amazon.'}
    </p>
    {(lookup.isError || (lookup.isSuccess && (!checks.length || (included.length > 0 && !ready)))) &&
      <p role="alert">{instruction('unavailable', it)}</p>}
  </div>
  {children(hints)}
  </>
}
