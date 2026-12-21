// Exercise the production form helpers without browser state or a live API.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { transformSync } from 'esbuild'

const source = readFileSync(new URL('../src/lib/alertForm.ts', import.meta.url), 'utf8')
const { code } = transformSync(source, { loader: 'ts', format: 'esm' })
const { matchesRulePreview, recipientList, submittedNumber } =
  await import(`data:text/javascript;base64,${Buffer.from(code).toString('base64')}`)

assert.equal(submittedNumber('0', 10), 0)
assert.equal(submittedNumber('0', 90), 0)
assert.equal(submittedNumber('', 90), 90)
assert.deepEqual(recipientList(' ,  , '), [])
assert.deepEqual(recipientList('First@example.com, first@example.com'), ['first@example.com'])
const preview = { name: 'Test', alert_type: 'low_stock', conditions: { threshold: 0 }, notification_emails: [] }
assert.equal(matchesRulePreview({ ...preview, conditions: { threshold: 0, recovery_buffer: 2 } }, preview), true)
assert.equal(matchesRulePreview({ ...preview, notification_emails: ['old@example.com'] }, preview), false)
assert.equal(matchesRulePreview({ ...preview, conditions: { threshold: 10 } }, preview), false)
assert.equal(matchesRulePreview({ ...preview, alert_type: 'bsr_drop' }, preview), false)
console.log('Alert form checks passed')
