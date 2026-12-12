import { AlertCircle } from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { useTranslation } from '@/i18n'

export function QueryError({ message, retry }: { message: string; retry: () => void }) {
  const { t } = useTranslation()
  return (
    <Alert variant="destructive">
      <AlertCircle className="h-4 w-4" />
      <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
        {message}
        <Button size="sm" variant="outline" onClick={retry}>{t('common.retry')}</Button>
      </AlertDescription>
    </Alert>
  )
}
