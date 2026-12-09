import { useAuth } from 'react-oidc-context'
import { Navigate, useNavigate } from 'react-router-dom'
import { LogIn, AlertTriangle, Terminal, Key, Copy, Check, Sparkles } from 'lucide-react'
import { useState, useEffect } from 'react'
import { OIDC_ENABLED, useTokenAuth } from '../auth/AuthProvider'
import { BrandMark } from '../components/brand/BrandMark'

function SetupGuide() {
  return (
    <div className="w-full max-w-lg mx-auto mt-8">
      <div className="rounded-2xl border border-warning-500/20 bg-warning-500/5 p-6">
        <div className="flex items-center gap-3 mb-4">
          <AlertTriangle className="w-5 h-5 text-warning-400 flex-shrink-0" />
          <h3 className="font-semibold text-warning-300" style={{ fontFamily: 'var(--font-display)' }}>
            Authentication Not Configured
          </h3>
        </div>
        <p className="text-sm text-ink-3 mb-5 leading-relaxed">
          Adhara Engine uses Zitadel for OIDC authentication. Follow these steps to get set up:
        </p>

        <div className="space-y-3">
          {[
            {
              step: '1',
              title: 'Start the full stack',
              cmd: 'make init',
              desc: 'Starts all services including Zitadel',
            },
            {
              step: '2',
              title: 'Run the Zitadel setup wizard',
              cmd: 'bash scripts/setup-zitadel.sh',
              desc: 'Creates the OIDC application and writes your Client ID',
            },
            {
              step: '3',
              title: 'Create a user account',
              cmd: 'bash scripts/create-user.sh',
              desc: 'Interactive wizard to create admin or normal users',
            },
            {
              step: '4',
              title: 'Restart the UI',
              cmd: 'docker compose restart ui',
              desc: 'Picks up the new OIDC configuration',
            },
          ].map(({ step, title, cmd, desc }) => (
            <div key={step} className="flex gap-3">
              <div className="flex-shrink-0 w-6 h-6 rounded-full bg-accent-500/20 border border-accent-500/30 flex items-center justify-center">
                <span className="text-xs font-bold text-accent-400">{step}</span>
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium text-ink">{title}</div>
                <code
                  className="block mt-1 px-3 py-1.5 rounded-lg bg-black/40 border border-line text-xs text-success-400 overflow-x-auto"
                  style={{ fontFamily: 'var(--font-mono)' }}
                >
                  $ {cmd}
                </code>
                <div className="text-xs text-ink-4 mt-1">{desc}</div>
              </div>
            </div>
          ))}
        </div>

        <div className="mt-5 pt-4 border-t border-line">
          <div className="flex items-center gap-2 text-xs text-ink-4">
            <Terminal className="w-3 h-3" />
            <span>See <code className="text-ink-3" style={{ fontFamily: 'var(--font-mono)' }}>README.md</code> for full setup documentation</span>
          </div>
        </div>
      </div>
    </div>
  )
}

function ConnectionStatus() {
  const [apiOk, setApiOk] = useState<boolean | null>(null)
  const [zitadelOk, setZitadelOk] = useState<boolean | null>(null)
  const [clientId, setClientId] = useState<string | null>(null)

  useEffect(() => {
    fetch('/health')
      .then(r => { setApiOk(r.ok); return r.json() })
      .catch(() => setApiOk(false))

    const issuer = import.meta.env.VITE_OIDC_ISSUER || 'http://localhost:3001'
    const cid = import.meta.env.VITE_OIDC_CLIENT_ID || ''
    setClientId(cid || null)

    fetch(`${issuer}/.well-known/openid-configuration`)
      .then(r => setZitadelOk(r.ok))
      .catch(() => setZitadelOk(false))
  }, [])

  const items = [
    { label: 'API Backend', ok: apiOk },
    { label: 'OIDC Provider', ok: zitadelOk },
    { label: 'Client ID', ok: clientId ? true : false },
  ]

  return (
    <div className="flex items-center justify-center gap-4 mt-6">
      {items.map(({ label, ok }) => (
        <div key={label} className="flex items-center gap-1.5">
          <span className={`w-1.5 h-1.5 rounded-full ${ok === null ? 'bg-gray-600 animate-pulse' : ok ? 'bg-success-400' : 'bg-danger-400'}`} />
          <span className="text-[11px] text-ink-4">{label}</span>
        </div>
      ))}
    </div>
  )
}


// ── Shared sign-in page shell (always dark, celestial background) ──

