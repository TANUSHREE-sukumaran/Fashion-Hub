function Header({
  title = 'Overview',
  subtitle = '',
  onSignOut,
}) {
  return (
    <header className="header">
      <div>
        {subtitle && <p>{subtitle}</p>}
      </div>

      <div className="header-right">
        {onSignOut && (
          <button
            type="button"
            className="chip-btn signout-btn"
            onClick={onSignOut}
          >
            Sign Out
          </button>
        )}
      </div>
    </header>
  )
}

export default Header
