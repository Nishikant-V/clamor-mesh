import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from 'react'
import { getAuthMe, type AuthMe } from './api/auth'
import {
  AUTH_UNAUTHORIZED_EVENT,
  clearAuthToken,
  getAuthToken,
  resetApiBase,
  setAuthToken,
} from './api/client'
import './AuthGate.css'

export default function AuthGate({ children }: { children: ReactNode }) {
  const [token, setToken] = useState(() => getAuthToken())
  const [identity, setIdentity] = useState<AuthMe | null>(null)
  const [input, setInput] = useState('')
  const [checking, setChecking] = useState(() => Boolean(getAuthToken()))
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const validate = useCallback(async (candidate: string) => {
    const trimmed = candidate.trim()
    if (!trimmed) {
      clearAuthToken()
      setToken('')
      setIdentity(null)
      setError('Enter a bearer token to access the portal.')
      setChecking(false)
      return
    }
    setSubmitting(true)
    setError(null)
    setAuthToken(trimmed)
    try {
      const me = await getAuthMe()
      setToken(trimmed)
      setIdentity(me)
      setInput('')
    } catch (err) {
      clearAuthToken()
      setToken('')
      setIdentity(null)
      setError(err instanceof Error && err.message.trim() ? err.message.trim() : 'Authentication failed.')
    } finally {
      setChecking(false)
      setSubmitting(false)
    }
  }, [])

  useEffect(() => {
    const existing = getAuthToken()
    if (existing) void validate(existing)
  }, [validate])

  useEffect(() => {
    const onUnauthorized = () => {
      setToken('')
      setIdentity(null)
      setError('Your token is missing, expired, or no longer valid. Sign in again.')
    }
    window.addEventListener(AUTH_UNAUTHORIZED_EVENT, onUnauthorized)
    return () => window.removeEventListener(AUTH_UNAUTHORIZED_EVENT, onUnauthorized)
  }, [])

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    await validate(input)
  }

  function signOut() {
    clearAuthToken()
    resetApiBase()
    setToken('')
    setIdentity(null)
    setInput('')
    setError(null)
  }

  if (identity) {
    return (
      <>
        {children}
        <div className="auth-session" aria-live="polite">
          <span>
            Signed in: <strong>{identity.role}</strong>
            {identity.user_id != null ? ` · user ${identity.user_id}` : ''}
          </span>
          <button type="button" onClick={signOut}>Sign out</button>
        </div>
      </>
    )
  }

  if (checking || (token && !error)) {
    return (
      <main className="auth-screen">
        <section className="auth-card" aria-live="polite">
          <h1>CLAMOR MESH</h1>
          <p className="auth-subtitle">Checking portal access…</p>
        </section>
      </main>
    )
  }

  return (
    <main className="auth-screen">
      <section className="auth-card">
        <p className="auth-eyebrow">Emergency response portal</p>
        <h1>CLAMOR MESH</h1>
        <p className="auth-subtitle">
          Enter the bearer token configured for your role on this backend.
        </p>
        <form onSubmit={event => void handleSubmit(event)} className="auth-form">
          <label htmlFor="auth-token">Access token</label>
          <input
            id="auth-token"
            name="token"
            type="password"
            autoComplete="off"
            autoFocus
            spellCheck={false}
            value={input}
            onChange={event => setInput(event.target.value)}
            placeholder="Bearer token"
            disabled={submitting}
          />
          {error ? <p className="auth-error" role="alert">{error}</p> : null}
          <button type="submit" className="auth-submit" disabled={submitting}>
            {submitting ? 'Verifying…' : 'Sign in'}
          </button>
        </form>
        <p className="auth-help">
          Tokens are configured server-side with <code>CLAMOR_ADMIN_TOKEN</code>,{' '}
          <code>CLAMOR_RESPONDER_TOKEN</code>, and <code>CLAMOR_CIVILIAN_TOKENS</code>.
          The token is kept in this tab&apos;s session storage only.
        </p>
      </section>
    </main>
  )
}