function AuthShell({ children, below }: { children: React.ReactNode; below?: React.ReactNode }) {
  return (
    <div className="dark min-h-screen bg-celestial text-ink-2 flex flex-col items-center justify-center px-6 py-12">
      <div className="w-full max-w-md">
        <div className="text-center mb-10">
          <BrandMark size={56} className="mx-auto mb-6 drop-shadow-[0_0_24px_rgba(214,172,58,0.35)]" />
          <h1 className="font-display text-[2rem] leading-tight font-semibold tracking-tight text-white">
            Adhara <span className="text-gold-gradient">Engine</span>
          </h1>
          <p className="text-ink-3 mt-2 text-sm">Self-hosted deployment platform</p>
        </div>
        <div className="card border-gold-gradient p-8 shadow-[0_30px_80px_-30px_rgba(0,0,0,0.9)]">
          {children}
        </div>
        {below}
        <p className="text-center mt-10 text-[11px] text-ink-4">
          © 2026 EIM Global Solutions, LLC
        </p>
      </div>
    </div>
  )
}

// ── Token Login (no Zitadel) ─────────────────────────────────────

// ── First sign-in with the setup code (marketplace images) ───────

interface ClaimStatus { available: boolean; claimed: boolean; hint: string | null }

function SetupClaim({ status, onUseToken, onDone }: { status: ClaimStatus; onUseToken: () => void; onDone: (token: string) => void }) {
  const [code, setCode] = useState('')
  const [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [token, setToken] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [saved, setSaved] = useState(false)

  const claim = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const res = await fetch('/api/v1/setup/claim', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: code.trim(), email: email.trim() || undefined }),
      })
      const data = await res.json().catch(() => ({}))
      if (!res.ok) {
        setError(data.detail || `Setup failed (HTTP ${res.status})`)
      } else {
        setToken(data.token)
      }
    } catch {
      setError('Could not connect to the engine')
    } finally {
      setBusy(false)
    }
  }

  const inputCls = 'input py-2.5'

  if (token) {
    return (
      <div className="space-y-4" data-testid="claim-token">
        <p className="text-sm text-ink-2 leading-relaxed">
          This engine is yours. Below is your <strong className="text-ink">admin API token</strong>: it is shown only once
          and gives full control. Save it in your password manager now.
        </p>
        <div className="flex items-center gap-2">
          <code className="flex-1 break-all font-mono text-xs text-accent-200 panel-inset px-3 py-2.5">{token}</code>
          <button
            type="button"
            onClick={() => { navigator.clipboard?.writeText(token); setCopied(true) }}
            className="btn-secondary px-3 py-2.5"
            title="Copy"
          >
            {copied ? <Check className="w-4 h-4 text-success-400" /> : <Copy className="w-4 h-4" />}
          </button>
        </div>
        <label className="flex items-center gap-2 text-sm text-ink-3 cursor-pointer">
          <input type="checkbox" checked={saved} onChange={e => setSaved(e.target.checked)} />
          I have saved the token
        </label>
        <button
          disabled={!saved}
          onClick={() => onDone(token)}
          className="btn-primary btn-lg w-full"
        >
          Continue to setup
        </button>
      </div>
    )
  }

  return (
    <form onSubmit={claim} className="space-y-4" data-testid="claim-form">
      <div className="flex items-start gap-2 text-sm text-ink-2">
        <Sparkles className="w-4 h-4 text-accent-400 mt-0.5 shrink-0" />
        <p>
          <strong className="text-ink">Set up this engine.</strong> Enter the setup code
          {status.hint ? <> — {status.hint}</> : null} — to create the first admin account.
        </p>
      </div>
      <div>
        <label htmlFor="setup-code" className="field-label">Setup code</label>
        <input id="setup-code" value={code} onChange={e => setCode(e.target.value)} autoFocus required
               className={inputCls} style={{ fontFamily: 'var(--font-mono)' }} autoComplete="off" />
      </div>
      <div>
        <label htmlFor="owner-email" className="field-label">Your email (optional)</label>
        <input id="owner-email" type="email" value={email} onChange={e => setEmail(e.target.value)}
               className={inputCls} placeholder="you@company.com" />
      </div>
      <button
        type="submit"
        disabled={busy}
        className="btn-primary btn-lg w-full"
      >
        <Key className="w-5 h-5" /> {busy ? 'Checking…' : 'Set up engine'}
      </button>
      {error && (
        <div className="callout-danger flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 text-danger-400 flex-shrink-0 mt-0.5" />
          <p>{error}</p>
        </div>
      )}
      <button type="button" onClick={onUseToken} className="w-full text-xs text-ink-3 hover:text-ink underline-offset-4 hover:underline">
        I already have an API token
      </button>
    </form>
  )
}

