import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ShieldCheck } from 'lucide-react'
import { campaignAlias } from '@/components/CampaignLink'
import { CampaignPrivacyToggle } from '@/components/CampaignPrivacyToggle'
import { QueryError } from '@/components/QueryError'
import { Alert } from '@/components/ui/alert'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { accountsApi } from '@/services/api'
import {
  adsError, adsReview, listAdsCampaigns,
  type AdsDetail, type AdsPolicy, type AdsProposal,
} from '@/services/adsAutomation'
import { useAuthStore } from '@/store/authStore'
import { useFilterStore } from '@/store/filterStore'
import { cn, downloadBlob } from '@/lib/utils'
import { CampaignStatus, Offers, PolicyForm, Register } from '@/components/ads-automation/Offers'
import { ConfirmationDialog, type Confirmation } from '@/components/ads-automation/ConfirmationDialog'
import { Schedule } from '@/components/ads-automation/Schedule'
import { selectStyle } from '@/components/ads-automation/fields'

type ReviewScope = { accountId: string; campaignId: string; demo: boolean; identity: string }
type ReviewAction =
  | { type: 'policy'; policy: AdsPolicy }
  | { type: 'preview'; proposal: AdsProposal }
  | { type: 'confirm'; confirmation: Confirmation }

const tabs = [['bids', 'Offerte'], ['hours', 'Fasce orarie'], ['events', 'Registro']]
const exampleOnly = import.meta.env.VITE_ADS_AUTOMATION_EXAMPLE_ONLY === 'true'
const queryDefaults = { retry: false, staleTime: 0, gcTime: 0, refetchOnWindowFocus: false, refetchOnReconnect: false }

