import { useContext } from 'react'
import { ExternalLink, Target } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useTranslation } from '@/i18n'
import { ResearchMarketplace, isUsablePrice } from '@/lib/market-research'
import { AMAZON_STORES } from '@/lib/amazonStores'
import ProductMetrics from './ProductMetrics'
import type { MarketSearchResult } from '@/types'

interface ProductDetailDialogProps {
  demo?: boolean
  product: MarketSearchResult | null
  rows: MarketSearchResult[]
  open: boolean
  onClose: () => void
  onSelectAsReference?: (product: MarketSearchResult) => void
  averagePrice: number | null
  averageBsr: number | null
}

function formatDiff(
  value: number,
  avg: number,
  lowerIsBetter: boolean,
  t: (key: string, vars?: Record<string, string | number>) => string,
): { text: string; color: string } {
  const pct = Math.round(((value - avg) / avg) * 100)
  const isGood = lowerIsBetter ? pct < 0 : pct > 0

  if (Math.abs(pct) < 3) {
    return { text: t('marketResearch.closeToAverage'), color: 'text-muted-foreground' }
  }

  return {
    text: `${Math.abs(pct)}% ${
      pct > 0 ? t('marketResearch.aboveMarketAverage') : t('marketResearch.belowMarketAverage')
    }`,
    color: isGood
      ? 'text-emerald-600 dark:text-emerald-400'
      : 'text-red-600 dark:text-red-400',
  }
}

export default function ProductDetailDialog({
  product,
  demo,
  rows,
  open,
  onClose,
  onSelectAsReference,
  averagePrice,
  averageBsr,
}: ProductDetailDialogProps) {
  const marketplace = useContext(ResearchMarketplace)
  const { t } = useTranslation()

  if (!product) return null

  const country = marketplace?.toUpperCase()
  const store = AMAZON_STORES[country === 'GB' ? 'UK' : country || '']
  const priceDiff = product.price != null && !product.price_unreliable && isUsablePrice(product.price, rows) && averagePrice != null
    ? formatDiff(product.price, averagePrice, true, t)
    : null

  const bsrDiff = product.bsr != null && averageBsr != null
    ? formatDiff(product.bsr, averageBsr, true, t)
    : null

  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose() }}>
      <DialogContent aria-describedby={undefined} className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Target className="h-5 w-5 text-primary" />
            {t('marketTracker.productDetail')}
          </DialogTitle>
        </DialogHeader>

        <div className="space-y-4">
          {/* ASIN */}
          <div>
            <p className="text-xs text-muted-foreground mb-0.5">{t('marketResearch.asin')}</p>
            <p className="font-mono text-sm font-medium">{product.asin}</p>
          </div>

          {/* Title */}
          {product.title && (
            <div>
              <p className="text-xs text-muted-foreground mb-0.5">{t('marketResearch.title2')}</p>
              <p className="text-sm">{product.title}</p>
            </div>
          )}

          {/* Brand & Category */}
          <div className="flex gap-2 flex-wrap">
            {product.brand && (
              <Badge variant="outline">{product.brand}</Badge>
            )}
            {product.category && (
              <Badge variant="secondary">{product.category}</Badge>
            )}
          </div>

          <ProductMetrics
            product={product}
            rows={rows}
            priceNote={priceDiff && <p className={`text-xs font-normal ${priceDiff.color}`}>{priceDiff.text}</p>}
            bsr={(
              <div className="rounded-lg border p-3 space-y-1">
                <dt className="text-xs text-muted-foreground">{t('marketResearch.bsr')}</dt>
                <dd className="text-lg font-bold">
                  {product.bsr != null ? product.bsr.toLocaleString() : t('marketResearch.noData')}
                  {bsrDiff && <p className={`text-xs font-normal ${bsrDiff.color}`}>{bsrDiff.text}</p>}
                </dd>
              </div>
            )}
          />

          {/* Actions */}
          <div className="flex flex-wrap gap-2 pt-2">
            {onSelectAsReference && <Button
              className="flex-1"
              onClick={() => {
                onSelectAsReference(product)
                onClose()
              }}
            >
              <Target className="mr-2 h-4 w-4" />
              {t('marketTracker.selectAsReference')}
            </Button>}
            {!demo && store && /^[A-Z0-9]{10}$/i.test(product.asin) && <Button
              variant="outline"
              asChild
            >
              <a
                href={`https://www.${store}/dp/${product.asin}`}
                target="_blank"
                rel="noopener noreferrer"
              >
                <ExternalLink className="mr-2 h-4 w-4" />
                {t('marketTracker.openOnAmazon')}
              </a>
            </Button>}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  )
}
