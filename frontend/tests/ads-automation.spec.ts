import { expect, test, type Page } from '@playwright/test'
import type { AdsDetail, AdsProposal } from '../src/services/adsAutomation'

// Run both Vite and Playwright with VITE_ADS_AUTOMATION_REVIEW=true.
// Every API call, including authentication and report upload, is intercepted.
const enabled = process.env.VITE_ADS_AUTOMATION_REVIEW === 'true'

const account = '10000000-0000-4000-8000-000000000051'
const second = '10000000-0000-4000-8000-000000000052'
const campaign = { id: '900001', name: 'Borracce termiche · Italia' }
const paused = { id: '900002', name: 'Accessori viaggio · In pausa' }
const path = '/api/v1/ads-automation'
const preview = 'borraccia termica (EXACT, B0EXAMPLE1, ID 8001) da 0,80 € a 0,88 €.'
const targets = [
  { keyword_id: '8001', ad_group_id: '5001', keyword: 'borraccia termica', match_type: 'EXACT',
    asin: 'B0EXAMPLE1', bid: 0.8, proposed_bid: 0.88, clicks: 112, spend: 58.8, sales: 352.8,
    reason: 'ROAS 6,00 su obiettivo 4,00 con 112 clic. Aumento proposto di 0,08 €.' },
  { keyword_id: '8002', ad_group_id: '5002', keyword: 'borraccia acciaio', match_type: 'PHRASE',
    asin: 'B0EXAMPLE2', bid: 0.7, proposed_bid: 0.63, clicks: 70, spend: 35, sales: 70,
    reason: 'ROAS 2,00 su obiettivo 4,00 con 70 clic. Riduzione proposta di 0,07 €.' },
  { keyword_id: '8003', ad_group_id: '5003', keyword: 'borraccia sport', match_type: 'BROAD',
    asin: 'B0EXAMPLE3', bid: 0.55, proposed_bid: null, clicks: 14, spend: 5.6, sales: 16.8,
    reason: 'Servono almeno 30 clic e 5 € di spesa in 14 giorni.' },
]
const now = '2026-12-16T09:00:00Z'
const initial: AdsDetail = {
  ...campaign, can_approve: true, demo: true, scheduler_enabled: true, revision: 1, currency: 'EUR',
  campaign_state: 'ENABLED', as_of: now, timezone: 'Europe/Rome', daily_spend: 12.4, blockers: [],
  policy: { metric: 'roas', goal: 4, max_bid: 1.5, max_daily_spend: 50 }, targets,
  hours: Array.from({ length: 24 }, (_, hour) => {
    const clicks = hour < 7 ? 7 : (hour >= 18 && hour < 22 ? 55 : 30) + hour % 7
    return { hour, clicks, spend: 0.42 * clicks, sales: hour < 7 ? 0 : clicks * 2.5 }
  }), rule: null, history: [],
}

async function setup(page: Page, options: { readOnly?: boolean; conflict?: boolean; expired?: boolean; noHours?: boolean } = {}) {
  const calls: { url: string; body: string }[] = []
  const errors: string[] = []
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', message => {
    if (['error', 'warning'].includes(message.type()) && !message.text().includes('409')) errors.push(message.text())
  })
  await page.addInitScript(id => {
    localStorage.setItem('access_token', 'local-test-token')
    sessionStorage.setItem('inthezon-filters', JSON.stringify({ state: { accountIds: [id] }, version: 0 }))
  }, account)
  let detail = structuredClone(initial)
  let proposal: AdsProposal | undefined
  await page.route('**/*', async route => {
    const req = route.request()
    const { pathname, searchParams, hostname } = new URL(req.url())
    if (!pathname.startsWith('/api/v1/')) {
      if (['localhost', '127.0.0.1'].includes(hostname)) return route.continue()
      return route.fulfill({ contentType: 'text/css', body: '' })
    }
    const ok = (json: unknown) => route.fulfill({ json })
    if (pathname.endsWith('/auth/me')) return ok({ id: account, full_name: 'Operatore', email: 'qa@example.test' })
    if (pathname.endsWith('/auth/organization')) return ok({ id: second, name: 'Organizzazione demo', my_role: 'admin' })
    if (pathname.endsWith('/accounts')) return ok([account, second].map((id, i) => ({
      id, account_name: i ? 'Altro account' : 'Account di prova', marketplace_country: 'IT', is_active: true,
    })))
    if (!pathname.startsWith(path)) return ok({})
    const [accountId, campaignId, action] = pathname.slice(path.length + 1).split('/')
    const demo = searchParams.get('demo') === 'true'
    const access = { demo, can_approve: !options.readOnly }
    if (!campaignId) return ok({ ...access, campaigns: accountId === second ? [] : demo ? [campaign, paused] : [campaign] })
    if (action === 'schema') return ok({ title: 'Amazon Ads' })
    if (req.method() === 'POST') {
      calls.push({ url: req.url(), body: req.postData() || '' })
      const body = req.postDataJSON()
      if (action === 'preview') {
        proposal = body
        return ok({ token: 'server-token', description: body.kind === 'bid' ? preview : 'Regola oraria da verificare',
          expires_at: new Date(Date.now() + (options.expired ? -1 : 300) * 1000).toISOString() })
      }
      if (action === 'approve') {
        if (options.conflict) return route.fulfill({ status: 409, json: { detail: 'Anteprima non più valida.' } })
        detail.history = [{ id: 'event-1', at: now, actor: 'Operatore', description: preview, can_undo: true }]
        detail.rule = proposal?.kind === 'rule' ? proposal.rule : null
        if (proposal?.kind === 'bid') detail.targets[0].proposed_bid = null
      }
      if (action === 'policy') detail.policy = body.policy
      if (action === 'undo') detail = structuredClone(initial)
      detail.revision++
    }
    if (!demo) return ok({ ...detail, ...access, targets: [], hours: [], blockers: ['Importa i report Ads.'] })
    if (campaignId === paused.id) return ok({ ...detail, ...access, ...paused, campaign_state: 'PAUSED' })
    return ok({ ...detail, ...access, hours: options.noHours ? [] : detail.hours })
  })
  await page.goto('/ads-automation')
  await expect(page).toHaveTitle(/Inthezon/)
  if (enabled) {
    await expect(page.getByRole('heading', { name: 'Automazioni Ads' })).toBeVisible()
    await expect(page.getByText('Importa i report Ads.')).toBeVisible()
  }
  const check = async () => {
    await expect(page.locator('vite-error-overlay')).toHaveCount(0)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(errors).toEqual([])
  }
  return { calls, check }
}