function CampaignReview({ scope, title }: { scope: ReviewScope; title: string }) {
  const client = useQueryClient()
  const review = adsReview(scope.accountId, scope.campaignId, scope.demo)
  const queryKey = ['ads-review', scope]
  const { data, isLoading, error, refetch, isFetching } = useQuery({
    ...queryDefaults, queryKey, queryFn: ({ signal }) => review.load(signal),
  })
  const [dirty, setDirty] = useState(false)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)
  const [notice, setNotice] = useState('')
  const schema = useMutation({
    mutationFn: review.schema,
    onSuccess: blob => downloadBlob(blob, 'schema-amazon-ads.json'),
  })
  const mutation = useMutation({
    retry: false,
    networkMode: 'always', // Avoid queueing an approval for replay on reconnect.
    mutationFn: async (action: ReviewAction) => {
      if (!data?.can_approve) throw new Error('Sola lettura')
      if (action.type === 'preview') {
        return { preview: await review.preview(data.revision, data.policy, action.proposal) }
      }
      if (action.type === 'policy') {
        return { detail: await review.policy(data.revision, action.policy), notice: 'Obiettivo e limiti salvati.' }
      }
      const decision = action.confirmation
      if (decision.type === 'import') {
        return { detail: await review.importFile(data.revision, decision.file), notice: 'Dati Ads importati.' }
      }
      if (decision.type === 'undo') {
        return { detail: await review.undo(decision.event.id), notice: 'Operazione annullata nella prova.' }
      }
      return { detail: await review.approve(decision.preview.token), notice: 'Proposta approvata in modalità di prova. Vedi il registro.' }
    },
    onMutate: () => setNotice(''),
    onSuccess: result => {
      if (result.preview) {
        setConfirmation({ type: 'approve', preview: result.preview })
        return
      }
      client.setQueryData<AdsDetail>(queryKey, result.detail)
      setConfirmation(null)
      setDirty(false)
      setNotice(result.notice)
    },
  })
  if (isLoading) return <p role="status">Caricamento della campagna…</p>
  if (error || !data) return <QueryError message={adsError(error)} retry={refetch} />

  const busy = mutation.isPending || isFetching
  const readOnly = !data.can_approve || busy
  const blocked = readOnly || dirty || !!data.rule || data.blockers.length > 0
  const preview = (proposal: AdsProposal) => mutation.mutate({ type: 'preview', proposal })
  return (
    <>
      <CampaignStatus data={data} busy={busy || dirty} refresh={() => {
        mutation.reset()
        setNotice('')
        void refetch()
      }} />
      {!data.demo && data.can_approve && (
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <label className="flex min-w-0 flex-wrap items-center gap-2 font-medium">
            Importa dati Ads (JSON, max 5 MB)
            <input type="file" accept=".json,application/json" disabled={readOnly || dirty}
              className="max-w-full text-xs file:mr-2 file:rounded-md file:border file:bg-background file:px-3 file:py-2 file:text-sm file:text-foreground"
              onChange={event => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (file) { mutation.reset(); setConfirmation({ type: 'import', file, refresh: !!data.rule }) }
              }} />
          </label>
          <button type="button" className="text-primary underline" onClick={() => schema.mutate()} disabled={schema.isPending}>
            Scarica schema JSON
          </button>
          {schema.error && <p role="alert" className="text-destructive">{adsError(schema.error)}</p>}
        </div>
      )}
      {!data.can_approve && <Alert>Hai accesso in sola lettura.</Alert>}
      {!!data.blockers.length && (
        <Alert variant="warning">
          <strong>Proposte bloccate</strong>
          <ul className="list-inside list-disc">{data.blockers.map(reason => <li key={reason}>{reason}</li>)}</ul>
        </Alert>
      )}
      <PolicyForm key={data.revision} data={data} disabled={readOnly || !!data.rule} dirty={dirty}
        onDirty={value => { setDirty(value); setNotice('') }}
        onSave={policy => mutation.mutate({ type: 'policy', policy })} />
      {data.rule && <Alert>Regola oraria configurata. Disattivala in “Fasce orarie” prima di impostare altre modifiche.</Alert>}
      {notice && <p role="status" className="text-sm font-medium text-primary">{notice}</p>}
      {mutation.error && !confirmation && <Alert variant="destructive">{adsError(mutation.error)}</Alert>}
      <Tabs defaultValue="bids">
        <TabsList aria-label="Automazioni" className="gap-1.5 bg-transparent p-0 sm:gap-3">
          {tabs.map(([value, name]) => (
            <TabsTrigger key={value} value={value}
              className="rounded-md border bg-muted/30 px-2 text-foreground data-[state=active]:border-primary data-[state=active]:bg-primary data-[state=active]:text-primary-foreground sm:px-5">
              {name}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="bids">
          <Offers data={data} blocked={blocked} preview={preview} />
        </TabsContent>
        <TabsContent value="hours">
          <Schedule data={data} blocked={blocked} readOnly={readOnly} preview={preview} />
        </TabsContent>
        <TabsContent value="events">
          <Register data={data} disabled={readOnly || dirty}
            onUndo={event => { mutation.reset(); setConfirmation({ type: 'undo', event }) }} />
        </TabsContent>
      </Tabs>
      {confirmation && <ConfirmationDialog confirmation={confirmation} title={title} timezone={data.timezone}
        disabled={readOnly || dirty} error={mutation.error}
        onClose={() => { if (!busy) { setConfirmation(null); mutation.reset() } }}
        onConfirm={() => mutation.mutate({ type: 'confirm', confirmation })} />}
    </>
  )
}

export default function AdsAutomation() {
  const identity = useAuthStore(s => `${s.organization?.id}/${s.user?.id}`)
  const masked = useFilterStore(s => s.campaignPrivacy)
  const initialIds = useFilterStore(s => s.accountIds)
  const [accountChoice, chooseAccount] = useState(() => initialIds.length === 1 ? initialIds[0] : '')
  const [campaignChoice, chooseCampaign] = useState('')
  const [demo, setDemo] = useState(exampleOnly)
  const accounts = useQuery({
    ...queryDefaults, queryKey: ['ads-accounts', identity],
    queryFn: accountsApi.list, select: rows => rows.filter(a => a.is_active),
  })
  const account = accounts.data?.find(a => a.id === accountChoice)
    ?? (accounts.data?.length === 1 ? accounts.data[0] : undefined)
  const accountId = account?.id ?? ''
  const campaigns = useQuery({
    ...queryDefaults, queryKey: ['ads-campaigns', identity, accountId, demo],
    enabled: !!accountId,
    queryFn: ({ signal }) => listAdsCampaigns(accountId, demo, signal),
  })
  const campaign = campaigns.data?.find(c => c.id === campaignChoice)
    ?? (demo || campaigns.data?.length === 1 ? campaigns.data?.[0] : undefined)
  const campaignLabel = (c: { id: string; name: string }) =>
    masked ? `Campagna ${campaignAlias(accountId, c.id)}` : c.name || c.id
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-3xl font-bold tracking-tight">Automazioni Ads</h1>
          <p className="mt-1 text-muted-foreground">Valuta le offerte e programma le fasce orarie per una campagna.</p>
        </div>
        <CampaignPrivacyToggle />
      </div>
      <p className="flex items-center gap-3 rounded-lg border border-primary/20 bg-primary/10 px-4 py-2 font-semibold text-primary">
        <ShieldCheck className="h-5 w-5 shrink-0" aria-hidden="true" />
        {demo ? 'Dati di esempio.' : 'Modalità di prova.'} Nessuna modifica su Amazon.
      </p>
      <div className={cn('grid items-end gap-3', exampleOnly ? 'md:grid-cols-2' : 'md:grid-cols-[1fr_1.2fr_auto]')}>
        <label className="min-w-0 text-sm font-medium">
          Account
          <select className={selectStyle} value={accountId} disabled={!accounts.data?.length} onChange={e => {
            chooseAccount(e.target.value)
            chooseCampaign('')
          }}>
            <option value="" disabled>{accounts.isLoading ? 'Caricamento…' : 'Scegli un account'}</option>
            {accounts.data?.map(a => <option key={a.id} value={a.id}>{a.account_name} ({a.marketplace_country})</option>)}
          </select>
        </label>
        <label className="min-w-0 text-sm font-medium">
          Campagna
          <select className={selectStyle} value={campaign?.id ?? ''} disabled={!campaigns.data?.length}
            onChange={e => chooseCampaign(e.target.value)}>
            <option value="" disabled>{campaigns.isLoading ? 'Caricamento…' : 'Scegli una campagna'}</option>
            {campaigns.data?.map(c => <option key={c.id} value={c.id}>{campaignLabel(c)}</option>)}
          </select>
        </label>
        {!exampleOnly && (
          <div role="group" aria-label="Origine dei dati" className="flex gap-1 rounded-md border p-1 text-sm font-medium">
            {[false, true].map(example => (
              <button type="button" key={String(example)} aria-pressed={demo === example}
                className={cn('flex-1 rounded px-4 py-1.5', demo === example ? 'bg-primary text-primary-foreground' : 'hover:bg-muted')}
                onClick={() => { if (demo !== example) { setDemo(example); chooseCampaign('') } }}>
                {example ? 'Esempio' : 'Account'}
              </button>
            ))}
          </div>
        )}
      </div>
      {accounts.error && <QueryError message={adsError(accounts.error)} retry={accounts.refetch} />}
      {accounts.data?.length === 0 && <Alert>Per iniziare serve un account attivo, anche per la prova con dati di esempio.</Alert>}
      {campaigns.error && <QueryError message={adsError(campaigns.error)} retry={campaigns.refetch} />}
      {campaigns.data?.length === 0 && <Alert>Nessuna campagna disponibile per questo account.{!demo && ' Seleziona “Esempio” per provare le automazioni con dati dimostrativi.'}</Alert>}
      {account && campaign && !accounts.error && !campaigns.error && (
        <CampaignReview key={JSON.stringify([identity, accountId, campaign.id, demo])}
          scope={{ identity, accountId, campaignId: campaign.id, demo }}
          title={`${account.account_name} · ${campaignLabel(campaign)}`} />
      )}
    </div>
  )
}
