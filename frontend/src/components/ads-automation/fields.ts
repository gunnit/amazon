export const selectStyle = 'mt-1 h-10 w-full min-w-0 truncate rounded-md border border-input bg-background px-2 text-sm font-normal text-foreground focus:ring-2 focus:ring-ring disabled:opacity-70'

export function localDate(value: string, timezone: string) {
  return new Date(value).toLocaleString('it-IT', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: timezone,
  })
}
