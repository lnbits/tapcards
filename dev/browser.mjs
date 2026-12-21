import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const { chromium } = createRequire(
  process.env.LNBITS_CORE_PATH + '/package.json',
)('playwright')
const config = createRequire(import.meta.url)('../config.json')
const { BASE_URL: base, ADMIN_TOKEN: token, ENTRY_ID: id } = process.env
assert.equal(new URL(base).hostname, '127.0.0.1')
const browser = await chromium.launch()
const errors = []

async function visit(path, width, owner, exercise) {
  const context = await browser.newContext({
    viewport: { width, height: width === 390 ? 844 : 960 },
  })
  try {
    if (owner)
      await context.addCookies([
        { name: 'cookie_access_token', value: token, url: base },
        { name: 'is_lnbits_user_authorized', value: 'true', url: base },
      ])
    await context.route('**/*', (route) =>
      new URL(route.request().url()).origin === base
        ? route.continue()
        : route.abort(),
    )
    const page = await context.newPage()
    page.setDefaultTimeout(20000)
    await page.addInitScript(() => {
      if (window === window.top)
        localStorage.setItem('lnbits.disclaimerShown', 'true')
    })
    page.on('pageerror', (err) => errors.push(err.message))
    page.on('console', (msg) => {
      if (/content security policy|violates.*directive/i.test(msg.text()))
        errors.push(msg.text())
    })
    await page.goto(base + path + '?dark=' + (width === 390))
    const frame = page.frameLocator('iframe.wasm-extension-frame')
    await exercise(frame, width, page)
    await frame
      .locator('body')
      .evaluate(() => document.fonts.ready.then(() => true))
    assert.ok(
      await frame
        .locator('html')
        .evaluate((el) => el.scrollWidth <= el.clientWidth + 1),
      'Horizontal overflow at ' + width,
    )
    assert.equal(await frame.getByRole('alert').count(), 0)
    if (process.env.SCREENSHOTS)
      await page.screenshot({
        path: 'dist/' + (owner ? 'owner' : 'public') + '-' + width + '.png',
      })
  } finally {
    await context.close()
  }
}

async function management(frame, width, page) {
  await frame.getByText('Fixture', { exact: true }).first().waitFor()
  await frame.getByText('Export this page as CSV').click()
  await frame.getByRole('button', { name: 'Export cards' }).click()
  await page.getByText('Download CSV?', { exact: true }).waitFor()
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await frame.getByText('Export this page as CSV').click()
  const fixture = frame.locator('section').filter({
    has: frame.getByRole('heading', { name: 'Fixture', exact: true }),
  })
  await fixture.getByText('Used or reserved today · 34.001 sats').waitFor()
  await fixture.getByRole('button', { name: 'View transactions' }).click()
  await frame.getByText('Card · Fixture', { exact: true }).waitFor()
  await frame.getByLabel('Filter this page').selectOption('unresolved')
  await frame
    .getByText('withdrawal · reserved', { exact: true })
    .first()
    .waitFor()
  assert.equal(
    await frame.getByText('withdrawal · claimed', { exact: true }).count(),
    0,
  )
  await frame.getByLabel('Filter this page').selectOption('withdrawal')
  await frame.getByText('2.001 sats', { exact: true }).waitFor()
  await frame.getByRole('button', { name: 'All cards' }).click()
  await frame.getByLabel('Filter this page').selectOption('')
  await fixture.getByRole('button', { name: 'Pause', exact: true }).click()
  await fixture.getByRole('button', { name: 'Resume', exact: true }).click()
  await fixture.getByRole('button', { name: 'Pause', exact: true }).waitFor()
  await frame.getByText('New card', { exact: true }).click()
  const form = frame.locator('details').filter({ hasText: 'New card' }).first()
  const title = 'Encrypted import ' + width
  await form.locator('[name=title]').fill(title)
  await form
    .locator('[name=uid]')
    .fill(width === 390 ? '11223344556689' : '11223344556688')
  await form.locator('[name=limit]').fill('2.001')
  await form.locator('[name=daily]').fill('5.025')
  let imported = false,
    plaintext = false
  page.on('request', (req) => {
    if (req.method() !== 'POST' || !req.url().endsWith('/manage')) return
    const body = req.postDataJSON()
    if (body.action === 'import' && body.ciphertext) imported = true
    if (body.k0 || body.k1 || body.k2) plaintext = true
  })
  // Generate disposable key material inside the fixture. Never transfer it
  // to Playwright, test output, screenshots or the process environment.
  await form.locator('input[type=password]').evaluateAll((inputs) => {
    for (const input of inputs) {
      input.value = crypto.randomUUID().replaceAll('-', '')
    }
  })
  await form.getByRole('button', { name: 'Create', exact: true }).click()
  await frame.getByRole('heading', { name: title, exact: true }).waitFor()
  assert.ok(imported && !plaintext)
  assert.ok(
    await form
      .locator('input[type=password]')
      .evaluateAll((inputs) => inputs.every((i) => !i.value)),
  )
  const importedCard = frame
    .locator('section')
    .filter({ has: frame.getByRole('heading', { name: title, exact: true }) })
  await importedCard
    .getByText('2.001 sats per tap · 5.025 sats per UTC day')
    .waitFor()
  await importedCard.getByRole('button', { name: 'Pause', exact: true }).click()
  await importedCard.getByText('Provision test card').click()
  await importedCard
    .getByRole('button', { name: 'Show UID POST data' })
    .waitFor()
}

async function customer(frame, width, page) {
  await frame.getByText('Fixture', { exact: true }).first().waitFor()
  await frame.getByLabel('Top up (sats)').fill('10')
  const submissions = []
  page.on('request', (req) => {
    if (req.method() === 'POST' && req.url().endsWith('/submit/' + id))
      submissions.push(req.postDataJSON())
  })
  await frame.getByRole('button', { name: 'Create invoice' }).click()
  await frame.getByText('Pay with Lightning').waitFor()
  await frame.getByRole('button', { name: 'Check payment' }).click()
  await frame.locator('canvas').waitFor()
  const invoice = await frame.locator('code.invoice').textContent()
  assert.ok(invoice.startsWith('ln'))
  assert.equal(submissions.length, 1)
  const { attempt } = submissions[0]
  assert.match(attempt, /^[0-9a-f]{32}$/)
  if (width === 390) {
    // Simulate a lost POST result, with only the attempt surviving reload.
    await page.evaluate(
      ({ id, attempt }) =>
        sessionStorage.setItem(
          'lnbits.ext.session.tapcards.topup.' + id,
          attempt,
        ),
      { id, attempt },
    )
  }
  await page.reload()
  await frame.getByText('Pay with Lightning').waitFor()
  assert.equal(await frame.locator('code.invoice').textContent(), invoice)
  assert.deepEqual(
    submissions,
    width === 390
      ? [
          { sats: 10, attempt },
          { attempt, recoverOnly: true },
        ]
      : [{ sats: 10, attempt }],
  )
}

try {
  for (const width of [1440, 390]) {
    const prefix = '/ext/' + config.id
    await visit(prefix, width, true, management)
    if (config.ui_routes.some((route) => route.path.includes('/p/')))
      await visit(prefix + '/p/' + id, width, false, customer)
  }
  assert.deepEqual(errors, [])
  console.log('Verified desktop and mobile LNbits frames', config.id)
} finally {
  await browser.close()
}
