'use strict'
const { h, ref, createApp } = Vue
const { call, followTheme, request } = window.portBridge
const { app, title, fields, notice } = {
  app: 'tapcards',
  title: 'Tap Cards',
  fields:
    'title description wallet:wallet uid k0:password k1:password k2:password limit:number:100 daily:number:500 counter:number:0',
  notice:
    'Use synthetic cards only. Leave all keys blank to generate a paused test card, or import personalized test keys.',
}
const origin = new URL(location.href).origin
const page = ref({}),
  busy = ref(false),
  error = ref(''),
  result = ref(null)
const view = ref('loading'),
  offset = ref(0),
  walletFilter = ref(''),
  cardFilter = ref(''),
  typeFilter = ref('')
let key, timer, sessionKey, attempt
const url = (id) => origin + '/ext/' + app + '/p/' + id
const card = (...children) => h('section', children)
const note = (text) => h('p', text)
const detail = (x) => h('pre', JSON.stringify(x, null, 2))
const qr = (value) =>
  h('div', { class: 'qr' }, [
    h(QrcodeVue.default, { value, size: 228, level: 'M' }),
  ])
async function run(fn) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    await fn()
  } catch (e) {
    error.value = e.message || 'Operation failed'
  } finally {
    busy.value = false
  }
}
const button = (label, fn) =>
  h(
    'button',
    { type: 'button', disabled: busy.value, onClick: () => run(fn) },
    label,
  )
const labels = {
  uid: 'Card UID (14 hex characters)',
  k0: 'Management key (optional)',
  k1: 'Metadata key',
  k2: 'MAC key',
  limit: 'Per tap (sats)',
  daily: 'Daily limit (sats)',
  counter: 'Last counter',
  sats: 'Top up (sats)',
  maxAmount: 'Spending cap (sats)',
}
function form(spec, submit, handler, initial = {}) {
  const inputs = spec
    .split(' ')
    .filter(Boolean)
    .map((item) => {
      const [name, kind = 'text', fallback = ''] = item.split(':')
      const options =
        kind === 'wallet'
          ? page.value.wallets
              .filter((w) => w.type === 'lightning')
              .map((w) => [w.id, w.name])
          : null
      const props = {
        name,
        type: kind,
        autocomplete: 'off',
        required: !['k0', 'k1', 'k2', 'description'].includes(name),
        value: initial[name] ?? fallback,
      }
      if (kind === 'number') props.min = name === 'counter' ? 0 : 1
      if (['limit', 'daily'].includes(name)) {
        props.step = '0.001'
        props.max = 1000000000
      }
      if (name === 'counter') props.max = 0xffffff
      if (name === 'sats') props.max = Math.floor(Number(page.value.limit))
      const input = options
        ? h(
            'select',
            { name, required: true },
            options.map(([id, text]) =>
              h('option', { value: id, selected: initial[name] === id }, text),
            ),
          )
        : h('input', props)
      return h('label', [
        labels[name] || name[0].toUpperCase() + name.slice(1),
        input,
      ])
    })
  return h(
    'div',
    {
      class: 'editor',
      onClick: (event) => {
        if (event.target.tagName !== 'BUTTON') return
        event.preventDefault()
        const node = event.currentTarget,
          values = {}
        for (const field of node.querySelectorAll('input,select')) {
          if (!field.reportValidity()) return
          if (field.name)
            values[field.name] =
              field.type === 'number' &&
              !['limit', 'daily'].includes(field.name)
                ? field.valueAsNumber
                : field.value
        }
        run(async () => {
          try {
            await handler(values)
          } finally {
            for (const input of node.querySelectorAll('input[type=password]'))
              input.value = ''
          }
        })
      },
    },
    [...inputs, h('button', { type: 'button', disabled: busy.value }, submit)],
  )
}
async function reload() {
  page.value = await call(
    '/dashboard?offset=' +
      offset.value +
      (walletFilter.value
        ? '&wallet=' + encodeURIComponent(walletFilter.value)
        : '') +
      (cardFilter.value ? '&card=' + encodeURIComponent(cardFilter.value) : ''),
  )
}
async function action(data) {
  result.value = null
  if (data.k0 || data.k1 || data.k2) {
    const { nonce, publicKey } = await call('/manage', 'POST', {
      action: 'prepare',
    })
    const sender = NostrTools.generateSecretKey()
    try {
      const shared = NostrTools.nip44.getConversationKey(sender, publicKey)
      try {
        data = {
          action: 'import',
          nonce,
          sender: NostrTools.getPublicKey(sender),
          ciphertext: NostrTools.nip44.encrypt(
            JSON.stringify({ ...data, nonce }),
            shared,
          ),
        }
      } finally {
        shared.fill(0)
      }
    } finally {
      sender.fill(0)
    }
  }
  await call('/manage', 'POST', data)
  await reload()
}
async function reconcile(id, operation = 'reconcile') {
  const seen = new Set()
  let cursor
  do {
    if (seen.has(cursor)) throw new Error('Payment history did not advance.')
    seen.add(cursor)
    const response = await call('/manage', 'POST', {
      action: operation,
      id,
      cursor,
    })
    cursor = response.cursor
  } while (cursor)
  await reload()
}

