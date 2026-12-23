import { useState } from 'react'
import {
  discoverProductPrices,
  lookupBarcode,
  runPricingAnalysis,
  submitManagerDecision,
  syncWorkflowToPos,
  updateProductSellingPrice,
} from '../services/api'

const SAMPLE_BARCODES = [
  { label: "Levi's Shirt (CSV)", code: '5401268881786' },
  { label: 'U.S. Polo T-Shirt (CSV)', code: '8905706082034' },
  { label: 'Allen Solly Top (CSV)', code: '8909238221268' },
  { label: 'Unknown Barcode Test', code: '9990001112223' },
]

const EMPTY_MANUAL = {
  barcode: '',
  brand: '',
  product_name: '',
  category: '',
  sub_category: '',
  gender_segment: 'Men',
  size: '',
  colour: '',
  mrp: '',
  purchase_cost: '',
}

const DEFAULT_MIN_MARGIN_PCT = 10

function formatCurrency(value) {
  if (value === null || value === undefined || value === '') return '-'
  const num = Number(value)
  return Number.isFinite(num) ? `₹${num.toFixed(2)}` : '-'
}

function formatCurrencyOrNA(value, currency = null) {
  if (value === null || value === undefined || value === '') return 'Not available'
  const num = Number(value)
  if (!Number.isFinite(num)) return 'Not available'
  const cur = String(currency || '').trim().toUpperCase()
  if (!cur || cur === 'INR' || cur === '₹') {
    return `₹${num.toFixed(2)}`
  }
  return `${cur} ${num.toFixed(2)}`
}

function formatPercent(value) {
  if (value === null || value === undefined || value === '') return '-'
  const num = Number(value)
  return Number.isFinite(num) ? `${num.toFixed(2)}%` : '-'
}

function formatPercentOrNA(value) {
  if (value === null || value === undefined || value === '') return 'Not available'
  const num = Number(value)
  return Number.isFinite(num) ? `${num.toFixed(2)}%` : 'Not available'
}

function formatTimestamp(value) {
  if (!value) return '-'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString()
}

function formatProviderLabel(provider, aiMode) {
  const normalizedProvider = String(provider || '').toLowerCase()
  const normalizedMode = String(aiMode || '').toLowerCase()

  if (normalizedProvider === 'groq' || normalizedMode.startsWith('groq')) {
    return 'Groq'
  }
  if (normalizedProvider === 'gemini' || normalizedMode.startsWith('gemini')) {
    return 'Gemini'
  }
  if (
    normalizedProvider === 'deterministic' ||
    normalizedMode === 'deterministic_fallback'
  ) {
    return 'Deterministic Python Fallback'
  }
  return provider ? String(provider) : 'Not recorded (legacy)'
}

function formatAiModeLabel(aiMode) {
  const labels = {
    groq: 'Groq Primary',
    groq_fallback: 'Groq Alternate Fallback',
    gemini: 'Gemini Primary',
    gemini_fallback: 'Gemini Alternate Fallback',
    deterministic_fallback: 'Deterministic Python Fallback',
  }
  if (!aiMode) return 'Not recorded'
  return labels[aiMode] || String(aiMode)
}

function classifyAttempt(attempt) {
  const rawStatus = String(attempt?.status || '').toLowerCase()
  const isFallback = String(attempt?.mode || '').toLowerCase().includes('fallback')
  const providerLabel = formatProviderLabel(attempt?.provider, attempt?.mode)

  let statusLabel = attempt?.status || 'Unknown'
  let statusKind = 'error'

  if (rawStatus === 'ok') {
    statusLabel = isFallback ? 'Succeeded (Fallback)' : 'Succeeded'
    statusKind = 'ok'
  } else if (rawStatus === 'timeout') {
    statusLabel = 'Timeout'
    statusKind = 'timeout'
  } else if (rawStatus.startsWith('http_')) {
    statusLabel = `HTTP ${rawStatus.slice(5)} Error`
    statusKind = 'http'
  } else if (rawStatus === 'request_error') {
    statusLabel = 'Request Error'
    statusKind = 'error'
  } else if (rawStatus === 'malformed_response') {
    statusLabel = 'Malformed Response'
    statusKind = 'error'
  } else if (rawStatus === 'empty_response') {
    statusLabel = 'Empty Response'
    statusKind = 'error'
  }

  return {
    providerLabel,
    tierLabel: isFallback ? 'Fallback Tier' : 'Primary Tier',
    isFallback,
    statusLabel,
    statusKind,
  }
}

function describePricingStrategy(strategy) {
  const descriptions = {
    competitor_benchmarked:
      'Competitor Benchmarked: Targets 2% below average market price while respecting the minimum margin cost floor and MRP.',
    cost_and_mrp_baseline:
      'Cost & MRP Baseline Fallback: Targets 10% off MRP bounded by the minimum margin cost floor because live competitor prices were unavailable.',
    manager_modified:
      'Manager Modified: Recalculated strictly in Python from the manager-entered selling price against cost floor and MRP constraints.',
  }
  return descriptions[strategy] || 'Strategy details not recorded.'
}