async function demo(page: Page) {
  await page.getByRole('button', { name: 'Esempio' }).click()
  await expect(page.getByText(/Dati di esempio. Nessuna modifica su Amazon/)).toBeVisible()
  await expect(page.getByText('borraccia termica', { exact: true })).toBeVisible()
  await expect(page.locator('input[type=file]')).toHaveCount(0)
}

test('default build hides the route and navigation', async ({ page }) => {
  test.skip(enabled, 'Review route enabled')
  const { calls, check } = await setup(page)
  await expect(page.getByRole('heading', { name: 'Pagina non trovata' })).toBeVisible()
  await expect(page.getByText('Automazioni Ads')).toHaveCount(0)
  expect(calls).toHaveLength(0)
  await check()
})

test.describe('review enabled', () => {
  test.skip(!enabled, 'Review route disabled')

  test('policy, preview, approval and explicit undo remain scoped to the example', async ({ page }, info) => {
    await page.setViewportSize({ width: 1408, height: 920 })
    const { calls, check } = await setup(page)
    await demo(page)
    await page.screenshot({ path: info.outputPath('desktop.png'), fullPage: true })
    const assess = page.getByRole('button', { name: 'Valuta offerta per borraccia termica' })
    await page.getByLabel('Metrica').selectOption('acos')
    await page.getByLabel('Obiettivo (%)').fill('25')
    await expect(assess).toBeDisabled()
    await page.getByRole('button', { name: 'Salva' }).click()
    await expect(assess).toBeEnabled()
    expect(JSON.parse(calls[0].body)).toEqual({ revision: 1, policy: { ...initial.policy, metric: 'acos', goal: 25 } })
    await assess.click()
    await expect(page.getByRole('dialog')).toContainText(preview)
    expect(calls).toHaveLength(2)
    expect(JSON.parse(calls[1].body)).toMatchObject({ kind: 'bid', keyword_id: '8001', revision: 2 })
    await page.getByRole('button', { name: 'Approva in prova' }).click()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    expect(JSON.parse(calls[2].body)).toEqual({ token: 'server-token' })
    await page.getByRole('tab', { name: 'Registro' }).click()
    await page.getByRole('button', { name: 'Annulla operazione' }).click()
    expect(calls).toHaveLength(3)
    await page.getByRole('button', { name: 'Conferma annullamento' }).click()
    await expect(page.getByText('Nessuna operazione registrata.')).toBeVisible()
    expect(JSON.parse(calls[3].body)).toEqual({ id: 'event-1' })
    expect(calls.every(call => call.url.includes(`${path}/${account}/900001/`) && call.url.endsWith('?demo=true'))).toBe(true)
    await check()
  })

  test('mobile hourly metrics, overnight bid adjustment, disabling and resume on a paused campaign', async ({ page }, info) => {
    await page.setViewportSize({ width: 390, height: 844 })
    const { calls, check } = await setup(page)
    await demo(page)
    await page.screenshot({ path: info.outputPath('mobile.png'), fullPage: true })
    await check()
    await page.getByRole('tab', { name: 'Fasce orarie' }).click()
    await page.getByRole('button', { name: /^Ore 19:00/ }).click()
    await expect(page.getByText('19:00 – 20:00')).toBeVisible()
    await expect(page.getByRole('combobox', { name: 'Inizio', exact: true })).toHaveValue('0')
    await expect(page.getByRole('combobox', { name: 'Fine', exact: true })).toHaveValue('2')
    await page.getByRole('combobox', { name: 'Inizio', exact: true }).selectOption('23')
    await page.getByRole('button', { name: 'Dom', exact: true }).click()
    await page.getByRole('combobox', { name: 'Azione', exact: true }).selectOption('bid')
    await page.getByRole('combobox', { name: 'Parola chiave', exact: true }).selectOption('8002')
    await page.getByLabel('Variazione (±15%)').fill('0')
    const verify = page.getByRole('button', { name: 'Verifica regola' })
    await expect(verify).toBeDisabled()
    await page.getByLabel('Variazione (±15%)').fill('-12')
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: info.outputPath('hours.png'), fullPage: true })
    await check()
    await verify.click()
    await expect(page.getByRole('dialog')).toBeVisible()
    expect(JSON.parse(calls[0].body).rule).toEqual({ action: 'bid', keyword_id: '8002', start_hour: 23, end_hour: 2,
      weekdays: [0, 1, 2, 3, 4, 5], percent: -12 })
    await page.getByRole('button', { name: 'Approva in prova' }).click()
    await page.getByRole('button', { name: 'Disattiva regola' }).click()
    await page.getByRole('button', { name: 'Approva in prova' }).click()
    await expect(verify).toBeVisible()
    expect(JSON.parse(calls[2].body).kind).toBe('disable')
    await page.getByRole('combobox', { name: 'Campagna' }).selectOption(paused.id)
    await page.getByRole('tab', { name: 'Fasce orarie' }).click()
    await expect(page.getByRole('combobox', { name: 'Azione', exact: true })).toHaveValue('resume')
    await verify.click()
    await expect(page.getByRole('dialog')).toBeVisible()
    expect(JSON.parse(calls[4].body).rule).toMatchObject({ action: 'resume', start_hour: 0, end_hour: 2, percent: 0 })
    await check()
  })

  test('admin imports raw JSON only after confirmation and switches scope safely', async ({ page }) => {
    const { calls, check } = await setup(page)
    const download = page.waitForEvent('download')
    await page.getByText('Scarica schema JSON').click()
    expect((await download).suggestedFilename()).toBe('schema-amazon-ads.json')
    const body = '{"id":9007199254740993}'
    await page.locator('input[type=file]').setInputFiles({ name: 'ads.json', mimeType: 'application/json', buffer: Buffer.from(body) })
    await expect(page.getByRole('dialog')).toContainText('ads.json')
    expect(calls).toHaveLength(0)
    await page.getByRole('button', { name: 'Conferma importazione' }).click()
    await expect(page.getByText('Dati Ads importati.')).toBeVisible()
    expect(calls[0].body).toBe(body)
    expect(calls[0].url).toContain(`${path}/${account}/900001/evidence?revision=1`)
    await demo(page)
    await page.getByRole('combobox', { name: 'Account' }).selectOption(second)
    await expect(page.getByText(/Nessuna campagna disponibile/)).toBeVisible()
    await expect(page.getByRole('button', { name: /Valuta offerta/ })).toHaveCount(0)
    await check()
  })

  test('read-only access prevents edits', async ({ page }) => {
    const { calls, check } = await setup(page, { readOnly: true })
    await expect(page.locator('input[type=file]')).toHaveCount(0)
    await demo(page)
    await expect(page.getByLabel('Metrica')).toBeDisabled()
    await expect(page.getByRole('button', { name: /Valuta offerta/ }).first()).toBeDisabled()
    await page.getByRole('tab', { name: 'Fasce orarie' }).click()
    await expect(page.getByRole('button', { name: 'Verifica regola' })).toBeDisabled()
    expect(calls).toHaveLength(0)
    await check()
  })

  test('missing hourly data blocks only rules and privacy masks campaign names', async ({ page }) => {
    const { calls, check } = await setup(page, { noHours: true })
    await demo(page)
    await page.getByRole('switch', { name: 'Maschera identificativi campagna' }).click()
    await expect(page.getByRole('combobox', { name: 'Campagna' })).not.toContainText(campaign.name)
    await expect(page.getByRole('button', { name: /Valuta offerta/ }).first()).toBeEnabled()
    await page.getByRole('tab', { name: 'Fasce orarie' }).click()
    await expect(page.getByText(/168 ore consecutive/)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Verifica regola' })).toBeDisabled()
    expect(calls).toHaveLength(0)
    await check()
  })

  for (const expired of [true, false]) {
    test(expired ? 'expired preview cannot be approved' : 'server conflict prevents repeated approval', async ({ page }) => {
      const { calls, check } = await setup(page, { expired, conflict: !expired })
      await demo(page)
      await page.getByRole('button', { name: /Valuta offerta/ }).first().click()
      const approve = page.getByRole('button', { name: 'Approva in prova' })
      if (!expired) await approve.click()
      await expect(page.getByRole('alert')).toContainText(expired ? 'Proposta scaduta' : 'Anteprima non più valida.')
      await expect(approve).toBeDisabled()
      expect(calls).toHaveLength(expired ? 1 : 2)
      await check()
    })
  }
})