let clearKeys
if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) result.value = null
  })
}
async function program(e, wipe, format = 'standard') {
  result.value = null
  const { token } = await call('/manage', 'POST', {
    action: 'authorize',
    format,
    id: e.id,
    wipe,
  })
  const payload = await call('/manage', 'POST', {
    action: 'provision',
    id: e.id,
    format,
    [format === 'uid-post' ? 'UID' : 'uid']: e.uid,
    wipe,
    token,
  })
  if (!document.hidden) result.value = { payload }
  clearTimeout(clearKeys)
  clearKeys = setTimeout(() => {
    result.value = null
  }, 60000)
  await reload()
}
function entry(e) {
  const change = (name, data = {}) =>
    action({ action: name, id: e.id, ...data })
  return card(
    h('h2', e.title),
    note(e.description),
    note(
      'Wallet · ' +
        (page.value.wallets.find((w) => w.id === e.wallet)?.name || e.wallet),
    ),
    button('View transactions', () => {
      result.value = null
      cardFilter.value = e.id
      offset.value = 0
      return reload()
    }),
    note('UID · ' + e.uid + ' · counter ' + e.counter),
    note(e.retired ? 'Retired' : e.active ? 'Active' : 'Paused'),
    !e.retired && [
      note(e.limit + ' sats per tap · ' + e.daily + ' sats per UTC day'),
      note('Used or reserved today · ' + (e.todayMsat || 0) / 1000 + ' sats'),
      note('Remaining today · ' + (e.remainingMsat || 0) / 1000 + ' sats'),
      !e.unprovisioned &&
        !e.wipePending &&
        button(e.active ? 'Pause' : 'Resume', () => change('toggle')),
      !e.active && [
        !e.wipePending &&
          e.writerReady !== false &&
          h('details', [
            h('summary', 'Provision test card'),
            note(
              'Shows private key data for 60 seconds. Keep this screen private. Resume only after the test reader confirms programming.',
            ),
            button('Show provisioning data', () => program(e, false)),
            button('Show UID POST data', () => program(e, false, 'uid-post')),
          ]),
        h('details', { open: e.wipePending }, [
          h('summary', 'Wipe or retire card'),
          note(
            'Keep this screen private. Wipe data stays visible for 60 seconds. Once you request a wipe, the card stays paused until you retire it or generate fresh keys.',
          ),
          e.writerReady !== false &&
            button('Show wipe data', () => program(e, true)),
          e.writerReady !== false &&
            button('Show UID POST wipe data', () =>
              program(e, true, 'uid-post'),
            ),
          e.wipePending
            ? [
                note(
                  'Confirm only after your test writer completes the wipe. Both actions permanently erase the current keys.',
                ),
                button('Confirm wipe and retire', () => change('retire')),
                button('Confirm wipe and generate fresh keys', () =>
                  change('rotate'),
                ),
              ]
            : [
                note(
                  'Retiring without a wipe permanently erases the stored keys.',
                ),
                button('Retire without wipe', () => change('retire')),
              ],
        ]),
      ],
      h('details', [
        h('summary', 'Edit limits'),
        form(
          'title description limit:number daily:number',
          'Save',
          (data) => change('edit', data),
          e,
        ),
      ]),
      h('details', [
        h('summary', 'Spending permission'),
        note(
          'The wallet grant is in whole sats. The card limit remains exact in millisatoshis. Choose any higher grant explicitly.',
        ),
        form(
          'maxAmount:number:10',
          'Authorize background spending',
          async ({ maxAmount }) => {
            const permission = await request({
              action: 'permissions.request_background_payment',
              grant: {
                walletId: e.wallet,
                maxAmount,
                destinationPolicy: 'external_allowed',
              },
            })
            if (!permission.approved) throw new Error('Permission declined')
          },
          { maxAmount: Math.floor(Number(e.limit)) },
        ),
      ]),
      e.active &&
        h('details', [
          h('summary', 'Top-up page'),
          note(url(e.id)),
          qr(url(e.id)),
        ]),
    ],
  )
}
function record(o) {
  const amount = (o.claimedMsat || o.msat || 0) / 1000
  return card(
    h('strong', (o.kind || 'Tap') + ' · ' + o.status),
    note(o.id),
    note(new Date(o.created * 1000).toLocaleString()),
    note('Card · ' + o.parent),
    o.counter &&
      note(
        'Counter · ' +
          (o.previousCounter != null ? o.previousCounter + ' → ' : '') +
          o.counter,
      ),
    o.available != null &&
      note('Available at tap · ' + o.available / 1000 + ' sats'),
    o.updated &&
      note('Updated · ' + new Date(o.updated * 1000).toLocaleString()),
    o.settled &&
      note('Settled · ' + new Date(o.settled * 1000).toLocaleString()),
    o.hash && note('Incoming hash · ' + o.hash),
    amount > 0 && note(amount + ' sats'),
    o.hit && note('Refund for tap · ' + o.hit),
    o.outgoing && note('Payment hash · ' + o.outgoing),
    o.status === 'issuing' && [
      note(
        'Invoice creation was interrupted. Enter the matching incoming payment hash from this wallet.',
      ),
      button('Find original invoice', () => reconcile(o.id, 'find')),
      form('hash', 'Recover invoice', (data) =>
        action({ action: 'recover', id: o.id, ...data }),
      ),
    ],
    o.status === 'reserved' && [
      note('Payment outcome unknown. Do not retry.'),
      button('Reconcile', () => reconcile(o.id)),
    ],
    o.kind !== 'withdrawal' &&
      ['pending', 'failed'].includes(o.status) &&
      button('Check receipt', () => action({ action: 'refresh', id: o.id })),
  )
}
function exportCsv(name, columns, rows) {
  return (
    rows.length > 0 &&
    button('Export ' + name, () =>
      request({
        action: 'ui.download_csv',
        filename: 'tapcards-' + name + '.csv',
        columns,
        rows,
      }),
    )
  )
}
function exportsForPage(entries, orders) {
  const payments = (kind) =>
    orders
      .filter((o) => o.kind === kind)
      .map((o) => [
        o.id,
        o.parent,
        new Date(o.created * 1000).toISOString(),
        o.status,
        o.claimedMsat ?? o.msat ?? '',
        o.hit ?? '',
        o.counter ?? '',
        o.outgoing ?? o.hash ?? '',
      ])
  const columns = [
    'ID',
    'Card',
    'Created (UTC)',
    'Status',
    'Amount (msat)',
    'Original tap',
    'Counter',
    'Payment hash',
  ]
  return h('details', [
    h('summary', 'Export this page as CSV'),
    exportCsv(
      'cards',
      [
        'ID',
        'Name',
        'Status',
        'Counter',
        'Per tap (sats)',
        'Daily limit (sats)',
      ],
      entries.map((e) => [
        e.id,
        e.title,
        e.retired ? 'Retired' : e.active ? 'Active' : 'Paused',
        e.counter,
        e.limit,
        e.daily,
      ]),
    ),
    exportCsv('withdrawals', columns, payments('withdrawal')),
    exportCsv('refunds', columns, payments('refund')),
    exportCsv('top-ups', columns, payments('top-up')),
  ])
}
function owner() {
  const { entries, orders } = page.value
  const visible = orders.filter(
    (o) =>
      !typeFilter.value ||
      (typeFilter.value === 'unresolved'
        ? ['issuing', 'pending', 'reserved'].includes(o.status)
        : o.kind === typeFilter.value),
  )
  return [
    h('label', [
      'Wallet filter',
      h(
        'select',
        {
          value: walletFilter.value,
          disabled: busy.value,
          onChange: (event) =>
            run(async () => {
              walletFilter.value = event.target.value
              cardFilter.value = ''
              offset.value = 0
              result.value = null
              await reload()
            }),
        },
        [
          h('option', { value: '' }, 'All wallets'),
          ...page.value.wallets.map((w) =>
            h('option', { value: w.id }, w.name),
          ),
        ],
      ),
    ]),
    button('Refresh', () => {
      result.value = null
      return reload()
    }),
    offset.value > 0 &&
      button('Previous', () => {
        offset.value -= 100
        return reload()
      }),
    Math.max(entries.length, orders.length) === 100 &&
      button('Next', () => {
        offset.value += 100
        return reload()
      }),
    exportsForPage(entries, visible),
    result.value?.payload &&
      card(
        h('h2', 'Private test programmer data'),
        button('Hide', () => {
          result.value = null
        }),
        detail(result.value.payload),
      ),
    h('div', { class: 'columns' }, [
      h('div', [
        card(
          h('details', { open: !entries.length }, [
            h('summary', 'New card'),
            form(fields, 'Create', (v) =>
              action({ ...v, action: 'create', origin }),
            ),
          ]),
        ),
        ...entries.map(entry),
      ]),
      h('div', [
        h('h2', 'Transaction history'),
        cardFilter.value && [
          note(
            'Card · ' +
              (entries.find((e) => e.id === cardFilter.value)?.title ||
                cardFilter.value),
          ),
          button('All cards', () => {
            cardFilter.value = ''
            offset.value = 0
            return reload()
          }),
        ],
        h('label', [
          'Filter this page',
          h(
            'select',
            {
              value: typeFilter.value,
              onChange: (event) => {
                typeFilter.value = event.target.value
              },
            },
            [
              ['', 'All transactions'],
              ['withdrawal', 'Withdrawals'],
              ['top-up', 'Top-ups'],
              ['refund', 'Refunds'],
              ['unresolved', 'Needs review'],
            ].map(([value, label]) => h('option', { value }, label)),
          ),
        ]),
        !visible.length && note('No matching transactions on this page.'),
        ...visible.map(record),
      ]),
    ]),
  ]
}
async function poll() {
  clearTimeout(timer)
  const status = await call('/receipt/' + key)
  page.value = status
  if (status.status === 'pending') timer = setTimeout(() => run(poll), 3000)
  if (['settled', 'failed'].includes(status.status)) await remember('')
}
const remember = (value) =>
  request({ action: 'storage.session.set', key: sessionKey, value })
