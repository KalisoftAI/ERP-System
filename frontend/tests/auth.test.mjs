import { readFileSync } from 'node:fs'
import test from 'node:test'
import assert from 'node:assert/strict'

const read = (path) => readFileSync(new URL(path, import.meta.url), 'utf8')

test('login page offers Google SSO without exposing client secret', () => {
  const login = read('../src/pages/Login.jsx')
  assert.match(login, /Sign in with Google SSO/)
  assert.match(login, /\/auth\/sso\/url/)
  assert.doesNotMatch(login, /client_secret/i)
})

test('SSO callback route and context handler are wired', () => {
  const app = read('../src/App.jsx')
  const context = read('../src/context/AuthContext.jsx')
  const callback = read('../src/pages/SsoCallback.jsx')
  assert.match(app, /path="\/auth\/callback"/)
  assert.match(context, /\/auth\/sso\/callback/)
  assert.match(callback, /loginWithSso\(code, state\)/)
})

test('session handling and role gate are retained', () => {
  const app = read('../src/App.jsx')
  const context = read('../src/context/AuthContext.jsx')
  const session = read('../src/lib/session.js')
  assert.match(app, /RequireAuth/)
  assert.match(context, /session\.isSessionValid/)
  assert.match(session, /clearSession/)
})

test('password fallback sign-in remains available', () => {
  const login = read('../src/pages/Login.jsx')
  const context = read('../src/context/AuthContext.jsx')
  assert.match(context, /\/auth\/login/)
  assert.match(login, /Username/)
  assert.match(login, /Password/)
})
