import { useState } from 'react'
import BrandShoppingBagIcon from '../components/BrandShoppingBagIcon'
import atelierLinenBg from '../assets/atelier-linen-bg.jpg'
import loginCreamBg from '../assets/login-cream-bg.jpg'

function EyeIcon({ open }) {
  if (open) {
    return (
      <svg
        width="17"
        height="17"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.75"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M17.94 17.94A10.94 10.94 0 0 1 12 20c-5 0-9.27-3.11-11-8 1.02-2.89 2.98-5.22 5.47-6.64" />
        <path d="M9.9 4.24A10.94 10.94 0 0 1 12 4c5 0 9.27 3.11 11 8a11.05 11.05 0 0 1-4.13 5.29" />
        <path d="M14.12 14.12a3 3 0 1 1-4.24-4.24" />
        <line x1="1" y1="1" x2="23" y2="23" />
      </svg>
    )
  }

  return (
    <svg
      width="17"
      height="17"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  )
}

const VALID_MEMBER_ID = '122026'
const VALID_PASSWORD = '2026'

function Login({ onLogin }) {
  const [memberId, setMemberId] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [errorMsg, setErrorMsg] = useState('')

  function handleSubmit(e) {
    e.preventDefault()
    const trimmedId = memberId.trim()
    if (!trimmedId) {
      setErrorMsg('Please enter your Member ID.')
      return
    }
    if (!password) {
      setErrorMsg('Please enter your password.')
      return
    }
    if (trimmedId !== VALID_MEMBER_ID || password !== VALID_PASSWORD) {
      setErrorMsg('Invalid Member ID or password.')
      return
    }

    setErrorMsg('')
    onLogin?.({
      memberId: trimmedId,
      role: 'Manager / Admin',
      signedInAt: new Date().toISOString(),
    })
  }

  return (
    <div className="login-page">
      <section
        className="login-hero"
        style={{ backgroundImage: `url(${atelierLinenBg})` }}
        aria-label="FashionHub brand showcase"
      >
        <div className="login-hero-scrim" />
        <h1 className="login-brand-title" aria-label="Fashion Hub">
          {['FASHION', 'HUB'].map((word, wordIndex) => (
            <span className="login-brand-word" key={word} aria-hidden="true">
              {Array.from(word).map((letter, letterIndex) => (
                <span
                  className="login-brand-letter"
                  key={`${word}-${letterIndex}`}
                  style={{ animationDelay: `${wordIndex * 900 + letterIndex * 70}ms` }}
                >
                  {letter}
                </span>
              ))}
            </span>
          ))}
        </h1>
      </section>

      <section
        className="login-panel"
        style={{ backgroundImage: `url(${loginCreamBg})` }}
      >
        <div className="login-card">
          <div className="login-card-header">
            <div className="login-monogram" aria-hidden="true">
              <BrandShoppingBagIcon size={36} />
            </div>
            <h2>Welcome to the Hub</h2>
          </div>

          <form className="login-form" onSubmit={handleSubmit} noValidate>
            <label className="login-field">
              <span>MEMBER ID</span>
              <input
                type="text"
                name="memberId"
                autoComplete="username"
                placeholder="e.g., 104829"
                value={memberId}
                onChange={(e) => {
                  setMemberId(e.target.value)
                  if (errorMsg) setErrorMsg('')
                }}
              />
            </label>

            <label className="login-field">
              <span>PASSWORD</span>
              <div className="login-password-wrap">
                <input
                  type={showPassword ? 'text' : 'password'}
                  name="password"
                  autoComplete="current-password"
                  placeholder="••••••••"
                  value={password}
                  onChange={(e) => {
                    setPassword(e.target.value)
                    if (errorMsg) setErrorMsg('')
                  }}
                />
                <button
                  type="button"
                  className="password-toggle"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  onClick={() => setShowPassword((prev) => !prev)}
                >
                  <EyeIcon open={showPassword} />
                </button>
              </div>
            </label>

            {errorMsg && <div className="login-error">{errorMsg}</div>}

            <button type="submit" className="login-submit-btn">
              <span>ENTER THE HUB</span>
              <span aria-hidden="true">→</span>
            </button>
          </form>
        </div>
      </section>
    </div>
  )
}

export default Login

