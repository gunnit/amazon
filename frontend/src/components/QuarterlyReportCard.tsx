import { useMemo, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { BarChart3, CalendarDays, Download, Loader2, Presentation } from 'lucide-react'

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
import { AccountCountryFilter } from '@/components/filters/AccountCountryFilter'
import { SingleProfilePicker } from '@/components/filters/SingleProfilePicker'
import { reportingAccounts, selectedProfiles, withProfiles } from '@/lib/reportingAccounts'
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
const MAX_MONTHS = 20
const FIRST_MONTH = '2020-01'
const formats = [
  { mode: 'standard', icon: Presentation, it: 'Personalizzato', en: 'Custom' },
  { mode: 'monthly', icon: CalendarDays, it: 'Report mensile', en: 'Monthly report' },
  { mode: 'strategy', icon: BarChart3, it: 'Analisi competitiva', en: 'Competitor analysis' },
] as const
type ReportMode = typeof formats[number]['mode']

// Match the API's UTC calendar, including the last day of a leap February.
function pastMonth(offset: number, now = new Date()) {
  return new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - offset, 1)).toISOString().slice(0, 7)
}

function closedPeriod(start: string, end: string, latest: string) {
  const isMonth = (value: string) => /^\d{4}-(0[1-9]|1[0-2])$/.test(value)
  if (!isMonth(start) || !isMonth(end) || start < FIRST_MONTH || start > end || end > latest) return null
  const [fromYear, fromMonth] = start.split('-').map(Number)
  const [year, month] = end.split('-').map(Number)
  if ((year - fromYear) * 12 + month - fromMonth >= MAX_MONTHS) return null
  return {
    year,
    quarter: Math.ceil(month / 3),
    start_date: `${start}-01`,
    end_date: new Date(Date.UTC(year, month, 0)).toISOString().slice(0, 10),
  }
}