function TokenLogin() {
  const { isAuthenticated, login } = useTokenAuth()
  const navigate = useNavigate()
  const [token, setToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [checking, setChecking] = useState(false)
  const [claimStatus, setClaimStatus] = useState<ClaimStatus | null>(null)
  const [useToken, setUseToken] = useState(false)
  const [after, setAfter] = useState('/dashboard')

  useEffect(() => {
    fetch('/api/v1/setup/claim')
      .then(r => (r.ok ? r.json() : null))
      .then(setClaimStatus)
      .catch(() => setClaimStatus(null))
  }, [])

  if (isAuthenticated) {
    return <Navigate to={after} replace />
  }

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)

    const trimmed = token.trim()
    if (!trimmed) {
      setError('Please enter an API token')
      return
    }

    setChecking(true)
    try {
      // Validate the token against the API
      const res = await fetch('/health', {
        headers: { Authorization: `Bearer ${trimmed}` },
      })
      if (!res.ok) {
        setError('Invalid token or API unreachable')
        setChecking(false)
        return
      }
      login(trimmed)
      navigate('/dashboard', { replace: true })
    } catch {
      setError('Could not connect to API')
      setChecking(false)
    }
  }

  return (
    <AuthShell>
          {claimStatus?.available && !useToken ? (
            <SetupClaim
              status={claimStatus}
              onUseToken={() => setUseToken(true)}
              onDone={(t) => { setAfter('/setup'); login(t) }}
            />
          ) : (<>
          <p className="text-ink-3 text-center text-sm mb-6 leading-relaxed">
            Enter your API token to manage sites, deployments, and infrastructure.
          </p>

          <form onSubmit={handleSubmit} className="space-y-4">
            <div>
              <label htmlFor="token" className="field-label">
                API Token
              </label>
              <input
                id="token"
                type="password"
                value={token}
                onChange={e => setToken(e.target.value)}
                placeholder="ae_..."
                autoFocus
                className="input py-2.5"
                style={{ fontFamily: 'var(--font-mono)' }}
              />
            </div>

            <button
              type="submit"
              disabled={checking}
              className="btn-primary btn-lg w-full"
            >
              <Key className="w-5 h-5" />
              {checking ? 'Verifying...' : 'Sign In with Token'}
            </button>
          </form>

          {error && (
            <div className="mt-4 callout-danger flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 text-danger-400 flex-shrink-0 mt-0.5" />
              <p>{error}</p>
            </div>
          )}

          <div className="mt-5 pt-4 border-t border-line">
            <div className="flex items-center gap-2 text-xs text-ink-4">
              <Terminal className="w-3 h-3" />
              <span>Generate a token with <code className="text-ink-3" style={{ fontFamily: 'var(--font-mono)' }}>make token</code></span>
            </div>
          </div>
          </>)}
    </AuthShell>
  )
}

// ── OIDC Login (Zitadel configured) ─────────────────────────────

function OidcLogin() {
  const auth = useAuth()

  if (auth.isAuthenticated) {
    return <Navigate to="/dashboard" replace />
  }

  const authError = auth.error
  const hasError = !!authError
  const isFetchError = hasError && authError != null && (
    authError.message.includes('Failed to fetch') ||
    authError.message.includes('NetworkError') ||
    authError.message.includes('Load failed')
  )
  const isCryptoError = hasError && authError != null &&
    authError.message.includes('Crypto')
  const isConfigError = !import.meta.env.VITE_OIDC_CLIENT_ID

  return (
    <AuthShell below={<><ConnectionStatus />{(isFetchError || isConfigError) && <SetupGuide />}</>}>
          <p className="text-ink-3 text-center text-sm mb-6 leading-relaxed">
            Sign in with your organization credentials to manage sites, deployments, and infrastructure.
          </p>

          <button
            onClick={() => auth.signinRedirect()}
            disabled={auth.isLoading}
            className="btn-primary btn-lg w-full"
          >
            <LogIn className="w-5 h-5" />
            {auth.isLoading ? 'Redirecting...' : 'Sign In with SSO'}
          </button>

          {/* Error display */}
          {isCryptoError && (
            <div className="mt-4 callout-warning flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 text-warning-400 flex-shrink-0 mt-0.5" />
              <p>
                HTTPS required for sign-in. Configure a domain and run{' '}
                <code className="text-warning-200">sudo bash scripts/adhara-secure.sh</code>
              </p>
            </div>
          )}
          {hasError && !isFetchError && !isConfigError && !isCryptoError && (
            <div className="mt-4 callout-danger flex items-start gap-2">
              <AlertTriangle className="w-4 h-4 text-danger-400 flex-shrink-0 mt-0.5" />
              <p>{authError?.message}</p>
            </div>
          )}
    </AuthShell>
  )
}

export default function Login() {
  if (OIDC_ENABLED) {
    return <OidcLogin />
  }
  return <TokenLogin />
}
