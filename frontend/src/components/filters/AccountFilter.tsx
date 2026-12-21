import { useQuery } from '@tanstack/react-query'
import { ChevronDown, Building2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Checkbox } from '@/components/ui/checkbox'
import { Badge } from '@/components/ui/badge'
import { accountsApi } from '@/services/api'
import { QueryError } from '@/components/QueryError'
import { useFilterStore } from '@/store/filterStore'
import { useTranslation } from '@/i18n'
import type { AmazonAccount } from '@/types'
import { reportingAccounts, selectedProfiles, withProfiles } from '@/lib/reportingAccounts'
import { AccountCountryFilter } from './AccountCountryFilter'

export function AccountFilter({ onSelectionChange }: { onSelectionChange?: () => void } = {}) {
  const { accountIds, setAccountIds } = useFilterStore()
  const { t } = useTranslation()
  const { data: accounts, isLoading, isError, refetch } = useQuery<AmazonAccount[]>({
    queryKey: ['accounts'],
    queryFn: () => accountsApi.list(),
  })

  return (
    <AccountPicker accounts={accounts} ids={accountIds} onChange={ids => {
      setAccountIds(ids)
      onSelectionChange?.()
    }}>
      {isError ? <QueryError message={t('accounts.loadFailed')} retry={refetch} />
        : isLoading ? <p className="text-sm">{t('common.loading')}</p> : null}
    </AccountPicker>
  )
}

interface AccountPickerProps {
  accounts?: AmazonAccount[]
  ids: string[]
  onChange: (ids: string[]) => void
  disabled?: boolean
  children?: React.ReactNode
}

// Export drafts use the same choices without changing the page's filters.
export function AccountPicker({ accounts = [], ids, onChange, disabled, children }: AccountPickerProps) {
  const { t } = useTranslation()
  const options = reportingAccounts(accounts)
  const selected = options.filter(option => selectedProfiles(option, ids).length)
  const unknown = ids.filter(id => !accounts.some(account => account.id === id))
  const count = selected.length + unknown.length
  const label = !count
    ? t('filter.allAccounts')
    : count === 1 ? selected[0]?.name || '1 account' : t('filter.nAccounts', { n: count })

  return (
    <>
      <Popover>
        <PopoverTrigger asChild>
          <Button variant="outline" size="sm" disabled={disabled} className="h-9 max-w-full text-sm">
            <Building2 className="mr-2 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
            <span className="truncate">{label}</span>
            <ChevronDown className="ml-2 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          </Button>
        </PopoverTrigger>
        <PopoverContent className="w-72 space-y-3 p-3" align="start">
          <div className="flex items-center justify-between">
            <span className="text-sm font-medium">{t('filter.accounts')}</span>
            {count > 0 && (
              <button className="text-xs text-muted-foreground hover:text-foreground" onClick={() => onChange([])}>
                {t('common.clear')}
              </button>
            )}
          </div>
          {['seller', 'vendor'].map(type => {
            const rows = options.filter(option => option.profiles[0].account_type === type)
            if (!rows.length) return null
            return (
              <div key={type} className="space-y-1">
                <p className="px-1 text-[10px] font-semibold uppercase tracking-wide text-muted-foreground">
                  {t(type === 'seller' ? 'filter.sellerGroup' : 'filter.vendorGroup')}
                </p>
                {rows.map(option => (
                  <label key={option.profiles[0].id} className="flex cursor-pointer items-center gap-2 rounded-sm px-1 py-2 hover:bg-accent">
                    <Checkbox
                      aria-label={option.profiles.length > 1 ? option.name : undefined}
                      checked={selected.includes(option)}
                      onCheckedChange={checked => onChange(withProfiles(option, ids, checked ? option.profiles : []))}
                    />
                    <span className="flex-1 truncate text-sm">{option.name}</span>
                    <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                      {option.profiles.map(profile => profile.marketplace_country).join(' · ')}
                    </Badge>
                  </label>
                ))}
              </div>
            )
          })}
          {children || (!accounts.length && (
            <p className="py-2 text-xs text-muted-foreground">{t('filter.noAccountsFound')}</p>
          ))}
        </PopoverContent>
      </Popover>
      {!disabled && selected.map(option => (
        <AccountCountryFilter key={option.profiles[0].id} option={option} ids={ids} onChange={onChange} />
      ))}
    </>
  )
}
