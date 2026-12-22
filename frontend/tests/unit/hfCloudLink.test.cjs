// "Also connect on Cloud" on the Hugging Face source card: when it shows,
// what it says, and which addresses it will open.
// Run with `npm run test:unit` (compiles src/pages/sources/hfCloudLink.ts first).
const test = require('node:test')
const assert = require('node:assert/strict')
const h = require('./.build/pages/sources/hfCloudLink.js')

function status(over = {}) {
  return {
    paired: true,
    offered: true,
    reason: 'ok',
    can_link: true,
    connected: false,
    state: null,
    personal_chat_enabled: false,
    manage_url: 'https://cloud.example.test/my-ai',
    cloud_host: 'cloud.example.test',
    ...over,
  }
}

test('only a Hugging Face source with a key asks the Cloud', () => {
  assert.equal(h.showsHFCloudLink({ name: 'huggingface', key_configured: true }), true)
  assert.equal(h.showsHFCloudLink({ name: 'huggingface', key_configured: false }), false)
  assert.equal(h.showsHFCloudLink({ name: 'openrouter', key_configured: true }), false)
})

test('offers the connection when the Cloud allows it and it is not made yet', () => {
  const view = h.hfCloudLinkView(status())
  assert.equal(view.kind, 'shown')
  assert.equal(view.action, 'connect')
  assert.equal(view.label, 'Also connect on Cloud')
  assert.equal(view.url, 'https://cloud.example.test/my-ai')
  assert.equal(view.host, 'cloud.example.test')
  assert.match(view.hint, /stays on this PC/)
})

test('says so when it is already connected, and links to manage it', () => {
  const view = h.hfCloudLinkView(status({ connected: true, state: 'active', can_link: false }))
  assert.equal(view.action, 'manage')
  assert.equal(view.summary, 'Also connected on Cloud')
  assert.equal(view.label, 'Manage on Cloud')
})

for (const state of ['expired', 'reconnect_required', null]) {
  test(`asks for a new sign-in when the Cloud connection is ${state}`, () => {
    const view = h.hfCloudLinkView(status({ connected: true, state }))
    assert.equal(view.action, 'reconnect')
    assert.equal(view.label, 'Reconnect on Cloud')
  })
}

test('shows nothing when there is nothing to offer', () => {
  const hidden = [
    undefined,
    null,
    status({ paired: false, offered: false, reason: 'not_paired', manage_url: null }),
    status({ offered: false, reason: 'not_offered', manage_url: null }),
    status({ offered: false, reason: 'unreachable', manage_url: null }),
    status({ offered: false, reason: 'token_rejected', manage_url: null }),
    status({ can_link: false }),
    status({ manage_url: null }),
  ]
  for (const s of hidden) assert.deepEqual(h.hfCloudLinkView(s), { kind: 'hidden' })
})

test('truthy values that are not true do not count', () => {
  assert.equal(h.hfCloudLinkView(status({ paired: 'yes' })).kind, 'hidden')
  assert.equal(h.hfCloudLinkView(status({ offered: 1 })).kind, 'hidden')
  assert.equal(h.hfCloudLinkView(status({ can_link: 'true' })).kind, 'hidden')
})

test('only http(s) addresses without credentials can be opened', () => {
  assert.deepEqual(h.openableUrl('https://cloud.example.test/my-ai'), {
    url: 'https://cloud.example.test/my-ai',
    host: 'cloud.example.test',
  })
  assert.equal(h.openableUrl('http://localhost:8080/my-ai').host, 'localhost:8080')
  for (const bad of [
    'javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'file:///etc/passwd',
    'https://user:pass@cloud.example.test/my-ai',
    '/my-ai',
    'not a url',
    '',
    null,
    42,
  ]) {
    assert.equal(h.openableUrl(bad), null, String(bad))
  }
})

test('an address that cannot be opened hides the button', () => {
  assert.deepEqual(h.hfCloudLinkView(status({ manage_url: 'javascript:alert(1)' })), { kind: 'hidden' })
})
