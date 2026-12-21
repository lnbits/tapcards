'use strict'
const { h, ref, createApp } = Vue
const { call, followTheme } = window.portBridge
const { app, title, fields, customer, notice } = {
  app: 'tapcards',
  title: 'Tap Cards',
  fields:
    'title description wallet:wallet uid k0:password k1:password k2:password limit:number:100 daily:number:500 counter:number:0',
  customer: '',
  notice:
    'Use synthetic cards only. Leave all keys blank to generate a paused test card, or import personalized test keys.',
}
const origin = new URL(location.href).origin
const page = ref({}),
  busy = ref(false),
  error = ref(''),
  result = ref(null)
const view = ref('loading'),
  offset = ref(0)
let key, timer
const url = (id) => origin + '/ext/' + app + '/p/' + id
const api = (route) => origin + '/api/v1/ext/' + app + route
const card = (...children) => h('section', children)
const note = (text) => h('p', text)
const detail = (x) => h('pre', JSON.stringify(x, null, 2))
const qr = (value) =>
  h('div', { class: 'qr' }, [
    h(QrcodeVue.default, { value, size: 228, level: 'M' }),
  ])
const link = (href, label = href) =>
  h('a', { href, target: '_blank', rel: 'noreferrer noopener' }, label)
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
          ? page.value.wallets.map((w) => [w.id, w.name + ' · ' + w.type])
          : name === 'stage'
            ? ['todo', 'doing', 'done'].map((t) => [t, t])
            : name === 'tag'
              ? (page.value.tags || []).map((t) => [t, t])
              : null
      const props = {
        name,
        type: kind,
        autocomplete: 'off',
        required:
          kind !== 'checkbox' &&
          ![
            'k0',
            'k1',
            'k2',
            'words',
            'description',
            'comment',
            'password',
            'notes',
            'assignee',
            'email',
            'location',
            'starts',
          ].includes(name),
        value: initial[name] ?? fallback,
      }
      if (kind === 'checkbox') props.checked = initial[name] === true
      if (kind === 'number') props.min = 0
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
              field.type === 'checkbox'
                ? field.checked
                : field.type === 'number'
                  ? field.valueAsNumber
                  : field.value
        }
        run(async () => {
          await handler(values)
          for (const input of node.querySelectorAll('input[type=password]'))
            input.value = ''
        })
      },
    },
    [...inputs, h('button', { type: 'button', disabled: busy.value }, submit)],
  )
}
async function reload() {
  page.value = await call(
    view.value === 'owner'
      ? '/dashboard?offset=' + offset.value
      : '/view/' + key + '?offset=' + offset.value,
  )
}
async function action(data) {
  const res = await call(
    view.value === 'owner' ? '/manage' : '/submit/' + key,
    'POST',
    data,
  )
  result.value = res
  await reload()
}

let clearKeys
async function program(e, wipe) {
  result.value = null
  const { token } = await call('/manage', 'POST', {
    action: 'authorize',
    id: e.id,
    wipe,
  })
  const payload = await call('/manage', 'POST', {
    action: 'provision',
    id: e.id,
    uid: e.uid,
    wipe,
    token,
  })
  result.value = { payload }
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
    note('UID · ' + e.uid + ' · counter ' + e.counter),
    note(e.retired ? 'Retired' : e.active ? 'Active' : 'Paused'),
    !e.retired && [
      note(e.limit + ' sats per tap · ' + e.daily + ' sats per UTC day'),
      !e.unprovisioned &&
        button(e.active ? 'Pause' : 'Resume', () => change('toggle')),
      !e.active && [
        h('details', [
          h('summary', 'Provision test card'),
          note(
            'Shows private key data for 60 seconds. Keep this screen private. Resume only after the test reader confirms programming.',
          ),
          button('Show provisioning data', () => program(e, false)),
        ]),
        h('details', [
          h('summary', 'Retire card'),
          note(
            'Permanently erases stored keys. Save the wipe payload immediately if you need it.',
          ),
          button('Issue wipe data and retire', () => program(e, true)),
          button('Retire without wipe', () => change('retire')),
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
        form(
          'maxAmount:number:10',
          'Authorize background spending',
          async ({ maxAmount }) => {
            const permission = await window.portBridge.request({
              action: 'permissions.request_background_payment',
              grant: {
                walletId: e.wallet,
                maxAmount,
                destinationPolicy: 'external_allowed',
              },
            })
            if (!permission.approved) throw new Error('Permission declined')
          },
          { maxAmount: e.limit },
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
    o.counter && note('Counter · ' + o.counter),
    amount > 0 && note(amount + ' sats'),
    o.hit && note('Refund for tap · ' + o.hit),
    o.outgoing && note('Payment hash · ' + o.outgoing),
    o.status === 'reserved' && [
      note('Payment outcome unknown. Do not retry.'),
      button('Reconcile', () => action({ action: 'reconcile', id: o.id })),
    ],
    o.status === 'pending' &&
      button('Check receipt', async () => {
        await call('/receipt/' + o.id)
        await reload()
      }),
  )
}
function owner() {
  const { entries, orders } = page.value
  return [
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
      h('div', [h('h2', 'Transaction history'), ...orders.map(record)]),
    ]),
  ]
}
async function poll() {
  clearTimeout(timer)
  const status = await call('/receipt/' + key)
  page.value = status
  if (status.status === 'pending') timer = setTimeout(() => run(poll), 3000)
}
async function order(values) {
  result.value = await call('/submit/' + key, 'POST', values)
  if (result.value.published) {
    await reload()
    return
  }
  key = result.value.id
  view.value = 'receipt'
  page.value = { status: 'pending' }
  await poll()
}
function receipt() {
  const s = page.value,
    invoice = result.value?.pr
  return card(
    h('h2', s.status || 'Checking payment'),
    s.status === 'pending' && [
      invoice &&
        (invoice.startsWith('https://')
          ? link(invoice, 'Open checkout')
          : invoice.startsWith('bitcoin:')
            ? [qr(invoice), note(invoice)]
            : [
                qr(invoice),
                link('lightning:' + invoice, 'Pay with Lightning'),
                h('details', [h('summary', 'Invoice'), note(invoice)]),
              ]),
      button('Check payment', poll),
    ],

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
      form('sats:number:10', 'Create invoice', order),
    ),
  ]
}
createApp({
  render: () =>
    h('main', [
      h('small', 'LNbits · FakeWallet sandbox'),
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
  key = context.routeParams?.receipt || context.routeParams?.id
  if (context.public && context.routeParams?.receipt) {
    view.value = 'receipt'
    await poll()
    return
  }
  page.value = await call(context.public ? '/view/' + key : '/dashboard')
  view.value = context.public ? 'public' : 'owner'
})
