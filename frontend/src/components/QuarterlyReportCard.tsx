import { useMemo, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Download, Loader2 } from 'lucide-react'

import { accountsApi, catalogApi, reportsApi } from '@/services/api'
import type { AmazonAccount } from '@/types'
import { downloadBlob } from '@/lib/utils'
import { apiErrorDetail } from '@/lib/apiError'
import { useTranslation } from '@/i18n'
import { getFilterDateRange, useFilterStore } from '@/store/filterStore'
import { ScheduledReportsPanel } from './ScheduledReportsPanel'
import { useToast } from '@/components/ui/use-toast'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

const MAX_ASINS = 500

/** The last completed calendar quarter as of ``today``. */
function lastFullQuarter(today: Date = new Date()): { year: number; quarter: number } {
  const current = Math.floor(today.getMonth() / 3) + 1
  return current === 1
    ? { year: today.getFullYear() - 1, quarter: 4 }
    : { year: today.getFullYear(), quarter: current - 1 }
}

/** ASINs separated by commas, spaces or new lines: upper-cased, unique. */
function parseAsins(text: string): string[] {
  return Array.from(
    new Set(
      text
        .split(/[\s,;]+/)
        .map((asin) => asin.trim().toUpperCase())
        .filter(Boolean)
    )
  )
}

