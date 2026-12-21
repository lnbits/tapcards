// Render against LNbits' own Vue build in memory, without a DOM or external services.
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const root = path.resolve(__dirname, '..')
const config = require('../config.json')
const vue = fs.readFileSync(
  path.join(
    process.env.LNBITS_CORE_PATH,
    'lnbits/static/vendor/vue.global.prod.js',
  ),
  'utf8',
)
const script = fs.readFileSync(path.join(root, 'static/app.js'), 'utf8')
async function check(route) {
  const owner = route.auth === 'user'
  const csv = []
  const cursors = []
  let render
  const entry = {
    id: 'fixture',
    title: 'Fixture',
    active: false,
    wipePending: true,
    uid: '01020304050607',
    counter: 1,
    limit: 10,
    daily: 50,
  }
  const bridge = {
    followTheme: async () => ({
      public: !owner,
      routeParams: owner ? {} : { id: entry.id },
    }),
    request: async (message) => {
      if (message.action === 'storage.session.get') return { value: '' }
      if (message.action === 'ui.download_csv') {
        csv.push(message)
        return { cancelled: true }
      }
      throw new Error('Unexpected request ' + message.action)
    },
    call: async (url, method, data) => {
      if (url === '/dashboard' || url === '/dashboard?offset=0')
        return {
          entries: [entry],
          orders: ['withdrawal', 'refund', 'top-up'].map((kind) => ({
            kind,
            parent: entry.id,
            id: kind,
            created: 1,
            msat: 1000,
            status: kind === 'withdrawal' ? 'reserved' : 'settled',
          })),
          wallets: [{ id: 'one', name: 'test', type: 'lightning' }],
        }
      if (url === '/manage' && data.action === 'reconcile') {
        cursors.push(data.cursor)
        return data.cursor ? { status: 'claimed' } : { cursor: '100' }
      }
      if (url === '/view/fixture') return entry
      throw new Error('Unexpected route ' + url)
    },
  }
  const context = vm.createContext({
    window: { portBridge: bridge },
    Quasar: {},
    QrcodeVue: { default: {} },
    location: { href: 'https://example.org/' },
    URL,
    clearTimeout,
  })
  vm.runInContext(vue, context)
  context.Vue.createApp = (component) => ({
    use() {
      return this
    },
    mount() {
      render = component.render
    },
  })
  vm.runInContext(script, context)
  await new Promise((resolve) => setImmediate(resolve))
  const text = []
  const buttons = new Map()
  function visit(node) {
    if (node?.type === 'button') buttons.set(node.children, node.props.onClick)
    if (Array.isArray(node)) node.forEach(visit)
    else if (typeof node === 'string') text.push(node)
    else if (node?.children) visit(node.children)
  }
  visit(render())
  assert.ok(text.includes('Fixture'), text.join(' '))
  assert.ok(text.includes('LNbits · Use only with FakeWallet'))
  if (owner) {
    assert.ok(!buttons.has('Resume'))
    assert.ok(!buttons.has('Show provisioning data'))
    assert.ok(buttons.has('Show wipe data'))
    assert.ok(buttons.has('Confirm wipe and retire'))
    assert.ok(buttons.has('Confirm wipe and generate fresh keys'))
    for (const kind of ['cards', 'withdrawals', 'refunds', 'top-ups'])
      await buttons.get('Export ' + kind)()
    assert.equal(csv.length, 4)
    assert.ok(!JSON.stringify(csv).includes(entry.uid))
    for (const report of csv) {
      assert.equal(report.rows.length, 1)
      assert.equal(report.columns.length, report.rows[0].length)
    }
    await buttons.get('Reconcile')()
    assert.deepEqual(cursors, [undefined, '100'])
  }
}
;(async () => {
  for (const r of config.ui_routes) await check(r)
  console.log(
    'Verified Vue render functions',
    config.id,
    config.ui_routes.length,
  )
})().catch((err) => {
  console.error(err)
  process.exitCode = 1
})
