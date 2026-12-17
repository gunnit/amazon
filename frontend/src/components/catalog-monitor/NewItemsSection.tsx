import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Download, Loader2, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import api, { catalogMonitorApi } from '@/services/api'
import { useTranslation } from '@/i18n'
import { apiErrorDetail } from '@/lib/apiError'
import type { BulkUploadResponse } from '@/types'
import type { TabProps } from '@/components/catalog/types'
import { saveBlob } from './download'
import { FilePicker } from './FilePicker'
import { UploadResult } from './UploadResult'

interface Props extends Pick<TabProps, 'accountId' | 't' | 'toast'> {
  onOpenApprovals: (batchId?: string | null) => void
}

/** New items: a template per product type with its required attributes, then an upload to approve. */
export function NewItemsSection({ accountId, t, toast, onOpenApprovals }: Props) {
  const queryClient = useQueryClient()
  const it = useTranslation().language === 'it'
  const [query, setQuery] = useState('')
  const [term, setTerm] = useState('')
  const [selected, setSelected] = useState('')
  const [file, setFile] = useState<File | null>(null)
  const [result, setResult] = useState<BulkUploadResponse | null>(null)
  const search = useQuery({
    queryKey: ['catalog-monitor', 'product-types', accountId, term],
    queryFn: async () => (await api.get<Array<{ code: string; label: string }>>('/catalog-monitor/new-items/product-types', {
      params: { account_id: accountId, query: term },
    })).data,
    enabled: Boolean(accountId && term),
    retry: false,
  })
  const matches = term && search.data ? search.data : []
  const direct = /^[A-Z0-9_]{2,100}$/.test(query.trim()) && query.trim() !== 'PASTA' ? query.trim() : ''
  const type = matches.find(item => item.code === selected)?.code || matches[0]?.code || direct
  const findTypes = () => {
    if (query.trim().length < 2 || !accountId) return
    if (term === query.trim()) void search.refetch()
    else setTerm(query.trim())
  }

  useEffect(() => {
    setFile(null)
    setResult(null)
    setTerm('')
    setQuery('')
    setSelected('')
  }, [accountId])

  const template = useMutation({
    mutationFn: (pt: string) => catalogMonitorApi.newItemsTemplate(accountId, pt),
    onSuccess: (blob, pt) => saveBlob(blob, `nuovi-articoli-${pt}.xlsx`),
    onError: (error) =>
      toast({
        title: t('cm.newItems.templateError'),
        description: apiErrorDetail(error, t),
        variant: 'destructive',
      }),
  })

  const upload = useMutation({
    mutationFn: (f: File) => catalogMonitorApi.uploadNewItems(accountId, f),
    onSuccess: (res) => {
      setResult(res)
      void queryClient.invalidateQueries({ queryKey: ['catalog-monitor', 'changes'] })
    },
    onError: (error) =>
      toast({
        title: t('cm.newItems.uploadError'),
        description: apiErrorDetail(error, t),
        variant: 'destructive',
      }),
  })

  return (
    <section className="space-y-4 border-t pt-6">
      <div>
        <h3 className="font-medium">{t('cm.newItems.title')}</h3>
        <p className="text-sm text-muted-foreground">{t('cm.newItems.description')}</p>
      </div>
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[240px] space-y-1">
          <Label htmlFor="cm-new-items-type">{t('cm.newItems.productType')}</Label>
          <Input
            id="cm-new-items-type"
            value={query}
            maxLength={120}
            placeholder={it ? 'Es. pasta senza glutine o codice Amazon' : 'Product name or Amazon code'}
            onChange={(e) => {
              setQuery(e.target.value)
              setSelected('')
              setTerm('')
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') { e.preventDefault(); findTypes() }
            }}
          />
        </div>
        <Button variant="outline" onClick={findTypes} disabled={!accountId || query.trim().length < 2 || search.isFetching}>
          {search.isFetching ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Search className="mr-2 h-4 w-4" />}
          {it ? 'Cerca su Amazon' : 'Search Amazon'}
        </Button>
        {matches.length > 0 && (
          <label className="grid gap-1 text-sm">
            {it ? 'Tipo nel marketplace selezionato' : 'Product type in selected marketplace'}
            <select className="h-10 max-w-full rounded-md border bg-background px-2" value={type} onChange={(e) => setSelected(e.target.value)}>
              {matches.map(item => <option key={item.code} value={item.code}>{item.label} · {item.code}</option>)}
            </select>
          </label>
        )}
        <Button
          variant="outline"
          onClick={() => template.mutate(type)}
          disabled={!accountId || !type || template.isPending || search.isFetching}
        >
          {template.isPending ? (
            <Loader2 className="mr-2 h-4 w-4 animate-spin" />
          ) : (
            <Download className="mr-2 h-4 w-4" />
          )}
          {t('cm.newItems.template')}
        </Button>
      </div>
      {term && search.isError && <p role="alert" className="text-sm text-destructive">
        {apiErrorDetail(search.error, t) ?? (it ? 'Ricerca non disponibile. Riprova.' : 'Search unavailable. Try again.')}
      </p>}
      {term && search.isSuccess && !matches.length && <p role="status" className="text-sm">
        {it ? 'Nessun tipo trovato. Prova un nome più breve o inserisci il codice Amazon in maiuscolo.' : 'No matches. Try a shorter name or enter an uppercase Amazon code.'}
      </p>}
      <div className="flex flex-wrap items-center gap-3">
        <FilePicker file={file} onChange={setFile} label={t('cm.bulk.chooseFile')} />
        <Button
          onClick={() => file && upload.mutate(file)}
          disabled={!accountId || !file || upload.isPending}
        >
          {upload.isPending && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
          {t('cm.newItems.upload')}
        </Button>
      </div>
      {upload.isPending && <p className="text-sm text-muted-foreground">{t('cm.bulk.validating')}</p>}
      {result && (
        <UploadResult result={result} newItems onOpenApprovals={onOpenApprovals} t={t} />
      )}
    </section>
  )
}
