import { useState } from 'react'
import { Download, Upload } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'
import { downloadBlob, formatCurrency } from '@/lib/utils'
import type { DemoItem } from '@/lib/demoSales'

const header = 'SKU;ASIN;EUR'
const price = (cents: number) => formatCurrency(cents / 100)

function parsePrices(text: string, products: DemoItem[]) {
  const [first, ...lines] = text.trim().split(/\r?\n/)
  if (first !== header || !lines.length) return null
  const result = new Map<string, number>()
  for (const line of lines) {
    const fields = line.split(';')
    const [sku, asin, amount] = fields
    if (fields.length !== 3 || !products.some(p => p.sku === sku && p.asin === asin)
      || result.has(sku) || !/^\d{1,4}([,.]\d{1,2})?$/.test(amount)) return null
    const cents = Math.round(Number(amount.replace(',', '.')) * 100)
    if (!cents) return null
    result.set(sku, cents)
  }
  return result
}

export function CatalogPreview({ products }: { products: DemoItem[] }) {
  const { language } = useTranslation()
  const it = language === 'it'
  const [preview, setPreview] = useState<Map<string, number> | null>(null)
  const [error, setError] = useState(false)
  const [reviewed, setReviewed] = useState(false)
  const [loading, setLoading] = useState(false)
  const changes = products.filter(p => preview?.has(p.sku) && preview.get(p.sku) !== p.price)
  const exportPrices = () => {
    const csv = [header, ...products.map(p => [p.sku, p.asin, (p.price / 100).toFixed(2).replace('.', ',')].join(';'))]
    downloadBlob(new Blob(['\uFEFF' + csv.join('\r\n')], { type: 'text/csv;charset=utf-8' }), 'Nuvella-DEMO-prezzi-IT.csv')
  }
  const inspect = async (file: File) => {
    setLoading(true)
    setReviewed(false)
    setPreview(null)
    try {
      const parsed = file.size <= 65536 ? parsePrices(await file.text(), products) : null
      setError(!parsed)
      setPreview(parsed)
    } catch {
      setError(true)
    } finally {
      setLoading(false)
    }
  }
  return (
    <section className="space-y-4 rounded-lg border bg-card p-5">
      <h2 className="text-base font-semibold">{it ? 'Aggiornamento massivo dei prezzi' : 'Bulk price update'}</h2>
      <p className="max-w-3xl text-sm text-muted-foreground">
        {it ? 'Scarica il modello, modifica la colonna EUR e carica il CSV per controllare le variazioni. La prova resta nel browser e non invia modifiche ad Amazon.'
          : 'Download the template, edit the EUR column and load the CSV to compare prices. This preview stays in the browser and sends no updates to Amazon.'}
      </p>
      <div className="flex flex-wrap gap-2 print:hidden">
        <Button variant="outline" onClick={exportPrices}><Download className="mr-2 size-4" />{it ? 'Scarica modello CSV' : 'Download CSV template'}</Button>
        <label className="relative flex h-10 cursor-pointer items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground focus-within:ring-2">
          <Upload className="mr-2 size-4" />{it ? 'Carica anteprima' : 'Load preview'}
          <input type="file" disabled={loading} accept=".csv" className="sr-only" onChange={e => {
            const file = e.target.files?.[0]
            e.target.value = ''
            if (file) void inspect(file)
          }} />
        </label>
        <Button variant="secondary" disabled={loading} onClick={() => {
          setPreview(new Map(products.slice(0, 2).map(p => [p.sku, p.price - 100])))
          setError(false)
          setReviewed(false)
        }}>{it ? 'Prova con due variazioni' : 'Try two price changes'}</Button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">
        {it ? 'Controlla il CSV. Usa il modello della categoria selezionata, un prezzo positivo e una sola riga per SKU. Massimo 64 KB.'
          : 'Check the CSV. Use the selected category template, positive prices and one row per SKU. Maximum 64 KB.'}
      </p>}
      {preview && <div className="rounded-md border p-4 text-sm">
        <p className="font-medium" role="status">{it ? 'Prezzi modificati' : 'Changed prices'} · {changes.length} / {preview.size}</p>
        {changes.map(p => <div className="mt-2 flex flex-wrap justify-between gap-2" key={p.asin}>
          <span>{p.title} · {p.sku}</span><span className="tabular-nums">{price(p.price)} → {price(preview.get(p.sku)!)}</span>
        </div>)}
        <div className="mt-4 flex flex-wrap items-center gap-3">
          {reviewed ? <p role="status" className="font-medium text-teal-700 dark:text-teal-300">
            {it ? 'Revisione simulata completata. Nessun prezzo pubblicato.' : 'Demo review complete. No prices published.'}
          </p> : <Button size="sm" disabled={!changes.length} onClick={() => setReviewed(true)}>
            {it ? 'Simula approvazione' : 'Simulate approval'}
          </Button>}
          <Button size="sm" variant="outline" onClick={() => setPreview(null)}>{it ? 'Annulla' : 'Cancel'}</Button>
        </div>
      </div>}
    </section>
  )
}
