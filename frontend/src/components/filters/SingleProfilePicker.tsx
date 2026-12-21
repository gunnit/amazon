import { useTranslation } from '@/i18n'
import { selectedProfiles, type ReportingAccount } from '@/lib/reportingAccounts'

interface Props {
  options: ReportingAccount[]
  label: string
  placeholder: string
  value: string | undefined
  initialIds: string[]
  onChange: (id: string) => void
}

// These reports require exactly one physical profile. Selecting the group
// clears the previous profile until a country is explicitly chosen.
export function SingleProfilePicker({ options, label, placeholder, value, initialIds, onChange }: Props) {
  const { t } = useTranslation()
  const group = options.find(option => option.profiles.length > 1)
  const selected = value === undefined ? initialIds : value ? [value] : []
  const grouped = group && (value === '' ||
    (selected.length > 0 && selectedProfiles(group, selected).length === selected.length))
  const id = selected.length === 1 && options.some(option => selectedProfiles(option, selected).length)
    ? selected[0] : ''
  const className = 'h-10 min-w-0 max-w-full rounded-md border bg-background px-3 text-sm'

  return (
    <>
      <label className="grid min-w-0 max-w-full gap-1 text-xs font-medium">
        {label}
        <select className={className} value={grouped ? 'group' : id}
          onChange={event => onChange(event.target.value === 'group' ? '' : event.target.value)}>
          <option value="" disabled>{placeholder}</option>
          {options.map(option => (
            <option key={option.profiles[0].id} value={option.profiles.length > 1 ? 'group' : option.profiles[0].id}>
              {option.profiles.length > 1 ? option.name : `${option.name} · ${option.profiles[0].marketplace_country}`}
            </option>
          ))}
        </select>
      </label>
      {grouped && (
        <label className="grid min-w-0 max-w-full gap-1 text-xs font-medium">
          {t('filter.accountCountry', { name: group.name })}
          <select className={className} value={id} onChange={event => onChange(event.target.value)}>
            <option value="" disabled>{t('filter.chooseCountry')}</option>
            {group.profiles.map(profile => (
              <option key={profile.id} value={profile.id}>
                {t(`marketplace.${profile.marketplace_country}`)}
              </option>
            ))}
          </select>
        </label>
      )}
    </>
  )
}
