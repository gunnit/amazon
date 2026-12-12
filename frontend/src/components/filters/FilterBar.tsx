import { RotateCcw } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'

interface FilterBarProps {
  children: React.ReactNode
  onReset?: () => void
  showReset?: boolean
}

export function FilterBar({ children, onReset, showReset = true }: FilterBarProps) {
  const { t } = useTranslation()
  return (
    <div className="flex min-w-0 max-w-full flex-wrap items-center gap-3">
      {children}
      {showReset && onReset && (
        <Button variant="ghost" size="sm" onClick={onReset} className="h-9 text-xs text-muted-foreground">
          <RotateCcw className="mr-1.5 h-3 w-3" />
          {t('common.reset')}
        </Button>
      )}
    </div>
  )
}
