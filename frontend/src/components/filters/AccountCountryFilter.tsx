import { useState } from 'react'
import { ChevronDown, Globe } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { useTranslation } from '@/i18n'
import { selectedProfiles, withProfiles, type ReportingAccount } from '@/lib/reportingAccounts'

interface Props {
  option: ReportingAccount
  ids: string[]
  onChange: (ids: string[]) => void
}

export function AccountCountryFilter({ option, ids, onChange }: Props) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const selected = selectedProfiles(option, ids)
  if (option.profiles.length < 2 || !selected.length) return null

  const all = selected.length === option.profiles.length
  const title = t('filter.accountCountry', { name: option.name })
  const label = all
    ? t('filter.allCountries')
    : selected.length === 1
      ? t(`marketplace.${selected[0].marketplace_country}`)
      : selected.map(profile => profile.marketplace_country).join(', ')
  const mixed = selected.length !== ids.length

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button variant="outline" size="sm" className="h-9 max-w-full text-sm" aria-label={`${title}, ${label}`}>
          <Globe className="mr-2 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <span className="truncate">{mixed ? `${option.name} · ${label}` : label}</span>
          <ChevronDown className="ml-2 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        </Button>
      </PopoverTrigger>
      <PopoverContent align="start" aria-label={title} className="w-64 p-2">
        <div className="px-2 py-1 text-xs font-medium text-muted-foreground">{title}</div>
        <Button variant="ghost" size="sm" className="mb-1 w-full justify-start px-2 aria-pressed:bg-accent"
          aria-pressed={all} onClick={() => {
            onChange(withProfiles(option, ids, option.profiles))
            setOpen(false)
          }}>
          <Globe className="mr-2 h-4 w-4" />
          {t('filter.allCountries')}
        </Button>
        <div className="border-t pt-1">
          {option.profiles.map(profile => {
            const checked = selected.includes(profile)
            const country = t(`marketplace.${profile.marketplace_country}`)
            // An empty list means all clients. Never let the last country
            // checkbox inadvertently broaden a report to every client.
            const last = checked && selected.length === 1
            return (
              <div key={profile.id} className="flex items-center rounded-sm hover:bg-accent">
                <label className="flex flex-1 cursor-pointer items-center gap-2 p-2 text-sm">
                  <Checkbox checked={checked} disabled={last} aria-label={country}
                    onCheckedChange={() => {
                      const next = option.profiles.filter(p => p === profile ? !checked : selected.includes(p))
                      if (next.length) onChange(withProfiles(option, ids, next))
                    }} />
                  {country}
                  <span className="text-xs text-muted-foreground">{profile.marketplace_country}</span>
                </label>
                <Button variant="ghost" size="sm" className="text-xs text-primary" disabled={last}
                  aria-label={t('filter.onlyCountry', { country })} onClick={() => {
                    onChange(withProfiles(option, ids, [profile]))
                    setOpen(false)
                  }}>
                  {t('filter.only')}
                </Button>
              </div>
            )
          })}
        </div>
      </PopoverContent>
    </Popover>
  )
}
