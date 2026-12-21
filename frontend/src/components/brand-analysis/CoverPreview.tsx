import { Presentation } from 'lucide-react'
import { useTranslation } from '@/i18n'

// Match the deck's CoverBlock, ProspectCoverBlock and DeckTheme footer strip.
// Only the cover is illustrated. Metrics must come from the finished analysis.
export function CoverPreview({ brand, language, prospect }: {
  brand: string
  language: 'it' | 'en'
  prospect: boolean
}) {
  const { t } = useTranslation()
  const it = language === 'it'
  const subject = brand.trim() || (it ? 'Il tuo brand' : 'Your brand')
  return (
    <aside className="hidden flex-col items-center justify-center gap-4 rounded-r-xl border-l bg-muted/40 p-8 xl:flex"
      style={{ backgroundImage: 'radial-gradient(hsl(var(--muted-foreground) / .16) 0.7px, transparent 0.8px)', backgroundSize: '12px 12px' }}>
      <div className="w-full max-w-[324px]">
        <div className="relative mb-6 aspect-video rounded-md border bg-card shadow-md">
          <div className="absolute inset-x-3 -bottom-2 h-4 rounded-b-md border bg-card shadow-sm" />
          <div className="absolute inset-x-1.5 -bottom-1 h-4 rounded-b-md border bg-card" />
          <div className="absolute inset-0 flex flex-col justify-center overflow-hidden rounded-[5px] bg-[#cc0100] px-[8%] text-white [container-type:inline-size]">
            {prospect ? (
              <>
                <p className="mb-[3cqw] text-[2.3cqw] font-medium tracking-widest">{it ? 'ANALISI DI SCENARIO' : 'SCENARIO ANALYSIS'}</p>
                <p className="line-clamp-2 break-words text-[6cqw] font-bold leading-tight">{subject} {it ? 'su Amazon.it' : 'on Amazon'}</p>
                <p className="mt-[2cqw] text-[2.8cqw]">{it ? 'Posizionamento, assortimento e offerta osservata' : 'Positioning, assortment and observed offer'}</p>
              </>
            ) : (
              <div className="text-center">
                <p className="line-clamp-2 break-words text-[7cqw] font-bold uppercase leading-tight">{subject} {it ? 'su Amazon' : 'on Amazon'}</p>
                <p className="mt-[3cqw] text-[3cqw]">{it ? 'Analisi di mercato e strategia di crescita' : 'Market analysis and growth strategy'}</p>
              </div>
            )}
            <div aria-hidden className="absolute inset-x-0 bottom-0 flex h-[3%]">
              {['#cc0100', '#817172', '#42b3af', '#21647e', '#2f4250', '#444f49', '#d69e15'].map((color, index) =>
                <span key={color} style={{ backgroundColor: color, width: index === 1 ? '10%' : '15%' }} />)}
            </div>
          </div>
        </div>
        <p className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
          <Presentation className="size-4" /> {t('brandAnalysis.preview')}
          <span className="ml-auto font-mono">PPTX · {language.toUpperCase()}</span>
        </p>
      </div>
    </aside>
  )
}