async function showReceipt(order) {
  key = order.id
  view.value = 'receipt'
  page.value = order
  await remember('receipt:' + key)
  await poll()
}
async function order(values) {
  attempt ||= crypto.randomUUID().replaceAll('-', '')
  await remember(attempt)
  const invoice = await call('/submit/' + key, 'POST', { ...values, attempt })
  await showReceipt(invoice)
}
function receipt() {
  const s = page.value
  return card(
    h('h2', s.status || 'Checking payment'),
    s.status === 'issuing' &&
      note(
        'Invoice creation is unresolved. Check again or contact the card owner before paying.',
      ),
    s.status === 'pending' &&
      !s.pr &&
      note(
        'Waiting for confirmation of the original invoice. Contact the card owner before paying again.',
      ),
    (!s.status || s.status === 'pending') &&
      s.pr && [
        qr(s.pr),
        note('Pay with Lightning'),
        button('Copy invoice', () => Quasar.copyToClipboard(s.pr)),
        h('details', [
          h('summary', 'Invoice'),
          h('code', { class: 'invoice' }, s.pr),
        ]),
      ],
    !['settled', 'failed'].includes(s.status) && button('Check payment', poll),
    s.sats && note(s.sats + ' sats'),
  )
}
function customerPage() {
  const p = page.value
  return [
    card(
      h('h2', p.title),
      note(p.description),
      note(
        'Add sats to the linked Lightning wallet. Spending limits stay in place.',
      ),
      form('sats:number:10', 'Create invoice', order, {
        sats: Math.min(10, Math.floor(Number(p.limit))),
      }),
    ),
  ]
}
createApp({
  render: () =>
    h('main', [
      h('small', 'LNbits · Use only with FakeWallet'),
      h('h1', title),
      view.value === 'owner' && note(notice),
      error.value && h('aside', { role: 'alert' }, error.value),
      view.value === 'loading'
        ? note('Connecting…')
        : view.value === 'owner'
          ? owner()
          : view.value === 'receipt'
            ? receipt()
            : customerPage(),
    ]),
})
  .use(Quasar)
  .mount('#app')
run(async () => {
  const context = await followTheme()
  if (!context.public) {
    page.value = await call('/dashboard')
    view.value = 'owner'
    return
  }
  key = context.routeParams.id
  sessionKey = 'topup.' + key
  const saved = await request({
    action: 'storage.session.get',
    key: sessionKey,
  })
  if (/^receipt:[a-zA-Z0-9_-]{1,128}$/.test(saved.value)) {
    key = saved.value.slice(8)
    view.value = 'receipt'
    await poll()
    return
  }
  if (/^[0-9a-f]{32}$/.test(saved.value)) {
    attempt = saved.value
    const prior = await call('/submit/' + key, 'POST', {
      attempt,
      recoverOnly: true,
    })
    if (prior.id) {
      await showReceipt(prior)
      return
    }
  }
  page.value = await call('/view/' + key)
  view.value = 'public'
})
