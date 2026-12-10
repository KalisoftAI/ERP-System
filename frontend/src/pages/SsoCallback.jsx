import { useEffect, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'

export default function SsoCallback() {
  const [params] = useSearchParams()
  const { loginWithSso } = useAuth()
  const navigate = useNavigate()
  const [error, setError] = useState('')

  useEffect(() => {
    const code = params.get('code')
    const state = params.get('state')
    if (!code || !state) {
      setError('SSO response is missing code or state')
      return
    }
    let cancelled = false
    loginWithSso(code, state)
      .then(() => { if (!cancelled) navigate('/', { replace: true }) })
      .catch((err) => {
        if (!cancelled) setError(err.response?.data?.detail || 'Google SSO sign-in failed')
      })
    return () => { cancelled = true }
  }, [params, loginWithSso, navigate])

  return (
    <div className="min-h-screen flex items-center justify-center bg-slate-950 p-4">
      <div className="w-full max-w-md rounded-xl bg-white p-8 text-center">
        <h1 className="text-lg font-semibold text-slate-900">Signing you in…</h1>
        {error ? (
          <>
            <p className="mt-3 text-sm text-red-600">{error}</p>
            <a href="/login" className="mt-4 inline-block text-sm text-amber-700 underline">Back to sign in</a>
          </>
        ) : (
          <p className="mt-3 text-sm text-slate-500">Verifying your Google account.</p>
        )}
      </div>
    </div>
  )
}