export function QuarterlyReportCard({ initialAccountIds = [] }: { initialAccountIds?: string[] }) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const { datePreset, customStartDate, customEndDate } = useFilterStore()
  const pageRange = getFilterDateRange({ datePreset, customStartDate, customEndDate })
  const [byQuarter, setByQuarter] = useState(false)
  const [dates, setDates] = useState<typeof pageRange | null>(null)
  const range = dates ?? pageRange
  const { toast } = useToast()
  const initial = useMemo(() => lastFullQuarter(), [])

  const [year, setYear] = useState(initial.year)
  const [quarter, setQuarter] = useState(initial.quarter)
  const [accountIds, setAccountIds] = useState<string[]>(initialAccountIds)
  const [competitors, setCompetitors] = useState('')
  const [brand, setBrand] = useState('')
  const [category, setCategory] = useState('')
  const [asinsText, setAsinsText] = useState('')
  const [reportLanguage, setReportLanguage] = useState<'it' | 'en'>(language === 'en' ? 'en' : 'it')
  const [presentationMode, setPresentationMode] = useState(() => useFilterStore.getState().campaignPrivacy)

  const { data: accounts = [] } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })
  const { data: brands = [] } = useQuery<string[]>({
    queryKey: ['catalog-brands', accountIds],
    queryFn: () => catalogApi.getBrands({ account_ids: accountIds.length > 0 ? accountIds : undefined }),
  })

  const asins = parseAsins(asinsText)
  const rivals = parseAsins(competitors)
  const tooManyAsins = asins.length > MAX_ASINS || rivals.length > 100
  const invalidDates = !byQuarter && (!range.start || !range.end || range.start > range.end)
  const scope = {
    account_ids: accountIds,
    brand: brand || undefined,
    category: category.trim() || undefined,
    asins: asins.length > 0 ? asins : undefined,
    competitor_asins: rivals.length ? rivals : undefined,
    language: reportLanguage,
    presentation_mode: presentationMode,
  }
  const thisYear = new Date().getFullYear()
  const years = Array.from({ length: thisYear - 2020 + 1 }, (_, index) => thisYear - index)

  const generateMutation = useMutation({
    mutationFn: () =>
      reportsApi.generateQuarterlyReport({
        ...scope,
        year,
        quarter,
        start_date: byQuarter ? undefined : range.start,
        end_date: byQuarter ? undefined : range.end,
      }),
    onSuccess: ({ blob, filename }) => {
      downloadBlob(blob, filename)
      toast({ title: byQuarter ? t('quarterlyReport.ready') : it ? 'PowerPoint pronto' : 'PowerPoint ready' })
    },
    onError: (error) => {
      toast({
        variant: 'destructive',
        title: byQuarter ? t('quarterlyReport.failed') : it ? 'PowerPoint non generato' : 'PowerPoint export failed',
        description: apiErrorDetail(error, t) ?? t('quarterlyReport.failedDesc'),
      })
    },
  })

  const toggleAccount = (id: string) =>
    setAccountIds((current) =>
      current.includes(id) ? current.filter((value) => value !== id) : [...current, id]
    )

  return (
    <>
    <Card>
      <CardHeader>
        <CardTitle>{it ? 'Report cliente · PowerPoint' : 'Client report · PowerPoint'}</CardTitle>
        <CardDescription>{it
          ? 'Vendite, spesa, ROAS, ACoS, TACoS, prodotti e catalogo. Include ricerche, concorrenti e azioni quando ci sono dati pertinenti.'
          : 'Sales, spend, ROAS, ACoS, TACoS, products and catalogue. Includes search terms, competitors and actions when relevant data is available.'}</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-5">
        <label className="flex items-center gap-2 text-sm">
          <Switch checked={byQuarter} onCheckedChange={setByQuarter} />
          {it ? 'Seleziona un trimestre' : 'Select a quarter'}
        </label>
        <div className="grid gap-3 sm:grid-cols-3">
          {byQuarter ? <>
          <div className="grid gap-2">
            <Label>{t('quarterlyReport.year')}</Label>
            <Select value={String(year)} onValueChange={(value) => setYear(Number(value))}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {years.map((value) => (
                  <SelectItem key={value} value={String(value)}>
                    {value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-2">
            <Label>{t('quarterlyReport.quarter')}</Label>
            <Select value={String(quarter)} onValueChange={(value) => setQuarter(Number(value))}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {[1, 2, 3, 4].map((value) => (
                  <SelectItem key={value} value={String(value)}>
                    {`Q${value}`}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          </> : <>
            <label className="grid gap-2 text-sm">{it ? 'Dal' : 'From'}
              <Input type="date" min="2020-01-01" value={range.start} onChange={(e) => setDates({ ...range, start: e.target.value })} />
            </label>
            <label className="grid gap-2 text-sm">{it ? 'Al' : 'To'}
              <Input type="date" min={range.start} value={range.end} onChange={(e) => setDates({ ...range, end: e.target.value })} />
            </label>
          </>}
          <div className="grid gap-2">
            <Label>{t('quarterlyReport.language')}</Label>
            <Select value={reportLanguage} onValueChange={(value: 'it' | 'en') => setReportLanguage(value)}>
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="it">Italiano</SelectItem>
                <SelectItem value="en">English</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>

        <div className="grid gap-2">
          <Label>{t('quarterlyReport.accounts')}</Label>
          <div className="grid max-h-44 gap-2 overflow-y-auto rounded-lg border p-3 sm:grid-cols-2">
            {accounts.map((account) => (
              <label key={account.id} className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={accountIds.includes(account.id)}
                  onCheckedChange={() => toggleAccount(account.id)}
                />
                <span>
                  {account.account_name} ({account.marketplace_country})
                </span>
              </label>
            ))}
          </div>
          <p className="text-xs text-muted-foreground">{t('quarterlyReport.accountsHint')}</p>
        </div>

        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-2">
            <Label>{t('quarterlyReport.brand')}</Label>
            <Select value={brand || '_all'} onValueChange={(value) => setBrand(value === '_all' ? '' : value)}>
              <SelectTrigger>
                <SelectValue placeholder={t('filter.allBrands')} />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="_all">{t('filter.allBrands')}</SelectItem>
                {brands.map((value) => (
                  <SelectItem key={value} value={value}>
                    {value}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <div className="grid gap-2">
            <Label htmlFor="quarterly-report-category">{t('quarterlyReport.category')}</Label>
            <Input
              id="quarterly-report-category"
              value={category}
              onChange={(event) => setCategory(event.target.value)}
              placeholder={t('filter.allCategories')}
            />
          </div>
        </div>

        <div className="grid gap-2">
          <Label htmlFor="quarterly-report-asins">{t('quarterlyReport.asins')}</Label>
          <textarea
            id="quarterly-report-asins"
            value={asinsText}
            onChange={(event) => setAsinsText(event.target.value)}
            rows={3}
            placeholder={t('quarterlyReport.asinsPlaceholder')}
            className="flex w-full rounded-md border border-input bg-background px-3 py-2 text-sm ring-offset-background placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
          />
          <p className={`text-xs ${tooManyAsins ? 'text-destructive' : 'text-muted-foreground'}`}>
            {t('quarterlyReport.asinsHint', { n: asins.length, max: MAX_ASINS })}
          </p>
        </div>

        {!presentationMode && <label className="grid gap-2 text-sm">
          {it ? 'ASIN concorrenti monitorati (facoltativi, massimo 100)' : 'Tracked competitor ASINs (optional, up to 100)'}
          <Input value={competitors} onChange={(e) => setCompetitors(e.target.value)} />
          <span className="text-xs text-muted-foreground">{it
            ? 'Se vuoto, solo i concorrenti che condividono i termini di ricerca con i prodotti selezionati nel periodo.'
            : 'Leave empty to include only competitors sharing search terms with selected products in this period.'}</span>
        </label>}
        <div className="flex items-center justify-between gap-4">
          <div className="grid gap-1">
            <Label htmlFor="quarterly-report-presentation">{t('quarterlyReport.presentationMode')}</Label>
            <p id="quarterly-report-presentation-hint" className="text-xs text-muted-foreground">
              {t('quarterlyReport.presentationHint')}
            </p>
          </div>
          <Switch
            id="quarterly-report-presentation"
            aria-describedby="quarterly-report-presentation-hint"
            checked={presentationMode}
            onCheckedChange={setPresentationMode}
          />
        </div>

        <div>
          <Button
            onClick={() => generateMutation.mutate()}
            disabled={generateMutation.isPending || accountIds.length === 0 || tooManyAsins || invalidDates}
          >
            {generateMutation.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Download className="mr-2 h-4 w-4" />
            )}
            {generateMutation.isPending ? t('quarterlyReport.generating') : it ? 'Scarica PowerPoint' : 'Download PowerPoint'}
          </Button>
        </div>
      </CardContent>
    </Card>
    <ScheduledReportsPanel deck={scope} />
    </>
  )
}
