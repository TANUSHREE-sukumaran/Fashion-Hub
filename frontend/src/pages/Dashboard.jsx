import { useState } from 'react'

function formatCurrency(value) {
  if (value === null || value === undefined || value === '') return '-'
  const amount = Number(value)
  return Number.isFinite(amount) ? `₹${amount.toFixed(2)}` : '-'
}

function formatPercent(value) {
  if (value === null || value === undefined || value === '') return '-'
  const amount = Number(value)
  return Number.isFinite(amount) ? `${amount.toFixed(2)}%` : '-'
}

function parseUtcDate(value) {
  if (!value) return null
  const hasTimezone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value)
  const date = new Date(hasTimezone ? value : `${value}Z`)
  return Number.isNaN(date.getTime()) ? null : date
}

function dateKeyInIndia(value) {
  const date = parseUtcDate(value)
  if (!date) return ''
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Kolkata', year: 'numeric', month: '2-digit', day: '2-digit',
  }).formatToParts(date)
  const values = Object.fromEntries(parts.map((part) => [part.type, part.value]))
  return `${values.year}-${values.month}-${values.day}`
}

function WorkflowActivityChart({ activity = [] }) {
  const [hoveredKey, setHoveredKey] = useState(null)
  const width = 680
  const height = 140
  const pad = { top: 18, right: 18, bottom: 38, left: 42 }
  const maxCount = Math.max(1, ...activity.map((item) => Number(item.count) || 0))
  const plotWidth = width - pad.left - pad.right
  const plotHeight = height - pad.top - pad.bottom
  const barWidth = Math.min(46, (plotWidth / Math.max(activity.length, 1)) * 0.62)
  const bars = activity.map((item, index) => ({
    ...item,
    count: Number(item.count) || 0,
    x: pad.left + ((index + 0.5) / Math.max(activity.length, 1)) * plotWidth,
  }))
  const ticks = [maxCount, Math.ceil(maxCount / 2), 0]

  const activeDays = activity.filter((item) => item.count > 0)
  const totalRequests = activeDays.reduce((sum, item) => sum + item.count, 0)
  const palette = ['#856347', '#a67f5e', '#c29f80', '#d8bfaa', '#634832', '#9b7454']
  const radius = 58
  const circumference = 2 * Math.PI * radius
  let cumulativePercent = 0

  return (
    <div className="price-trend-chart-wrap" style={{ position: 'relative', display: 'flex', alignItems: 'center', justifyContent: 'center', gap: '1.25rem', flexWrap: 'wrap', padding: '0.5rem 0' }}>
      <svg width="150" height="150" viewBox="0 0 160 160" role="img" aria-label="Pricing requests by day donut chart">
        <circle cx="80" cy="80" r={radius} fill="none" stroke="rgba(133, 99, 71, 0.12)" strokeWidth="22" />
        {activeDays.map((item, idx) => {
          const percent = totalRequests > 0 ? item.count / totalRequests : 0
          const dashLength = percent * circumference
          const dashOffset = -cumulativePercent * circumference
          cumulativePercent += percent
          const isHovered = hoveredKey === item.key
          return (
            <circle
              key={item.key}
              cx="80"
              cy="80"
              r={radius}
              fill="none"
              stroke={palette[idx % palette.length]}
              strokeWidth={isHovered ? 26 : 22}
              strokeDasharray={`${dashLength} ${circumference - dashLength}`}
              strokeDashoffset={dashOffset}
              transform="rotate(-90 80 80)"
              style={{ cursor: 'pointer', transition: 'stroke-width 150ms ease' }}
              onMouseEnter={() => setHoveredKey(item.key)}
              onMouseLeave={() => setHoveredKey(null)}
              onFocus={() => setHoveredKey(item.key)}
              onBlur={() => setHoveredKey(null)}
              tabIndex="0"
              aria-label={`${item.tooltipLabel}, ${item.count} pricing requests`}
            />
          )
        })}
        <text x="80" y="76" textAnchor="middle" style={{ fontSize: '1.35rem', fontWeight: 700, fill: '#2c2520' }}>
          {totalRequests}
        </text>
        <text x="80" y="94" textAnchor="middle" style={{ fontSize: '0.72rem', fill: '#7a6c60' }}>
          requests
        </text>
      </svg>

      {activeDays.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: '0.35rem', minWidth: '140px' }}>
          {activeDays.map((item, idx) => {
            const isHovered = hoveredKey === item.key
            return (
              <div
                key={item.key}
                onMouseEnter={() => setHoveredKey(item.key)}
                onMouseLeave={() => setHoveredKey(null)}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: '0.6rem',
                  fontSize: '0.78rem',
                  color: '#4a3d33',
                  fontWeight: isHovered ? 600 : 400,
                  cursor: 'pointer',
                }}
              >
                <span style={{ display: 'flex', alignItems: 'center', gap: '0.4rem' }}>
                  <span style={{ width: '9px', height: '9px', borderRadius: '50%', background: palette[idx % palette.length], display: 'inline-block' }} />
                  {item.tooltipLabel}
                </span>
                <span>{item.count}</span>
              </div>
            )
          })}
        </div>
      )}

      {hoveredKey && (() => {
        const item = activity.find((entry) => entry.key === hoveredKey)
        if (!item) return null
        return (
          <div className="workflow-activity-tooltip" style={{ left: '50%', top: '0', transform: 'translate(-50%, -105%)' }} role="status">
            <strong>{item.tooltipLabel}</strong>
            <span>{item.count} pricing request{item.count === 1 ? '' : 's'}</span>
            {item.suppliers?.length > 0 && (
              <div className="workflow-tooltip-suppliers">
                <span>Suppliers</span>
                {item.suppliers.map((supplier) => <span key={supplier}>{supplier}</span>)}
              </div>
            )}
          </div>
        )
      })()}
    </div>
  )
}

