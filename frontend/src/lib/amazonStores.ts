// Only the supported stores can be used as link destinations.
export const AMAZON_STORES: Record<string, string> = {
  IT: 'amazon.it', DE: 'amazon.de', FR: 'amazon.fr', ES: 'amazon.es', UK: 'amazon.co.uk',
  NL: 'amazon.nl', SE: 'amazon.se', PL: 'amazon.pl', TR: 'amazon.com.tr', BE: 'amazon.com.be',
  US: 'amazon.com', CA: 'amazon.ca', MX: 'amazon.com.mx', BR: 'amazon.com.br',
  JP: 'amazon.co.jp', AU: 'amazon.com.au', IN: 'amazon.in', AE: 'amazon.ae', SG: 'amazon.sg',
}

export function asinFromAmazonUrl(value: string): string | undefined {
  if (!/^(?:https?:\/\/)?(?:www\.|m\.)?amazon\./i.test(value)) return
  try {
    const url = new URL(/^https?:/i.test(value) ? value : 'https://' + value)
    const domain = url.hostname.replace(/^(www|m)\./, '')
    if (!Object.values(AMAZON_STORES).includes(domain)) return
    return url.pathname.match(/\/(?:dp|gp\/product)\/([a-z0-9]{10})(?:\/|$)/i)?.[1].toUpperCase()
  } catch {
    return
  }
}