function reportErrorHint(error: unknown, it: boolean) {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  switch (detail) {
    case 'Competitor ASINs cannot include own products':
      return it ? 'Rimuovi i tuoi prodotti dagli ASIN concorrenti.' : 'Remove your own products from the competitor ASINs.'
    case 'Select up to 100 competitor ASINs to narrow this report':
      return it
        ? 'Troppi concorrenti. Restringi il periodo o indica fino a 100 ASIN concorrenti.'
        : 'Too many competitors. Shorten the period or enter up to 100 competitor ASINs.'
    case 'Select a brand, category or up to 500 ASINs to narrow this report':
      return it
        ? 'Troppi prodotti. Filtra per brand, categoria o fino a 500 ASIN.'
        : 'Too many products. Filter by brand, category or up to 500 ASINs.'
    case 'Unsupported marketplace':
    case 'Unsupported marketplace currency':
      return it ? 'Report non disponibile per questo mercato.' : 'This report is unavailable for this marketplace.'
  }
}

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
  const [mode, setMode] = useState<ReportMode>('standard')
  const standard = mode === 'standard'
  const monthly = mode === 'monthly'
  const latestMonth = pastMonth(1)
  const [reportMonth, setReportMonth] = useState(latestMonth)
  const [firstMonth, setFirstMonth] = useState(() => pastMonth(MAX_MONTHS))
  const [lastMonth, setLastMonth] = useState(latestMonth)
  const period = monthly ? closedPeriod(reportMonth, reportMonth, latestMonth) : closedPeriod(firstMonth, lastMonth, latestMonth)
  const [dates, setDates] = useState<typeof pageRange | null>(null)
  const range = dates ?? pageRange
  const { toast } = useToast()
  const initial = useMemo(() => lastFullQuarter(), [])

  const [year, setYear] = useState(initial.year)
  const [quarter, setQuarter] = useState(initial.quarter)
  const [selectedIds, setSelectedIds] = useState<string[]>(initialAccountIds)
  const [singleId, setSingleId] = useState<string>()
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
  const options = reportingAccounts(accounts)
  const hasGroup = options.some(option => option.profiles.length > 1)
  const accountId = singleId ?? (selectedIds.length === 1 ? selectedIds[0] : accounts.length === 1 ? accounts[0].id : '')
  const accountIds = standard ? selectedIds : accounts.filter(({ id }) => id === accountId).map(({ id }) => id)
  const { data: brands = [] } = useQuery<string[]>({
    queryKey: ['catalog-brands', accountIds],
    queryFn: () => catalogApi.getBrands({ account_ids: accountIds.length > 0 ? accountIds : undefined }),
    enabled: !monthly && (standard || accountIds.length === 1),
  })

  const asins = monthly ? [] : parseAsins(asinsText)
  const rivals = monthly || presentationMode ? [] : parseAsins(competitors)
  const tooManyAsins = asins.length > MAX_ASINS || rivals.length > 100
  const invalidAsin = mode === 'strategy' && [...asins, ...rivals].some((id) => !/^[A-Z0-9]{10}$/.test(id))
  const invalidDates = standard ? !byQuarter && (!range.start || !range.end || range.start > range.end) : !period
  const scope = {
    account_ids: accountIds,
    brand: monthly ? undefined : brand || undefined,
    category: monthly ? undefined : category.trim() || undefined,
    asins: asins.length > 0 ? asins : undefined,
    competitor_asins: rivals.length ? rivals : undefined,
    language: reportLanguage,
    presentation_mode: presentationMode,
  }
  const thisYear = new Date().getFullYear()
  const years = Array.from({ length: thisYear - 2020 + 1 }, (_, index) => thisYear - index)

  const generateMutation = useMutation({
    mutationFn: () => {
      if (!standard) {
        if (!period) throw new Error('Invalid reporting period')
        return reportsApi.generateQuarterlyReport({ ...scope, ...period, report_mode: mode })
      }
      return reportsApi.generateQuarterlyReport({
        ...scope,
        year,
        quarter,
        start_date: byQuarter ? undefined : range.start,
        end_date: byQuarter ? undefined : range.end,
      })
    },
    onSuccess: ({ blob, filename }) => {
      downloadBlob(blob, filename)
      toast({ title: standard && byQuarter ? t('quarterlyReport.ready') : it ? 'PowerPoint pronto' : 'PowerPoint ready' })
    },
    onError: (error) => {
      toast({
        variant: 'destructive',
        title: standard && byQuarter ? t('quarterlyReport.failed') : it ? 'PowerPoint non generato' : 'PowerPoint export failed',
        description: reportErrorHint(error, it) ?? apiErrorDetail(error, t) ?? t('quarterlyReport.failedDesc'),
      })
    },
  })

  const resetProductFilters = () => {
    setBrand('')
    setCategory('')
    setAsinsText('')
    setCompetitors('')
  }
  const changeAccounts = (ids: string[]) => {
    resetProductFilters()
    setSingleId(undefined)
    setSelectedIds(ids)
  }
  const chooseProfile = (id: string) => {
    resetProductFilters()
    setSingleId(id)
  }

  return (
    <>
    <Card>
      <CardHeader>
        <CardTitle>{it ? 'Report cliente · PowerPoint' : 'Client report · PowerPoint'}</CardTitle>
        <fieldset className="grid gap-2 pt-3 md:grid-cols-3" disabled={generateMutation.isPending}>
          <legend className="sr-only">{it ? 'Tipo di report' : 'Report type'}</legend>
          {formats.map(({ mode: value, icon: Icon, ...labels }) => (
            <label key={value} className="relative cursor-pointer">
              <input
                type="radio" name="report-mode" checked={mode === value}
                className="peer absolute right-3 top-1/2 h-4 w-4 -translate-y-1/2 cursor-pointer accent-primary"
                onChange={() => {
                  if ((standard || value === 'standard') && (selectedIds.length !== 1 || selectedIds[0] !== accountId)) {
                    resetProductFilters()
                  }
                  setMode(value)
                }}
              />
              <span className="flex h-full items-center gap-2 rounded-lg border py-2.5 pl-3 pr-10 text-sm font-medium hover:bg-muted peer-checked:border-primary peer-checked:bg-primary/10 peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-disabled:opacity-60">
                <Icon aria-hidden="true" className="h-4 w-4 shrink-0" />
                {labels[language]}
              </span>
            </label>
          ))}
        </fieldset>
        <CardDescription aria-live="polite" className="pt-1">
          {standard && (it
            ? 'Seleziona un periodo o un trimestre per analizzare vendite, pubblicità e ricavi per prodotto.'
            : 'Choose a date range or quarter to review sales, advertising and revenue by product.')}
          {monthly && (it
            ? 'Confronta vendite, spesa pubblicitaria e ROAS con il mese precedente. Include le campagne e i prodotti migliori.'
            : 'Compare sales, ad spend and ROAS with the previous month, including top campaigns and products.')}
          {mode === 'strategy' && (it
            ? `Confronta brand, assortimento e andamento dei prodotti con i concorrenti per un massimo di ${MAX_MONTHS} mesi completi.`
            : `Compare brands, assortment and product trends against competitors over up to ${MAX_MONTHS} complete months.`)}
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-5">
        {standard && <label className="flex items-center gap-2 text-sm">
          <Switch checked={byQuarter} onCheckedChange={setByQuarter} />
          {it ? 'Seleziona un trimestre' : 'Select a quarter'}
        </label>}
        <div className={monthly ? 'grid gap-3 sm:grid-cols-2' : 'grid gap-3 sm:grid-cols-3'}>
          {monthly ? (
            <label className="grid gap-2 text-sm">{it ? 'Mese di riferimento' : 'Report month'}
              <Input type="month" min={FIRST_MONTH} max={latestMonth} placeholder="YYYY-MM"
                aria-invalid={invalidDates} value={reportMonth} onChange={(event) => setReportMonth(event.target.value)} />
            </label>
          ) : mode === 'strategy' ? <>
            <label className="grid gap-2 text-sm">{it ? 'Mese iniziale' : 'First month'}
              <Input type="month" min={FIRST_MONTH} max={latestMonth} placeholder="YYYY-MM"
                aria-invalid={invalidDates} value={firstMonth} onChange={(event) => setFirstMonth(event.target.value)} />
            </label>
            <label className="grid gap-2 text-sm">{it ? 'Mese finale' : 'Last month'}
              <Input type="month" min={FIRST_MONTH} max={latestMonth} placeholder="YYYY-MM"
                aria-invalid={invalidDates} value={lastMonth} onChange={(event) => setLastMonth(event.target.value)} />
            </label>
          </> : byQuarter ? <>
          <div className="grid gap-2">
            <Label htmlFor="report-year">{t('quarterlyReport.year')}</Label>
            <Select value={String(year)} onValueChange={(value) => setYear(Number(value))}>
              <SelectTrigger id="report-year">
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
            <Label htmlFor="report-quarter">{t('quarterlyReport.quarter')}</Label>
            <Select value={String(quarter)} onValueChange={(value) => setQuarter(Number(value))}>
              <SelectTrigger id="report-quarter">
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
            <Label htmlFor="report-language">{t('quarterlyReport.language')}</Label>
            <Select value={reportLanguage} onValueChange={(value: 'it' | 'en') => setReportLanguage(value)}>
              <SelectTrigger id="report-language">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="it">Italiano</SelectItem>
                <SelectItem value="en">English</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>

        {!standard && invalidDates && <p role="alert" className="text-sm text-destructive">
          {monthly
            ? it ? 'Scegli un mese già concluso.' : 'Choose a completed month.'
            : it ? `Seleziona da 1 a ${MAX_MONTHS} mesi già conclusi, in ordine cronologico.` : `Select 1 to ${MAX_MONTHS} completed months in chronological order.`}
        </p>}

        {standard ? <div className="grid gap-2">
          <Label>{t('quarterlyReport.accounts')}</Label>
          <div className="grid max-h-44 gap-2 overflow-y-auto rounded-lg border p-3 sm:grid-cols-2">
            {options.map(option => (
              <label key={option.profiles[0].id} className="flex items-center gap-2 text-sm">
                <Checkbox
                  checked={selectedProfiles(option, accountIds).length > 0}
                  onCheckedChange={checked => changeAccounts(withProfiles(option, accountIds, checked ? option.profiles : []))}
                />
                <span>
                  {option.name}{option.profiles.length === 1 && ` (${option.profiles[0].marketplace_country})`}
                </span>
              </label>
            ))}
          </div>
          {options.filter(option => option.profiles.length > 1 && selectedProfiles(option, accountIds).length).map(option => (
            <div key={option.name} className="flex">
              <AccountCountryFilter option={option} ids={accountIds} onChange={changeAccounts} />
            </div>
          ))}
          {!accountIds.length && <p className="text-xs text-muted-foreground">{t('quarterlyReport.accountsHint')}</p>}
        </div> : hasGroup ? <div className="flex flex-wrap gap-3">
          <SingleProfilePicker options={options} label="Account"
            placeholder={it ? 'Seleziona un account' : 'Choose an account'}
            value={singleId} initialIds={selectedIds} onChange={chooseProfile} />
        </div> : <div className="grid min-w-0 gap-2">
          <Label htmlFor="report-account">{it ? 'Account e paese' : 'Account and country'}</Label>
          <Select
            value={accountIds[0] ?? ''}
            onValueChange={chooseProfile}
          >
            <SelectTrigger id="report-account">
              <SelectValue placeholder={it ? 'Seleziona un account' : 'Choose an account'} />
            </SelectTrigger>
            <SelectContent>
              {accounts.map((account) => (
                <SelectItem key={account.id} value={account.id}>
                  {account.account_name} ({account.marketplace_country})
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>}

        {!monthly && <>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="grid gap-2">
            <Label htmlFor="report-brand">{t('quarterlyReport.brand')}</Label>
            <Select value={brand || '_all'} onValueChange={(value) => setBrand(value === '_all' ? '' : value)}>
              <SelectTrigger id="report-brand">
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
              maxLength={255}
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
          <span className="text-xs text-muted-foreground">{mode === 'strategy'
            ? it ? 'Se vuoto, i concorrenti provengono dalle ricerche di mercato e da Brand Analytics sui prodotti selezionati.'
              : 'Leave empty to use competitors from market research and Brand Analytics for the selected products.'
            : it
            ? 'Se vuoto, solo i concorrenti che condividono i termini di ricerca con i prodotti selezionati nel periodo.'
            : 'Leave empty to include only competitors sharing search terms with selected products in this period.'}</span>
        </label>}
        {(invalidAsin || tooManyAsins) && <p role="alert" className="text-sm text-destructive">
          {tooManyAsins
            ? it ? 'Massimo 500 ASIN propri e 100 concorrenti.' : 'Enter up to 500 own ASINs and 100 competitor ASINs.'
            : it ? 'Ogni ASIN deve contenere 10 lettere o cifre.' : 'Each ASIN must contain 10 letters or digits.'}
        </p>}
        </>}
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

        <div className="flex flex-wrap items-center gap-3">
          <Button
            onClick={() => generateMutation.mutate()}
            disabled={generateMutation.isPending || accountIds.length === 0 || tooManyAsins || invalidAsin || invalidDates}
          >
            {generateMutation.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Download className="mr-2 h-4 w-4" />
            )}
            {generateMutation.isPending ? t('quarterlyReport.generating') : it ? 'Scarica PowerPoint' : 'Download PowerPoint'}
          </Button>
          {!standard && <span className="text-xs text-muted-foreground">
            {it ? 'Questo formato è disponibile solo per il download.' : 'This format is available for download only.'}
          </span>}
        </div>
      </CardContent>
    </Card>
    <ScheduledReportsPanel deck={standard ? scope : undefined} accountIds={accountIds} reportLanguage={reportLanguage} />
    </>
  )
}
