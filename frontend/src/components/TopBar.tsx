import { useState } from 'react'
import { useAuth } from '../auth/AuthContext'
import LineIcon from './LineIcon'
import { setTheme, type Theme } from '../theme'

const SUPPORT_URL = 'https://buymeacoffee.com/shelfwright'

export default function TopBar() {
  const { user, signOut } = useAuth()
  const initial = (user?.displayName || user?.email || '?').charAt(0).toUpperCase()
  const [theme, setThemeState] = useState<Theme>((document.documentElement.dataset.theme as Theme) || 'light')

  function toggleTheme() {
    const next: Theme = theme === 'dark' ? 'light' : 'dark'
    setTheme(next)
    setThemeState(next)
  }

  return (
    <header className="topbar">
      <span className="topbar-title">Shelfwright</span>
      <div className="topbar-right">
        <a
          className="support-link"
          href={SUPPORT_URL}
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Support Shelfwright"
          title="Shelfwright is free. If you enjoy it, you can leave a tip or become a supporter."
        >
          <LineIcon name="heart" size={18} />
          <span className="support-link-text">Support</span>
        </a>
        <button
          className="theme-toggle"
          onClick={toggleTheme}
          aria-label={theme === 'dark' ? 'Switch to light mode' : 'Switch to dark mode'}
        >
          {theme === 'dark' ? '☀' : '🌙'}
        </button>
        <span className="avatar" title={user?.email ?? ''}>{initial}</span>
        <button onClick={() => void signOut()}>Sign out</button>
      </div>
    </header>
  )
}