function getGreeting(date = new Date()) {
  const hour = date.getHours()
  if (hour >= 5 && hour < 12) return 'Good morning'
  if (hour >= 12 && hour < 16) return 'Good afternoon'
  if (hour >= 16 && hour < 21) return 'Good evening'
  return 'Good night'
}

function Dashboard({ summary, workflows = [], loading = false }) {
  const today = dateKeyInIndia(new Date().toISOString())
  const [selectedMonth, setSelectedMonth] = useState(today.slice(0, 7))
  const [selectedDate, setSelectedDate] = useState(today)
  const isInitialLoading = loading && !summary
  const selectedWorkflows = workflows.filter((workflow) => {
    const workflowDate = dateKeyInIndia(workflow.created_at)
    return selectedDate ? workflowDate === selectedDate : workflowDate.startsWith(selectedMonth)
  })
  const average = (values) => {
    const numbers = values
      .filter((value) => value !== null && value !== undefined && value !== '')
      .map(Number)
      .filter(Number.isFinite)
    return numbers.length ? numbers.reduce((sum, value) => sum + value, 0) / numbers.length : null
  }
  const margins = selectedWorkflows
    .map((workflow) => Number(workflow.final_margin_pct))
    .filter((margin) => Number.isFinite(margin) && margin >= 0 && margin <= 100)
  const pricingMetrics = [
    {
      label: 'Recommended price',
      value: formatCurrency(average(selectedWorkflows.map((workflow) => workflow.recommended_price))),
      icon: (
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#6d4c32" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z" />
          <circle cx="7" cy="7" r="1.2" fill="#6d4c32" />
        </svg>
      ),
    },
    {
      label: 'Profit per product',
      value: formatCurrency(average(selectedWorkflows.map((workflow) => workflow.final_profit))),
      icon: (
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#6d4c32" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M3 17l6-6 4 4 7-7" />
          <path d="M16 8h4v4" />
          <line x1="4" y1="20" x2="20" y2="20" />
        </svg>
      ),
    },
    {
      label: 'Average margin',
      value: formatPercent(average(margins)),
      icon: (
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#6d4c32" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <path d="M21.21 15.89A10 10 0 1 1 8 2.83" />
          <path d="M22 12A10 10 0 0 0 12 2v10z" />
        </svg>
      ),
    },
    {
      label: 'Average discount',
      value: formatPercent(average(selectedWorkflows.map((workflow) => workflow.final_discount_pct))),
      icon: (
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#6d4c32" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
          <circle cx="12" cy="12" r="9" />
          <line x1="9" y1="15" x2="15" y2="9" />
          <circle cx="9.5" cy="9.5" r="0.8" fill="#6d4c32" />
          <circle cx="14.5" cy="14.5" r="0.8" fill="#6d4c32" />
        </svg>
      ),
    },
  ]

  const grouped = new Map()
  for (const workflow of selectedWorkflows) {
    const day = dateKeyInIndia(workflow.created_at)
    if (!day) continue
    const row = grouped.get(day) || { key: day, day, count: 0, suppliers: new Set() }
    row.count += 1
    const supplier = String(workflow.product?.supplier_name || workflow.product?.brand || '').trim()
    if (supplier) row.suppliers.add(supplier)
    grouped.set(day, row)
  }

  let activity = []
  if (selectedMonth) {
    const [year, month] = selectedMonth.split('-').map(Number)
    const daysInMonth = new Date(year, month, 0).getDate()
    activity = Array.from({ length: daysInMonth }, (_, index) => {
      const dayNumber = index + 1
      const day = `${selectedMonth}-${String(dayNumber).padStart(2, '0')}`
      const row = grouped.get(day)
      return {
        key: day,
        day,
        label: dayNumber === 1 || dayNumber % 5 === 1 || dayNumber === daysInMonth ? String(dayNumber) : '',
        tooltipLabel: day,
        count: row?.count || 0,
        suppliers: row ? [...row.suppliers].sort() : [],
      }
    })
  }

  const monthlyGrouped = new Map()
  for (const workflow of workflows) {
    const monthKey = dateKeyInIndia(workflow.created_at).slice(0, 7)
    if (!monthKey) continue
    const row = monthlyGrouped.get(monthKey) || { key: monthKey, day: monthKey, label: monthKey, tooltipLabel: monthKey, count: 0, suppliers: new Set() }
    row.count += 1
    const supplier = String(workflow.product?.supplier_name || workflow.product?.brand || '').trim()
    if (supplier) row.suppliers.add(supplier)
    monthlyGrouped.set(monthKey, row)
  }
  const monthlyActivity = [...monthlyGrouped.values()]
    .sort((a, b) => a.key.localeCompare(b.key))
    .map((row) => ({ ...row, suppliers: [...row.suppliers].sort() }))

  return (
    <div
      className="dashboard atelier-dashboard"
      style={{
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'center',
        alignItems: 'center',
        minHeight: 'calc(100vh - 160px)',
      }}
    >
      <div
        style={{
          textAlign: 'center',
          padding: '1.25rem 1rem 1.5rem',
        }}
      >
        <div
          style={{
            fontSize: '1.5rem',
            fontWeight: 500,
            letterSpacing: '-0.01em',
            color: '#2c2520',
          }}
        >
          Welcome back · {getGreeting()}
        </div>
        <div
          style={{
            marginTop: '0.35rem',
            fontSize: '0.95rem',
            color: '#6b5e54',
          }}
        >
          Wishing you a peaceful and productive day
        </div>
      </div>
      <section
        className="panel atelier-panel overview-panel"
        style={{
          width: '100%',
          maxWidth: '580px',
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        <div className="panel-header pricing-dashboard-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#856347" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
              <line x1="6" y1="19" x2="6" y2="14" />
              <line x1="12" y1="19" x2="12" y2="10" />
              <line x1="18" y1="19" x2="18" y2="6" />
            </svg>
            <h3 style={{ margin: 0 }}>Pricing Dashboard</h3>
          </div>
          <div className="dashboard-period-controls">
            <input
              id="pricing-dashboard-date"
              type="date"
              aria-label="Select dashboard date"
              value={selectedDate}
              onChange={(event) => {
                const nextDate = event.target.value
                setSelectedDate(nextDate)
                if (nextDate) {
                  setSelectedMonth(nextDate.slice(0, 7))
                }
              }}
            />
          </div>
        </div>

        {isInitialLoading ? (
          <p className="muted compact">Loading pricing summary?</p>
        ) : !summary ? (
          <p className="muted compact">Dashboard summary is unavailable right now.</p>
        ) : (
          <>
            <div className="pricing-summary-grid atelier-pricing-grid">
              {pricingMetrics.map((metric) => (
                <div
                  key={metric.label}
                  className="pricing-metric-card atelier-metric-card"
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    justifyContent: 'space-between',
                    padding: '1rem 1.1rem',
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '0.7rem' }}>
                    <span
                      style={{
                        width: '36px',
                        height: '36px',
                        borderRadius: '50%',
                        background: 'rgba(133, 99, 71, 0.14)',
                        display: 'inline-flex',
                        alignItems: 'center',
                        justifyContent: 'center',
                        flexShrink: 0,
                      }}
                    >
                      {metric.icon}
                    </span>
                    <span className="pricing-metric-label" style={{ fontSize: '0.84rem', lineHeight: 1.25 }}>
                      {metric.label}
                    </span>
                  </div>
                  <strong
                    className="pricing-metric-value"
                    style={{ alignSelf: 'flex-end', fontSize: '1.35rem', marginTop: '0.75rem' }}
                  >
                    {metric.value}
                  </strong>
                </div>
              ))}
            </div>
          </>
        )}
      </section>
    </div>
  )
}

export default Dashboard
