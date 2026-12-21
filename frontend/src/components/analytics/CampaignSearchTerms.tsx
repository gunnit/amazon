import { useQuery } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useTranslation } from '@/i18n'
import { formatCurrency, formatNumber } from '@/lib/utils'
import { analyticsApi } from '@/services/api'
import type { CampaignDetail } from '@/types'

export function CampaignSearchTerms({ detail, masked, days }: {
  detail: CampaignDetail
  masked: boolean
  days: number
}) {
  const { t, language } = useTranslation()
  const it = language === 'it'
  const { account_id, campaign_id, start_date, end_date } = detail
  const { data, isFetching, isError, refetch } = useQuery({
    queryKey: ['campaign-search-terms', account_id, campaign_id, start_date, end_date],
    enabled: false, retry: false, gcTime: 0,
    queryFn: async ({ signal }) => {
      const params = { account_id, start_date, end_date }
      // One explicit submission. Polling only checks the original receipt.
      let result = await analyticsApi.getCampaignSearchTerms(campaign_id, { ...params, submit: true }, signal)
      for (let i = 0; i < 6 && result.status === 'pending'; i++) {
        await new Promise(resolve => window.setTimeout(resolve, 8000))
        signal.throwIfAborted()
        result = await analyticsApi.getCampaignSearchTerms(campaign_id, { ...params, submit: false }, signal)
      }
      return result
    },
  })
  const title = t('analytics.searchTermsTab')
  const currency = data?.currency ?? detail.currency
  const money = (amount: string) => currency ? formatCurrency(Number(amount), currency) : '—'
  const messages = {
    expired: it ? 'Richiesta scaduta. Richiedi un nuovo report.' : 'Request expired. Request a new report.',
    busy: it ? 'Amazon Ads ha limitato le richieste. Riprova tra qualche minuto.' : 'Amazon Ads is busy. Try again in a few minutes.',
    unavailable: it ? 'Report Amazon Ads non disponibile per questa selezione.' : 'Amazon Ads report unavailable for this selection.',
    pending: it ? 'Amazon sta ancora preparando il report. Ricontrolla tra poco.' : 'Amazon is still preparing the report. Check back shortly.',
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle className="text-base">{title}</CardTitle>
        <CardDescription>{it
          ? 'Ricerche riportate da Amazon Ads per questa campagna e questo periodo. Amazon può omettere alcune ricerche. Le cifre sono già incluse nei totali della campagna.'
          : 'Searches reported by Amazon Ads for this campaign and period. Amazon may omit some searches. Amounts are already included in campaign totals.'}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {days > 120 ? <p className="text-sm">{it
          ? 'Seleziona un periodo di massimo 120 giorni.' : 'Choose a period of up to 120 days.'}</p>
          : <Button size="sm" variant="outline" disabled={isFetching} onClick={() => void refetch()}>
            {isFetching && <Loader2 aria-hidden className="mr-2 h-4 w-4 animate-spin" />}
            {isFetching ? (it ? 'Caricamento da Amazon Ads…' : 'Loading from Amazon Ads…')
              : data?.status === 'pending' ? (it ? 'Controlla report' : 'Check report')
              : (it ? 'Richiedi report Amazon Ads' : 'Request Amazon Ads report')}
          </Button>}
        {!isFetching && (isError || (data && data.status !== 'ready')) && (
          <p role="status" className="text-sm">{data && !isError && data.status !== 'ready'
            ? messages[data.status] : messages.unavailable}</p>
        )}
        {!isFetching && !isError && data?.status === 'ready' && (
          !data.items.length ? <p role="status" className="text-sm">{it
            ? 'Amazon non ha riportato termini di ricerca per questa campagna nel periodo selezionato.'
            : 'Amazon reported no search terms for this campaign in the selected period.'}</p>
            : <>
              <p className="text-xs text-muted-foreground">{it
                ? `Prime ${data.items.length} ricerche su ${data.total} per numero di clic.`
                : `Top ${data.items.length} of ${data.total} searches by clicks.`}</p>
              <div className="max-h-[32rem] overflow-auto rounded-md border">
                <table aria-label={title} className="w-full min-w-[38rem] text-right text-sm tabular-nums">
                  <thead className="sticky top-0 bg-muted text-xs">
                    <tr className="[&>th]:px-3 [&>th]:py-2">
                      <th scope="col" className="text-left">{it ? 'Termine di ricerca' : 'Search term'}</th>
                      <th scope="col">{t('reports.clicks')}</th>
                      <th scope="col">{t('reports.spend')}</th>
                      <th scope="col">{t('campaign.sales')}</th>
                      <th scope="col">{t('campaign.orders')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y">
                    {data.items.map((item, index) => <tr key={index} className="[&>*]:px-3 [&>*]:py-2">
                      <th scope="row" className="max-w-xs break-words text-left font-medium">
                        {masked ? (it ? 'Ricerca ' : 'Search ') + (index + 1) : item.term}
                      </th>
                      <td>{formatNumber(item.clicks)}</td>
                      <td>{money(item.spend)}</td>
                      <td>{money(item.sales)}</td>
                      <td>{formatNumber(item.orders)}</td>
                    </tr>)}
                  </tbody>
                </table>
              </div>
            </>
        )}
      </CardContent>
    </Card>
  )
}