function ProviderAttemptsList({
  attempts,
  emptyLabel = 'No provider execution log recorded (legacy workflow).',
}) {
  if (!attempts || attempts.length === 0) {
    return <p className="muted compact">{emptyLabel}</p>
  }
  return (
    <ul className="attempts-list">
      {attempts.map((attempt, idx) => {
        const info = classifyAttempt(attempt)
        return (
          <li key={`${attempt.provider}-${attempt.model}-${idx}`}>
            <div className="attempt-main">
              <span className="attempt-order">#{idx + 1}</span>
              <span>
                <strong>{info.providerLabel}</strong> ·{' '}
                <code>{attempt.model || '-'}</code>
              </span>
              {info.isFallback && (
                <span className="attempt-tier-pill">{info.tierLabel}</span>
              )}
            </div>
            <span className={`attempt-badge ${info.statusKind}`}>
              {info.statusLabel}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

function formatPriceDifference(diff) {
  if (diff === null || diff === undefined) return 'Unavailable'
  const num = Number(diff)
  if (!Number.isFinite(num)) return 'Unavailable'
  if (num < 0) return `₹${Math.abs(num).toFixed(2)} below market avg`
  if (num > 0) return `₹${num.toFixed(2)} above market avg`
  return 'Matches market avg'
}

export function WorkflowDetailSections({
  workflow,
  showProductSummary = false,
  onWorkflowChange,
  onError,
}) {
  const [modifiedPrice, setModifiedPrice] = useState(
    String(workflow?.final_selling_price ?? workflow?.recommended_price ?? '')
  )
  const [managerNotes, setManagerNotes] = useState(workflow?.manager_notes || '')
  const [overrideConstraints, setOverrideConstraints] = useState(false)
  const [loadingDecision, setLoadingDecision] = useState(false)
  const [loadingPos, setLoadingPos] = useState(false)

  if (!workflow) return null

  const product = workflow.product || {}
  const analysis = workflow.analysis || {}
  const constraints = analysis.constraints || {}
  const competitorData = workflow.competitor_data || {}
  const recommendation = workflow.recommendation || {}
  const providerAttempts = Array.isArray(recommendation.provider_attempts)
    ? recommendation.provider_attempts
    : []

  const platformStatuses = Array.isArray(competitorData.platform_statuses)
    ? competitorData.platform_statuses
    : []
  const platformsSearched =
    (competitorData.platforms_checked || []).length > 0
      ? competitorData.platforms_checked
      : platformStatuses.map((st) => st.platform).filter(Boolean)
  const unavailablePlatforms = platformStatuses.filter((st) => st.status !== 'ok')
  const validMatchCount =
    analysis.competitor_count ?? (competitorData.matches || []).length
  const marketRangeText =
    analysis.min_competitor_price != null && analysis.max_competitor_price != null
      ? `${formatCurrency(analysis.min_competitor_price)} – ${formatCurrency(
          analysis.max_competitor_price
        )}`
      : 'Unavailable'

  const minMarginPct = constraints.min_margin_pct ?? DEFAULT_MIN_MARGIN_PCT
  const minValidFloor =
    constraints.min_valid_selling_price ?? analysis.cost_floor_price
  const isModified =
    workflow.status === 'MODIFIED_AND_APPROVED' ||
    (workflow.recommended_price != null &&
      workflow.final_selling_price != null &&
      Number(workflow.recommended_price) !== Number(workflow.final_selling_price))

  const providerLabel = formatProviderLabel(
    recommendation.provider,
    recommendation.ai_mode
  )
  const isFallbackUsed = String(recommendation.ai_mode || '')
    .toLowerCase()
    .includes('fallback')
  const isDeterministicMode =
    String(recommendation.ai_mode || '').toLowerCase() === 'deterministic_fallback'
  const modelDisplay =
    recommendation.model_used ||
    (isDeterministicMode ? 'python_template' : 'Not recorded (legacy)')

  const hasFailedConstraints = constraints.constraints_passed === false
  const isPending = workflow.status === 'PENDING_APPROVAL'
  const isApproved =
    workflow.status === 'APPROVED' ||
    workflow.status === 'MODIFIED_AND_APPROVED'

  async function handleManagerDecision(decision) {
    if (!isPending) return

    if (decision === 'APPROVE' && hasFailedConstraints) {
      if (!overrideConstraints || !managerNotes.trim()) {
        onError?.(
          'This recommendation failed pricing constraints. Check the override box and enter manager justification notes to approve anyway, or reject/modify.'
        )
        return
      }
    }

    let numericModifiedPrice
    if (decision === 'MODIFY') {
      const rawPrice = String(modifiedPrice ?? '').trim()
      numericModifiedPrice = Number(rawPrice)
      if (!rawPrice || !Number.isFinite(numericModifiedPrice) || numericModifiedPrice <= 0) {
        onError?.(
          'Please enter a valid positive selling price greater than ₹0.00 before submitting Modify & Approve.'
        )
        return
      }
    }

    onError?.('')
    setLoadingDecision(true)

    try {
      const payload = {
        decision,
        manager_notes: managerNotes,
        ...(decision === 'APPROVE' && hasFailedConstraints
          ? { override_constraints: overrideConstraints }
          : {}),
        ...(decision === 'MODIFY'
          ? { modified_price: numericModifiedPrice }
          : {}),
      }
      const updated = await submitManagerDecision(workflow.id, payload)
      setModifiedPrice(
        String(updated.final_selling_price ?? updated.recommended_price ?? '')
      )
      setManagerNotes(updated.manager_notes || '')

      if (
        (updated.status === 'APPROVED' || updated.status === 'MODIFIED_AND_APPROVED') &&
        !updated.pos_synced
      ) {
        try {
          const res = await syncWorkflowToPos(updated.id)
          onWorkflowChange?.(
            res.workflow,
            `Decision recorded (${updated.status}) and automatically synced to Mock POS (${res.pos_record.pos_reference_id}).`
          )
        } catch (posErr) {
          onWorkflowChange?.(
            updated,
            `Manager decision recorded: ${updated.status}`
          )
          onError?.(`Approved, but automatic Mock POS sync failed: ${posErr.message}`)
        }
      } else {
        onWorkflowChange?.(updated, `Manager decision recorded: ${updated.status}`)
      }
    } catch (err) {
      onError?.(err.message)
    } finally {
      setLoadingDecision(false)
    }
  }

  async function handlePosSync() {
    if (!isApproved || workflow.pos_synced) return
    onError?.('')
    setLoadingPos(true)

    try {
      const res = await syncWorkflowToPos(workflow.id)
      onWorkflowChange?.(
        res.workflow,
        `Synced to Mock POS (${res.pos_record.pos_reference_id}). Existing POS remains system of record.`
      )
    } catch (err) {
      onError?.(err.message)
    } finally {
      setLoadingPos(false)
    }
  }

  return (
    <>
      {showProductSummary && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h3>
                Product &amp; Supplier Details (Workflow #{workflow.id})
              </h3>
              <p className="muted">
                Source: <code>{workflow.product_source || product.source || '-'}</code>{' '}
                · Thread: <code>{workflow.thread_id || '-'}</code>
              </p>
            </div>
            <span className={`status-tag ${workflow.status}`}>{workflow.status}</span>
          </div>

          <div className="detail-grid">
            <div>
              <strong>Product ID:</strong> {product.product_id || '-'}
            </div>
            <div>
              <strong>Supplier:</strong>{' '}
              {product.supplier_name || product.supplier_id || '-'}
            </div>
            <div>
              <strong>Product:</strong> {product.product_name || '-'}
            </div>
            <div>
              <strong>Brand:</strong> {product.brand || '-'}
            </div>
            <div>
              <strong>Barcode:</strong> {product.barcode || workflow.barcode || '-'}
            </div>
            <div>
              <strong>Category:</strong> {product.category || '-'} (
              {product.sub_category || 'General'})
            </div>
            <div>
              <strong>Gender:</strong> {product.gender_segment || '-'}
            </div>
            <div>
              <strong>Colour / Size:</strong> {product.colour || '-'}{' '}
              {product.size ? `/ ${product.size}` : ''}
            </div>
            <div>
              <strong>MRP:</strong> {formatCurrency(product.mrp)}
            </div>
            <div>
              <strong>Purchase Cost:</strong> {formatCurrency(product.purchase_cost)}
            </div>
          </div>
        </section>
      )}

      <section className="panel">
        <h3>
          {competitorData.discovery_mode === 'universal'
            ? '3. Universal Search-Engine Competitor Discovery (FashionHub MCP)'
            : '3. Competitor Price Research (FashionHub MCP Server)'}
        </h3>
        <p className="muted">
          {competitorData.summary || 'No competitor research summary recorded.'}
        </p>

        {competitorData.discovery_mode === 'universal' ? (
          <UniversalDiscoveredWebsitesSection data={competitorData} />
        ) : (
          <div className="table-responsive">
            {(competitorData.matches || []).length > 0 ? (
              <table className="data-table">
                <thead><tr><th>Website</th><th>Product</th><th>Price</th><th>Link</th></tr></thead>
                <tbody>
                  {competitorData.matches.map((match, index) => (
                    <tr key={`${match.product_url || match.retailer || index}-${index}`}>
                      <td>{match.retailer || match.platform || '-'}</td>
                      <td>{match.product_name || match.title || '-'}</td>
                      <td>{formatCurrencyOrNA(match.selling_price, match.currency)}</td>
                      <td>{match.product_url ? <a href={match.product_url} target="_blank" rel="noreferrer">Open</a> : '-'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <p className="muted">No competitor listings were found.</p>
            )}
          </div>
        )}
      </section>
    </>
  )
}

function formatRetailerStatus(status) {
  const s = String(status || '').toLowerCase()
  if (s === 'ok' || s === 'success') return 'success'
  if (s === 'parse_error' || s === 'error') return 'error'
  if (s === 'blocked') return 'blocked'
  if (s === 'no_results') return 'no_results'
  return status || 'unknown'
}

function PlatformStatusCards({ platformStatuses }) {
  return (
    <div className="platform-badges">
      {platformStatuses.map((st) => {
        const rawCount = st.raw_count ?? st.match_count ?? 0
        const rejectedCount = st.rejected_count ?? 0
        const displayStatus = formatRetailerStatus(st.status)
        const reasons = Object.entries(st.rejection_reasons || {})
          .map(([reason, count]) => `${reason.replace(/_/g, ' ')}: ${count}`)
          .join(', ')

        return (
          <div key={st.platform} className={`platform-chip ${st.status}`}>
            <div className="platform-chip-top">
              <div>
                <strong>{st.platform}:</strong> {displayStatus}
              </div>
              {st.search_url && (
                <a
                  href={st.search_url}
                  target="_blank"
                  rel="noreferrer"
                  className="platform-search-link"
                >
                  Search Site ↗
                </a>
              )}
            </div>
            <div className="platform-diag">
              Extracted {rawCount} · Matched {st.match_count ?? 0} · Rejected{' '}
              {rejectedCount}
            </div>
            {reasons && (
              <div className="platform-reasons">Rejected: {reasons}</div>
            )}
            {!reasons && st.status !== 'ok' && st.message && (
              <div className="platform-reasons">{st.message}</div>
            )}
          </div>
        )
      })}
    </div>
  )
}

function isIndianCurrency(currency) {
  const value = String(currency || '').trim().toUpperCase()
  return !value || value === 'INR' || value === '₹'
}

function UniversalDiscoveredWebsitesSection({ data }) {
  const discovered = data?.discovered_results || []
  const searchStage = data?.search_stage || {}
  const pricedRows = discovered.filter((record) => {
    const page = record.page_verified || {}
    const price = Number(page.selling_price)
    if (!Number.isFinite(price) || price <= 0 || !isIndianCurrency(page.currency)) return false
    if (typeof record.used_in_pricing === 'boolean') return record.used_in_pricing
    return record.attribute_match !== false && record.classification !== 'Barcode mismatch'
  })

  if (pricedRows.length === 0) {
    if (['api_key_required', 'error', 'unsupported_provider'].includes(searchStage.status)) {
      return (
        <div className="read-only-note" role="alert">
          Search via {searchStage.provider || 'the configured provider'} failed:{' '}
          {searchStage.message || 'Check the backend search-provider configuration.'}
        </div>
      )
    }
    return (
      <div className="read-only-note">
        No Indian selling prices were found across {discovered.length} discovered page(s).
      </div>
    )
  }

  return (
    <div className="table-responsive">
      <table className="data-table discovered-price-table">
        <thead>
          <tr>
            <th>Website</th>
            <th>Selling Price (INR)</th>
            <th>Link</th>
          </tr>
        </thead>
        <tbody>
          {pricedRows.map((record, index) => {
            const page = record.page_verified || {}
            const url = page.product_page_url || record.google_indexed?.url
            return (
              <tr key={`${url || page.retailer_name || 'listing'}-${index}`}>
                <td><strong>{page.retailer_name || 'Website'}</strong></td>
                <td><strong>{formatCurrencyOrNA(page.selling_price, page.currency)}</strong></td>
                <td>
                  {url ? <a href={url} target="_blank" rel="noreferrer">Open ↗</a> : '-'}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

function MultiWebsiteComparisonPanel({
  compareResult,
  manualPurchaseCost = null,
  manualMrp = null,
  onQuickDecision = null,
}) {
  const [quickPrice, setQuickPrice] = useState('')
  const [quickBusy, setQuickBusy] = useState(false)
  if (!compareResult) return null

  const items = compareResult.matches || []
  const prices = items
    .map((item) => Number(item.selling_price))
    .filter((n) => Number.isFinite(n) && n > 0)
  const fallbackLowest = prices.length ? Math.min(...prices) : null
  const fallbackHighest = prices.length ? Math.max(...prices) : null
  const fallbackAvg = prices.length
    ? prices.reduce((sum, p) => sum + p, 0) / prices.length
    : null

  const compSummary = compareResult.competitor_price_summary || {}
  const lowestPrice = compSummary.lowest_price ?? fallbackLowest
  const highestPrice = compSummary.highest_price ?? fallbackHighest
  const avgPrice = compSummary.average_price ?? fallbackAvg

  const target = compareResult.product || {}
  const rawExistingPricing = compareResult.existing_product_pricing || {
    existing_selling_price: null,
    mrp: target.mrp ?? null,
    purchase_cost: target.purchase_cost ?? null,
  }
  const existingPricing = {
    ...rawExistingPricing,
    mrp: rawExistingPricing.mrp ?? manualMrp ?? null,
    purchase_cost: manualPurchaseCost ?? rawExistingPricing.purchase_cost ?? null,
  }

  let aiRec = compareResult.ai_recommendation || {}
  const manualCost = Number(manualPurchaseCost)
  const existingCost = Number(rawExistingPricing.purchase_cost)
  const hasManualCostOverride =
    Number.isFinite(manualCost) &&
    manualCost > 0 &&
    (!Number.isFinite(existingCost) || manualCost !== existingCost)
  if (
    Number.isFinite(manualCost) &&
    manualCost > 0 &&
    (aiRec.status === 'insufficient_data' || hasManualCostOverride)
  ) {
    const cost = manualCost
    const mrpVal =
      existingPricing.mrp !== null && Number(existingPricing.mrp) > 0
        ? Number(existingPricing.mrp)
        : null
    const minMarginPct = Number(aiRec.min_margin_pct ?? DEFAULT_MIN_MARGIN_PCT)
    const minValid = Math.round((cost / (1 - minMarginPct / 100)) * 100) / 100
    let targetPrice
    let strategyNote
    if (avgPrice !== null && avgPrice > 0) {
      targetPrice = Math.round(avgPrice * 0.98 * 100) / 100
      strategyNote = `Targeted 2% below observed competitor average (₹${Number(avgPrice).toFixed(2)}) while enforcing the ${minMarginPct}% minimum-margin rule.`
    } else if (mrpVal !== null) {
      targetPrice = Math.round(mrpVal * 0.9 * 100) / 100
      strategyNote = `No live competitor price available; targeted 10% off MRP (₹${mrpVal.toFixed(2)}) while enforcing the ${minMarginPct}% minimum-margin rule.`
    } else {
      targetPrice = minValid
      strategyNote = `Calculated from your purchase cost (₹${cost.toFixed(2)}) using the ${minMarginPct}% minimum-margin rule.`
    }
    const recPrice =
      mrpVal !== null
        ? Math.min(mrpVal, Math.max(minValid, targetPrice))
        : Math.max(minValid, targetPrice)
    const profit = Math.round((recPrice - cost) * 100) / 100
    const marginPct = recPrice > 0 ? Math.round((profit / recPrice) * 10000) / 100 : 0
    const discountPct =
      mrpVal !== null && mrpVal > 0
        ? Math.round(((mrpVal - recPrice) / mrpVal) * 10000) / 100
        : null
    aiRec = {
      ...aiRec,
      status: mrpVal !== null ? 'ready' : 'partial_missing_mrp',
      recommended_selling_price: recPrice,
      recommended_discount_pct: discountPct,
      expected_profit: profit,
      expected_margin_pct: marginPct,
      min_valid_selling_price: minValid,
      min_margin_pct: minMarginPct,
      provider: 'deterministic_python',
      ai_mode: 'deterministic_preview',
      model_used: 'live_cost_preview',
      provider_attempts: [],
      competitor_price_comparison:
        avgPrice !== null
          ? `Observed competitor average is ₹${Number(avgPrice).toFixed(2)}. Recommended price ₹${recPrice.toFixed(2)} updates live as you enter Purchase Cost.`
          : 'No live competitor prices available; recommendation uses your MRP and Purchase Cost.',
      reason: strategyNote,
    }
  }
  const displayedQuickPrice =
    quickPrice === ''
      ? String(aiRec.recommended_selling_price ?? '')
      : quickPrice
  const existingSourceNote =
    existingPricing.existing_selling_price_source === 'pos_record'
      ? ' (Mock POS Synced)'
      : existingPricing.existing_selling_price_source === 'approved_workflow'
        ? ' (Approved Workflow)'
        : existingPricing.existing_selling_price_source === 'catalogue'
          ? ' (Catalogue)'
          : ''

  const recommendationTooltip = [
    `Existing Selling Price: ${existingPricing.existing_selling_price != null ? formatCurrency(existingPricing.existing_selling_price) : 'New Product'}`,
    `Competitor Market Average: ${formatCurrencyOrNA(avgPrice)}`,
    `Recommended Selling Price: ${formatCurrencyOrNA(aiRec.recommended_selling_price)}`,
    `Recommended Discount: ${formatPercentOrNA(aiRec.recommended_discount_pct)}`,
    `Expected Profit: ${formatCurrencyOrNA(aiRec.expected_profit)}`,
    `Min Allowed Price (${Number(aiRec.min_margin_pct ?? DEFAULT_MIN_MARGIN_PCT)}% Rule): ${formatCurrencyOrNA(aiRec.min_valid_selling_price)}`,
  ].join('\n')

  const productImageUrl =
    target.image_url ||
    items.find((item) => item.image_url)?.image_url ||
    (compareResult.discovered_results || []).find((r) => r.page_verified?.image_url)
      ?.page_verified?.image_url ||
    null

  return (
    <>
      <section className="panel pricing-comparison-panel">
        <div className="panel-header">
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            {productImageUrl && (
              <img
                src={productImageUrl}
                alt={target.product_name || compareResult.barcode || 'Product'}
                style={{
                  width: '56px',
                  height: '56px',
                  objectFit: 'cover',
                  borderRadius: '8px',
                  border: '1px solid #e5e7eb',
                  flexShrink: 0,
                }}
              />
            )}
            <div>

              <p className="comparison-product-caption">
                {target.product_name || 'Google Barcode Discovery'}
              </p>
            </div>
          </div>
        </div>

        <UniversalDiscoveredWebsitesSection data={compareResult} />

        {/* 3. Price Comparison Summary Table */}
        <div className="comparison-summary-section">
          <div className="table-responsive">
            <table className="data-table summary-price-table">
              <tbody>
                {existingPricing.existing_selling_price != null && (
                  <tr>
                    <td>Existing Selling Price{existingSourceNote}</td>
                    <td>{formatCurrencyOrNA(existingPricing.existing_selling_price)}</td>
                  </tr>
                )}
                {aiRec.status !== 'insufficient_data' && (
                  <tr
                    className="highlight-row"
                    title={recommendationTooltip}
                    aria-label={recommendationTooltip}
                    style={{ cursor: 'help' }}
                  >
                    <td><strong>AI Recommended Price</strong></td>
                    <td><strong>{formatCurrencyOrNA(aiRec.recommended_selling_price)}</strong></td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </section>

      {onQuickDecision && aiRec.status !== 'insufficient_data' && (
        <section className="panel" style={{ marginTop: '12px' }}>
          <div className="panel-header">
            <h3>Manager Approval</h3>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: '12px' }}>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
              <label htmlFor="manager-edited-price">Edit selling price (₹)</label>
              <input
                id="manager-edited-price"
                type="number"
                step="0.01"
                min="0.01"
                value={displayedQuickPrice}
                onChange={(e) => setQuickPrice(e.target.value)}
                style={{ width: '160px' }}
                disabled={quickBusy}
              />
            </div>
            <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
              <button
                type="button"
                className="btn-approval"
                disabled={quickBusy || !(Number(displayedQuickPrice) > 0)}
                onClick={async () => {
                  setQuickBusy(true)
                  const shownPrice = Number(displayedQuickPrice)
                  const recommendedPrice = Number(aiRec.recommended_selling_price)
                  const decision = shownPrice === recommendedPrice ? 'APPROVE' : 'MODIFY'
                  try { await onQuickDecision(decision, shownPrice) }
                  finally { setQuickBusy(false) }
                }}
              >Accept</button>
              <button
                type="button"
                className="btn-approval"
                disabled={quickBusy}
                onClick={async () => {
                  setQuickBusy(true)
                  try { await onQuickDecision('REJECT', null) }
                  finally { setQuickBusy(false) }
                }}
              >Reject</button>
            </div>
          </div>
        </section>
      )}
    </>
  )
}

function inferProductAttributes(title = '', snippet = '', existingBrand = '') {
  const text = `${title} ${snippet}`.trim()
  const lower = text.toLowerCase()

  // Gender detection
  let gender = ''
  if (/\b(women|womens|women's|woman|female|ladies|lady)\b/.test(lower)) {
    gender = 'Women'
  } else if (/\b(kids|kid|boys|boy|girls|girl|children|child)\b/.test(lower)) {
    gender = 'Kids'
  } else if (/\bunisex\b/.test(lower)) {
    gender = 'Unisex'
  } else if (/\b(men|mens|men's|man|male)\b/.test(lower)) {
    gender = 'Men'
  } else if (
    /\b(biba|aurelia|libas|vero moda|global desi|kurti|saree|sari|lehenga|anarkali|salwar|palazzo|dresses?|womenswear)\b/.test(lower) ||
    /\b(biba|aurelia|libas|vero moda|only|w)\b/.test((existingBrand || '').trim().toLowerCase())
  ) {
    gender = 'Women'
  }

  // Category detection
  let category = ''
  const categoryRules = [
    [/\b(t-?shirt|tee)\b/, 'T-Shirts'],
    [/\bkurth?is?\b/, 'Kurthi'],
    [/\bkurtas?\b/, 'Kurtas'],
    [/\bsaree|sari\b/, 'Sarees'],
    [/\bdress|dresses\b/, 'Dresses'],
    [/\bjeans\b/, 'Jeans'],
    [/\bshorts?\b/, 'Shorts'],
    [/\btrousers?|pants?|chinos?|joggers?\b/, 'Trousers'],
    [/\bjackets?|blazer\b/, 'Jackets'],
    [/\bhoodies?|sweatshirts?\b/, 'Sweatshirts'],
    [/\bsweaters?\b/, 'Sweaters'],
    [/\bshirt\b/, 'Shirts'],
    [/\btop|tops\b/, 'Tops'],
    [/\bshoes?|sneakers?|boots?|sandals?\b/, 'Footwear'],
  ]
  for (const [re, label] of categoryRules) {
    if (re.test(lower)) {
      category = label
      break
    }
  }

  // Colour detection
  let colour = ''
  const colours = [
    'Off-White', 'Off White', 'Sky Blue', 'Light Blue', 'Dark Blue', 'Medium Blue',
    'Navy', 'Black', 'White', 'Blue', 'Aqua', 'Turquoise', 'Cyan', 'Teal',
    'Green', 'Mint', 'Sage', 'Emerald', 'Olive', 'Red', 'Maroon', 'Burgundy',
    'Wine', 'Crimson', 'Rust', 'Coral', 'Peach', 'Orange', 'Yellow', 'Mustard',
    'Gold', 'Pink', 'Rose', 'Magenta', 'Fuchsia', 'Purple', 'Lavender', 'Lilac',
    'Mauve', 'Plum', 'Grey', 'Gray', 'Charcoal', 'Silver', 'Brown', 'Tan',
    'Taupe', 'Beige', 'Khaki', 'Cream', 'Ivory', 'Indigo', 'Multicolor',
  ]
  for (const col of colours) {
    if (new RegExp(`\\b${col.toLowerCase()}\\b`).test(title.toLowerCase()) ||
        new RegExp(`\\b${col.toLowerCase()}\\b`).test(lower)) {
      colour = col
      break
    }
  }

  // Brand fallback from discovered text if structured brand was missing
  let brand = (existingBrand || '').trim()
  if (!brand && title) {
    const knownBrands = [
      "Levi's", 'Levis', 'BIBA', 'Adidas', 'Nike', 'Puma', 'Zara', 'H&M',
      'Allen Solly', 'Van Heusen', 'Peter England', 'Louis Philippe',
      'U.S. Polo Assn.', 'Tommy Hilfiger', 'Calvin Klein', 'Jack & Jones',
      'Vero Moda', 'Only', 'W', 'Aurelia', 'Fabindia', 'Libas', 'Max',
      'Pantaloons', 'Pepe Jeans', 'Wrangler', 'Lee', 'Arrow', 'Flying Machine',
    ]
    for (const b of knownBrands) {
      if (new RegExp(`\\b${b.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`, 'i').test(text)) {
        brand = b === 'Levis' ? "Levi's" : b
        break
      }
    }
  }

  return { brand, category, gender, colour }
}

function PricingWorkflow({
  googleSearchConfigured = false,
  catalogProducts = [],
  onWorkflowUpdated,
  onApprovalComplete,
  onGlobalMessage,
  onGlobalError,
}) {
  const [barcodeInput, setBarcodeInput] = useState('')
  const [lookupResult, setLookupResult] = useState(null)
  const [manualForm, setManualForm] = useState(EMPTY_MANUAL)
  const [compareResult, setCompareResult] = useState(null)
  const [workflow, setWorkflow] = useState(null)

  const [loadingLookup, setLoadingLookup] = useState(false)
  const [loadingCompare, setLoadingCompare] = useState(false)
  const [loadingAnalyze, setLoadingAnalyze] = useState(false)
  const [editingSellingPrice, setEditingSellingPrice] = useState(false)
  const [sellingPriceInput, setSellingPriceInput] = useState('')
  const [savingSellingPrice, setSavingSellingPrice] = useState(false)
  const [errorMsg, setErrorMsg] = useState('')
  const [infoMsg, setInfoMsg] = useState('')

  function reportError(msg) {
    setErrorMsg(msg)
  }

  function reportSuccess(msg) {
    setInfoMsg(msg)
  }

  async function handleQuickManagerDecision(decision, modifiedPrice) {
    const product = compareResult?.product || {}
    const barcode = String(manualForm.barcode || compareResult?.barcode || barcodeInput || '').trim()
    const knownProduct = Boolean(lookupResult?.found && !lookupResult.requires_manual_entry)
    const manualProduct = {
      ...manualForm,
      barcode,
      brand: String(manualForm.brand || product.brand || '').trim(),
      product_name: String(manualForm.product_name || product.product_name || '').trim(),
      category: String(manualForm.category || product.category || '').trim(),
      sub_category: String(manualForm.sub_category || product.sub_category || '').trim(),
      gender_segment: String(manualForm.gender_segment || product.gender_segment || '').trim(),
      size: String(manualForm.size || product.size || '').trim(),
      colour: String(manualForm.colour || product.colour || '').trim(),
      mrp: Number(manualForm.mrp || product.mrp),
      purchase_cost: Number(manualForm.purchase_cost || product.purchase_cost),
    }
    if (!barcode || (!knownProduct && (
      !manualProduct.brand || !manualProduct.product_name || !manualProduct.category ||
      !manualProduct.gender_segment || !manualProduct.colour ||
      !Number.isFinite(manualProduct.mrp) || manualProduct.mrp <= 0 ||
      !Number.isFinite(manualProduct.purchase_cost) || manualProduct.purchase_cost <= 0
    ))) {
      reportError('Complete the product details, MRP, and purchase cost before submitting a manager decision.')
      return
    }

    setLoadingAnalyze(true)
    reportError('')
    reportSuccess('')
    try {
      const pending = await runPricingAnalysis(knownProduct
        ? { barcode, discovery_mode: 'universal' }
        : { barcode, discovery_mode: 'universal', manual_product: manualProduct })
      let updated = await submitManagerDecision(pending.id, {
        decision,
        ...(decision === 'MODIFY' ? { modified_price: modifiedPrice } : {}),
      })
      let message = `Manager decision recorded: ${updated.status}.`
      if (['APPROVED', 'MODIFIED_AND_APPROVED'].includes(updated.status) && !updated.pos_synced) {
        try {
          const result = await syncWorkflowToPos(updated.id)
          updated = result.workflow
          message = `Manager decision recorded and synced to Mock POS (${result.pos_record.pos_reference_id}).`
        } catch (syncError) {
          message = `Manager decision recorded: ${updated.status}. Mock POS sync failed: ${syncError.message}`
        }
      }
      setWorkflow(updated)
      setCompareResult(null)
      reportSuccess(message)
      onWorkflowUpdated?.()
      if (['APPROVED', 'MODIFIED_AND_APPROVED'].includes(updated.status)) {
        onApprovalComplete?.(message)
      }
    } catch (err) {
      reportError(err.message)
    } finally {
      setLoadingAnalyze(false)
    }
  }

  async function runUniversalCompare(payload) {
    reportError('')
    reportSuccess('')
    setLoadingCompare(true)
    try {
      const requestPayload = { ...payload, discovery_mode: 'universal' }
      const result = await discoverProductPrices(requestPayload)
      setCompareResult(result)

      // Preserve entered barcode & populate discovered product title/brand/MRP if identification missed.
      // Purchase cost is NEVER auto-filled — it must always be entered manually.
      if (!result.identification?.found) {
        const resBarcode = (result.barcode || payload.barcode || '').trim()
        const resProd = result.product || {}
        const firstMatchWithMrp = (result.matches || []).find(
          (m) => m.mrp !== null && m.mrp !== undefined && Number(m.mrp) > 0
        )
        const firstDiscoveredWithMrp = (result.discovered_results || []).find((rec) => {
          const pv = rec.page_verified || {}
          return (
            pv.mrp !== null &&
            pv.mrp !== undefined &&
            Number(pv.mrp) > 0 &&
            isIndianCurrency(pv.currency)
          )
        })
        const firstMatchSelling = (result.matches || []).find(
          (m) => m.selling_price !== null && m.selling_price !== undefined && Number(m.selling_price) > 0
        )
        const mrpSameAsSelling =
          Boolean(resProd.mrp_same_as_selling_price) ||
          (!firstMatchWithMrp && !firstDiscoveredWithMrp && Boolean(firstMatchSelling))
        const fetchedMrp =
          (resProd.mrp && Number(resProd.mrp) > 0 ? resProd.mrp : null) ??
          (result.existing_product_pricing?.mrp && Number(result.existing_product_pricing.mrp) > 0
            ? result.existing_product_pricing.mrp
            : null) ??
          (firstMatchWithMrp ? firstMatchWithMrp.mrp : null) ??
          (firstDiscoveredWithMrp ? firstDiscoveredWithMrp.page_verified.mrp : null)
        const fetchedBrand =
          resProd.brand ||
          (result.matches || []).find((m) => m.brand)?.brand ||
          ''
        const firstSnippet =
          (result.discovered_results || [])
            .map((r) => `${r.google_indexed?.title || ''} ${r.google_indexed?.snippet || ''}`)
            .join(' ')
        const inferred = inferProductAttributes(
          resProd.product_name || '',
          firstSnippet,
          fetchedBrand
        )
        setLookupResult((prevLookup) =>
          prevLookup
            ? {
                ...prevLookup,
                message:
                  resProd.product_name
                    ? `Discovered "${resProd.product_name}" on Google-indexed pages. ${
                        fetchedMrp
                          ? mrpSameAsSelling
                            ? `MRP ₹${Number(fetchedMrp).toFixed(2)} (same as selling price — no discount listed); `
                            : `MRP ₹${Number(fetchedMrp).toFixed(2)} fetched automatically; `
                          : 'MRP not found online — '
                      }enter Purchase Cost (and Size if needed) manually below.`
                    : prevLookup.message,
              }
            : {
                found: false,
                requires_manual_entry: true,
                source: 'unknown',
                product: null,
                prefill: { barcode: resBarcode },
                message:
                  result.identification?.message ||
                  'Barcode was not identified externally. Google discovery completed; enter Purchase Cost manually below.',
              }
        )
        setManualForm((prev) => ({
          ...prev,
          barcode: prev.barcode || resBarcode,
          brand: prev.brand || inferred.brand || '',
          product_name: prev.product_name || resProd.product_name || '',
          category: prev.category || resProd.category || inferred.category || '',
          gender_segment: inferred.gender || prev.gender_segment || 'Men',
          colour: prev.colour || resProd.colour || inferred.colour || '',
          size: prev.size || resProd.size || '',
          mrp: prev.mrp || (fetchedMrp ? String(fetchedMrp) : ''),
        }))
      }

      const searchStatus = result.search_stage?.status
      if (['api_key_required', 'error', 'unsupported_provider'].includes(searchStatus)) {
        reportError(
          result.search_stage?.message ||
            'Google Search API is unavailable. Check the backend search-provider configuration.'
        )
      }
    } catch (err) {
      reportError(err.message)
    } finally {
      setLoadingCompare(false)
    }
  }

  async function handleLookup(targetCode) {
    if (loadingLookup || loadingAnalyze || loadingCompare) return
    const code = (targetCode ?? barcodeInput).trim()
    if (!code) {
      reportError('Please enter a barcode to look up.')
      return
    }

    setBarcodeInput(code)
    reportError('')
    reportSuccess('')
    setCompareResult(null)
    setWorkflow(null)
    setEditingSellingPrice(false)
    setSellingPriceInput('')
    setLoadingLookup(true)

    let shouldDirectBarcodeCompare = false
    try {
      const catalogMatchById = catalogProducts.find(
        (item) =>
          item.product_id &&
          String(item.product_id).trim().toUpperCase() === code.toUpperCase()
      )
      const lookupKey = catalogMatchById?.barcode
        ? String(catalogMatchById.barcode).trim()
        : code
      const result = await lookupBarcode(lookupKey)
      setLookupResult(result)

      if (result.requires_manual_entry) {
        const pre = result.prefill || {}
        setManualForm({
          ...EMPTY_MANUAL,
          barcode: code,
          brand: pre.brand || '',
          product_name: pre.product_name || '',
          category: pre.category || '',
          sub_category: pre.sub_category || '',
          gender_segment: pre.gender_segment || EMPTY_MANUAL.gender_segment,
          colour: pre.colour || '',
          size: pre.size || '',
          mrp: pre.mrp ? String(pre.mrp) : '',
        })
        shouldDirectBarcodeCompare = !result.external_lookup?.found
      }
    } catch (err) {
      reportError(err.message)
    } finally {
      setLoadingLookup(false)
    }

    if (shouldDirectBarcodeCompare) {
      await runUniversalCompare({ barcode: code })
    }
  }

  async function handleSaveSellingPrice() {
    if (!product || savingSellingPrice) return
    const nextPrice = Number(sellingPriceInput)
    if (!Number.isFinite(nextPrice) || nextPrice <= 0) {
      reportError('Enter a valid selling price greater than 0.')
      return
    }

    reportError('')
    reportSuccess('')
    setSavingSellingPrice(true)
    try {
      const res = await updateProductSellingPrice({
        barcode: product.barcode || '',
        product_id: product.product_id || '',
        selling_price: nextPrice,
      })
      const updatedProd = res.product || {
        ...product,
        catalog_selling_price: res.selling_price ?? nextPrice,
      }
      setLookupResult((prev) =>
        prev ? { ...prev, product: updatedProd } : prev
      )
      setWorkflow((prev) =>
        prev ? { ...prev, product: updatedProd } : prev
      )
      setEditingSellingPrice(false)
      onWorkflowUpdated?.()
    } catch (err) {
      reportError(err.message)
    } finally {
      setSavingSellingPrice(false)
    }
  }

  async function handleCompareFromExisting() {
    if (!lookupResult?.product) return
    await runUniversalCompare({
      barcode: lookupResult.product.barcode,
      product: {
        barcode: lookupResult.product.barcode || '',
        brand: lookupResult.product.brand || '',
        product_name: lookupResult.product.product_name,
        category: lookupResult.product.category || '',
        sub_category: lookupResult.product.sub_category || '',
        gender_segment: lookupResult.product.gender_segment || '',
        size: lookupResult.product.size || '',
        colour: lookupResult.product.colour || '',
        mrp: lookupResult.product.mrp || null,
        purchase_cost: lookupResult.product.purchase_cost || null,
      },
    })
  }

  async function handleRunWorkflowFromExisting() {
    if (!lookupResult?.product) return
    reportError('')
    reportSuccess('')
    setLoadingAnalyze(true)

    try {
      const wf = await runPricingAnalysis({
        barcode: lookupResult.product.barcode,
        discovery_mode: 'universal',
      })
      setWorkflow(wf)
      onWorkflowUpdated?.()
    } catch (err) {
      reportError(err.message)
    } finally {
      setLoadingAnalyze(false)
    }
  }

  async function handleManualSubmitAndAnalyze(e) {
    e.preventDefault()
    reportError('')
    reportSuccess('')
    setLoadingAnalyze(true)

    try {
      const payload = {
        barcode: manualForm.barcode.trim(),
        discovery_mode: 'universal',
        manual_product: {
          ...manualForm,
          barcode: manualForm.barcode.trim(),
          mrp: Number(manualForm.mrp),
          purchase_cost: Number(manualForm.purchase_cost),
        },
      }
      const wf = await runPricingAnalysis(payload)
      setWorkflow(wf)
      setLookupResult({
        found: true,
        requires_manual_entry: false,
        source: 'manual',
        product: wf.product,
        message: 'Manual product saved and analyzed.',
      })
      onWorkflowUpdated?.()
    } catch (err) {
      reportError(err.message)
    } finally {
      setLoadingAnalyze(false)
    }
  }

  const product = workflow?.product || lookupResult?.product
  const matchedCatalogProduct = product
    ? catalogProducts.find(
        (item) =>
          (product.barcode &&
            String(item.barcode || '').trim() ===
              String(product.barcode).trim()) ||
          (product.product_id &&
            String(item.product_id || '').trim().toUpperCase() ===
              String(product.product_id).trim().toUpperCase())
      )
    : null
  const displayedSellingPrice =
    product?.catalog_selling_price ??
    product?.selling_price ??
    matchedCatalogProduct?.selling_price ??
    null
  const isExistingProduct = Boolean(
    lookupResult && !lookupResult.requires_manual_entry && product
  )
  const isBusyRequest = loadingLookup || loadingAnalyze || loadingCompare

  return (
    <div className="dashboard">
      {/* Phase 3: Barcode Input and Lookup */}
      <section className="panel">
        <h3>Barcode Input & Product Identification</h3>
        <form
          className="barcode-form"
          onSubmit={(e) => {
            e.preventDefault()
            handleLookup()
          }}
        >
          <input
            type="text"
            placeholder="Enter barcode or Product ID (e.g., 5401268881786 or PRD-001)"
            value={barcodeInput}
            disabled={isBusyRequest}
            onChange={(e) => setBarcodeInput(e.target.value)}
          />
          <button type="submit" className="btn-primary pricing-theme-button" disabled={isBusyRequest}>
            {loadingLookup ? 'Searching...' : 'Lookup Barcode'}
          </button>
        </form>

        {errorMsg && <div className="alert error">{errorMsg}</div>}
        {infoMsg && <div className="alert success">{infoMsg}</div>}
      </section>

      {/* Phase 4: Identified Product OR Manual Entry Form */}
      {lookupResult && !lookupResult.requires_manual_entry && product && (
        <section className="panel">
          <div className="panel-header">
            <div>
              <h3>2. Product Identified</h3>
              <p className="muted">{lookupResult.message}</p>
            </div>
          </div>

          <div className="detail-grid">
            <div>
              <strong>Product ID:</strong> {product.product_id || '-'}
            </div>
            <div>
              <strong>Supplier:</strong>{' '}
              {product.supplier_name || product.supplier_id || '-'}
            </div>
            <div>
              <strong>Product:</strong> {product.product_name}
            </div>
            <div>
              <strong>Brand:</strong> {product.brand}
            </div>
            <div>
              <strong>Barcode:</strong> {product.barcode}
            </div>
            <div>
              <strong>Category:</strong> {product.category} (
              {product.sub_category || 'General'})
            </div>
            <div>
              <strong>Gender:</strong> {product.gender_segment}
            </div>
            <div>
              <strong>Colour / Size:</strong> {product.colour || '-'}{' '}
              {product.size ? `/ ${product.size}` : ''}
            </div>
            <div>
              <strong>MRP:</strong> {formatCurrency(product.mrp)}
            </div>
            <div>
              <strong>Purchase Cost:</strong>{' '}
              {formatCurrency(product.purchase_cost)}
            </div>
            <div>
              <strong>Selling Price:</strong>{' '}
              {editingSellingPrice ? (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: '6px', flexWrap: 'wrap' }}>
                  <input
                    type="number"
                    step="0.01"
                    min="0.01"
                    value={sellingPriceInput}
                    disabled={savingSellingPrice}
                    onChange={(e) => setSellingPriceInput(e.target.value)}
                    style={{ width: '110px', padding: '4px 8px' }}
                  />
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={savingSellingPrice}
                    onClick={handleSaveSellingPrice}
                    style={{ padding: '4px 10px', fontSize: '12px' }}
                  >
                    {savingSellingPrice ? 'Saving...' : 'Save'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={savingSellingPrice}
                    onClick={() => setEditingSellingPrice(false)}
                    style={{ padding: '4px 10px', fontSize: '12px' }}
                  >
                    Cancel
                  </button>
                </span>
              ) : (
                <span style={{ display: 'inline-flex', alignItems: 'center', gap: '8px' }}>
                  <span>
                    {displayedSellingPrice
                      ? formatCurrency(displayedSellingPrice)
                      : 'Not set'}
                  </span>
                  <button
                    type="button"
                    className="chip-btn"
                    onClick={() => {
                      const current = displayedSellingPrice ?? ''
                      setSellingPriceInput(current !== '' ? String(current) : '')
                      setEditingSellingPrice(true)
                    }}
                  >
                    Edit
                  </button>
                </span>
              )}
            </div>
          </div>
        </section>
      )}

      {lookupResult && lookupResult.requires_manual_entry && (
        <section className="panel">
          <h3>
            2. {manualForm.product_name ? 'Product Details Found — Complete Pricing Inputs' : 'Unknown Barcode — Manual Product Entry'}
          </h3>

          <form className="manual-form" onSubmit={handleManualSubmitAndAnalyze}>
            <div className="form-grid">
              <label>
                Barcode *
                <input
                  required
                  value={manualForm.barcode}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, barcode: e.target.value })
                  }
                />
              </label>
              <label>
                Brand *
                <input
                  required
                  placeholder="e.g., Levi's"
                  value={manualForm.brand}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, brand: e.target.value })
                  }
                />
              </label>
              <label>
                Product Name *
                <input
                  required
                  placeholder="e.g., Slim Fit Cotton Shirt"
                  value={manualForm.product_name}
                  onChange={(e) =>
                    setManualForm({
                      ...manualForm,
                      product_name: e.target.value,
                    })
                  }
                />
              </label>
              <label>
                Category *
                <input
                  required
                  placeholder="e.g., Shirts, Tops, Jeans"
                  value={manualForm.category}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, category: e.target.value })
                  }
                />
              </label>
              <label>
                Gender *
                <select
                  value={manualForm.gender_segment}
                  onChange={(e) =>
                    setManualForm({
                      ...manualForm,
                      gender_segment: e.target.value,
                    })
                  }
                >
                  <option value="Men">Men</option>
                  <option value="Women">Women</option>
                  <option value="Kids">Kids</option>
                  <option value="Unisex">Unisex</option>
                </select>
              </label>
              <label>
                Size
                <input
                  placeholder="e.g., M, L, 32"
                  value={manualForm.size}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, size: e.target.value })
                  }
                />
              </label>
              <label>
                Colour *
                <input
                  required
                  placeholder="e.g., White, Black"
                  value={manualForm.colour}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, colour: e.target.value })
                  }
                />
              </label>
              <label>
                MRP (₹) *
                <input
                  required
                  type="number"
                  min="1"
                  step="0.01"
                  value={manualForm.mrp}
                  onChange={(e) =>
                    setManualForm({ ...manualForm, mrp: e.target.value })
                  }
                />
              </label>
              <label>
                Purchase Cost (₹) *
                <input
                  required
                  type="number"
                  min="1"
                  step="0.01"
                  value={manualForm.purchase_cost}
                  onChange={(e) =>
                    setManualForm({
                      ...manualForm,
                      purchase_cost: e.target.value,
                    })
                  }
                />
              </label>
            </div>

          </form>
        </section>
      )}

      {/* Multi-Website Barcode Price Comparison (hidden once saved workflow is displayed to avoid duplicates) */}
      {compareResult && !workflow && (
        <MultiWebsiteComparisonPanel
          compareResult={compareResult}
          manualPurchaseCost={
            Number(manualForm.purchase_cost) > 0
              ? Number(manualForm.purchase_cost)
              : null
          }
          manualMrp={
            Number(manualForm.mrp) > 0 ? Number(manualForm.mrp) : null
          }
          onQuickDecision={handleQuickManagerDecision}
        />
      )}

      {/* Phase 5–10: Results from LangGraph Workflow */}
      {workflow && (
        <WorkflowDetailSections
          key={`${workflow.id}-${workflow.updated_at}`}
          workflow={workflow}
          onWorkflowChange={(updated, msg) => {
            setWorkflow(updated)
            reportSuccess(msg)
            onWorkflowUpdated?.()
            if (['APPROVED', 'MODIFIED_AND_APPROVED'].includes(updated.status)) {
              onApprovalComplete?.(msg)
            }
          }}
          onError={reportError}
        />
      )}
    </div>
  )
}

export default PricingWorkflow
