import { useCallback, useEffect, useState } from 'react'
import './App.css'
import clothesBg from './assets/clothes-bg.jpg'

import Sidebar from './components/Sidebar'
import Header from './components/Header'
import Dashboard from './pages/Dashboard'
import Login from './pages/Login'
import PricingWorkflow, { WorkflowDetailSections } from './pages/PricingWorkflow'
import {
  checkBackendHealth,
  fetchDashboardSummary,
  fetchManualProducts,
  fetchPosRecords,
  fetchSupplierProducts,
  fetchSuppliers,
  fetchWorkflowById,
  fetchWorkflows,
  submitManagerDecision,
  syncWorkflowToPos,
} from './services/api'

const TAB_TITLES = {
  overview: 'Overview',
  workflow: 'Barcode & Pricing Workflow',
  approvals: 'Manager Approval Queue',
  suppliers: 'Suppliers & Catalog Products',
  pos: 'POS Integration Log',
}

const WORKFLOW_FILTERS = [
  { value: '', label: 'All' },
  { value: 'PENDING_APPROVAL', label: 'Pending Approval' },
  { value: 'APPROVED', label: 'Approved' },
  { value: 'MODIFIED_AND_APPROVED', label: 'Modified and Approved' },
  { value: 'REJECTED', label: 'Rejected' },
]

const SESSION_STORAGE_KEY = 'fashionhub_session'

function formatPosReference(reference) {
  return String(reference || '').replace(/^MOCK-/i, '')
}

function formatProductName(name) {
  return String(name || '').replace(/\s*\|\s*Delivered in \d+ Minutes?\s*$/i, '').trim()
}

function formatRupees(value) {
  const amount = Number(value)
  return Number.isFinite(amount) ? `₹${amount.toFixed(2)}` : '-'
}

const supplierLogoDomains = {
  'SUP-001': 'levi.com',
  'SUP-002': 'arvindfashions.com',
  'SUP-003': 'pvh.com',
  'SUP-004': 'abfrl.com',
  'SUP-005': 'abfrl.com',
  'SUP-006': 'bestseller.com',
  'SUP-007': 'bestseller.com',
  'SUP-008': 'houseofanitadongre.com',
  'SUP-009': 'relianceretail.com',
  'SUP-010': 'giniandjony.com',
  'SUP-011': 'suditi.in',
  'SUP-012': 'biba.in',
  'SUP-013': 'peoplefashion.in',
  'SUP-014': 'basicslife.com',
  'SUP-015': 'pantaloons.com',
  'SUP-016': 'ralphlauren.com',
}

function getSupplierLogoUrl(supplierId) {
  const localLogos = {
    'SUP-002': '/logos/arvind-fashions.svg',
    'SUP-003': '/logos/pvh.svg',
  }
  if (localLogos[supplierId]) return localLogos[supplierId]
  const domain = supplierLogoDomains[supplierId]
  return domain ? `https://www.google.com/s2/favicons?domain=${domain}&sz=96` : ''
}

function downloadCsv(filename, columns, rows) {
  const escapeCell = (value) => `"${String(value ?? '').replace(/"/g, '""')}"`
  const csv = [columns, ...rows].map((row) => row.map(escapeCell).join(',')).join('\r\n')
  const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }))
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  URL.revokeObjectURL(url)
}

function readStoredSession() {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.sessionStorage.getItem(SESSION_STORAGE_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

function formatSyncTime(value) {
  if (!value) return '-'
  const timestamp = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`
  const date = new Date(timestamp)
  if (Number.isNaN(date.getTime())) return '-'
  return date.toLocaleString('en-IN', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
  })
}

function App() {
  const [session, setSession] = useState(() => readStoredSession())
  const [activeTab, setActiveTab] = useState('overview')
  const [backendStatus, setBackendStatus] = useState('Checking...')
  const [summary, setSummary] = useState(null)
  const [workflows, setWorkflows] = useState([])
  const [statusFilter, setStatusFilter] = useState('')
  const [selectedWorkflow, setSelectedWorkflow] = useState(null)
  const [loadingInitial, setLoadingInitial] = useState(true)
  const [loadingWorkflows, setLoadingWorkflows] = useState(false)
  const [loadingDetails, setLoadingDetails] = useState(false)
  const [busyWorkflowId, setBusyWorkflowId] = useState(null)
  const [suppliers, setSuppliers] = useState([])
  const [products, setProducts] = useState([])
  const [manualProducts, setManualProducts] = useState([])
  const [catalogSourceFilter, setCatalogSourceFilter] = useState('all')
  const [catalogSearch, setCatalogSearch] = useState('')
  const [showSupplierList, setShowSupplierList] = useState(false)
  const [showProductList, setShowProductList] = useState(false)
  const [workflowSearch, setWorkflowSearch] = useState('')
  const [posRecords, setPosRecords] = useState([])
  const [actionMessage, setActionMessage] = useState('')
  const [actionError, setActionError] = useState('')

  const refreshData = useCallback(async (filterValue = '') => {
    setActionError('')
    try {
      const [sum, wfs, sups, prods, manuals, pos] = await Promise.all([
        fetchDashboardSummary(),
        fetchWorkflows(filterValue),
        fetchSuppliers(),
        fetchSupplierProducts(),
        fetchManualProducts(),
        fetchPosRecords(),
      ])
      setSummary(sum)
      setWorkflows(wfs)
      setSuppliers(sups)
      setProducts(prods)
      setManualProducts(manuals)
      setPosRecords(pos)
    } catch (err) {
      setActionError(err.message || 'Failed to load data from backend.')
    }
  }, [])

  useEffect(() => {
    if (!session) return undefined
    let active = true
    checkBackendHealth()
      .then(async () => {
        if (!active) return
        setBackendStatus('Connected')
        await refreshData('')
      })
      .catch((err) => {
        if (!active) return
        setBackendStatus('Disconnected')
        setActionError(
          err?.message ||
            'Backend server is unreachable. Please verify FastAPI is running.'
        )
      })
      .finally(() => {
        if (active) setLoadingInitial(false)
      })

    return () => {
      active = false
    }
  }, [refreshData, session])

  function handleLogin(nextSession) {
    try {
      window.sessionStorage.setItem(
        SESSION_STORAGE_KEY,
        JSON.stringify(nextSession)
      )
    } catch {
      // Ignore storage restrictions
    }
    setActionError('')
    setActionMessage('')
    setBackendStatus('Checking...')
    setLoadingInitial(true)
    setActiveTab('overview')
    setSession(nextSession)
  }

  function handleSignOut() {
    try {
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY)
    } catch {
      // Ignore storage restrictions
    }
    setSession(null)
    setActiveTab('overview')
    setSelectedWorkflow(null)
    setActionError('')
    setActionMessage('')
  }

  async function handleFilterChange(nextStatus) {
    setStatusFilter(nextStatus)
    setActionError('')
    setLoadingWorkflows(true)
    try {
      const filtered = await fetchWorkflows(nextStatus)
      setWorkflows(filtered)
      if (
        selectedWorkflow &&
        nextStatus &&
        selectedWorkflow.status !== nextStatus
      ) {
        setSelectedWorkflow(null)
      }
    } catch (err) {
      setActionError(err.message)
    } finally {
      setLoadingWorkflows(false)
    }
  }

  async function handleInspectWorkflow(workflowId) {
    setActionError('')
    setLoadingDetails(true)
    try {
      const detail = await fetchWorkflowById(workflowId)
      setSelectedWorkflow(detail)
    } catch (err) {
      setActionError(err.message)
    } finally {
      setLoadingDetails(false)
    }
  }

  async function handleQuickDecision(id, decision) {
    setActionMessage('')
    setActionError('')
    setBusyWorkflowId(id)
    try {
      const updated = await submitManagerDecision(id, {
        decision,
        manager_notes: '',
      })
      setActionMessage(`Workflow #${id} updated: ${updated.status}`)
      if (selectedWorkflow?.id === id) {
        setSelectedWorkflow(updated)
      }
      await refreshData(statusFilter)
    } catch (err) {
      setActionError(err.message)
    } finally {
      setBusyWorkflowId(null)
    }
  }

  async function handleQuickPosSync(id) {
    setActionMessage('')
    setActionError('')
    setBusyWorkflowId(id)
    try {
      const res = await syncWorkflowToPos(id)
      setActionMessage(
        `Workflow #${id} synced to Mock POS (${res.pos_record.pos_reference_id})`
      )
      if (selectedWorkflow?.id === id) {
        setSelectedWorkflow(res.workflow)
      }
      await refreshData(statusFilter)
    } catch (err) {
      setActionError(err.message)
    } finally {
      setBusyWorkflowId(null)
    }
  }

  const normalizedSearch = workflowSearch.trim().toLowerCase()
  const visibleWorkflows = normalizedSearch
    ? workflows.filter((wf) => {
        const idText = String(wf.id || '')
        const idHash = `#${idText}`
        const barcode = String(wf.barcode || wf.product?.barcode || '').toLowerCase()
        const productName = String(wf.product?.product_name || '').toLowerCase()
        const brand = String(wf.product?.brand || '').toLowerCase()
        return (
          idText === normalizedSearch ||
          idHash.includes(normalizedSearch) ||
          idText.includes(normalizedSearch) ||
          barcode.includes(normalizedSearch) ||
          productName.includes(normalizedSearch) ||
          brand.includes(normalizedSearch)
        )
      })
    : workflows

  const supplierNameById = Object.fromEntries(
    suppliers.map((s) => [s.supplier_id, s.supplier_name])
  )
  const supplierProductByBarcode = new Map(
    products
      .filter((product) => String(product.barcode || '').trim())
      .map((product) => [String(product.barcode).trim(), product])
  )
  const approvedPriceByBarcode = new Map()
  for (const workflow of workflows) {
    const barcode = String(workflow.barcode || '').trim()
    const price = Number(workflow.final_selling_price)
    if (
      barcode &&
      ['APPROVED', 'MODIFIED_AND_APPROVED'].includes(workflow.status) &&
      Number.isFinite(price) &&
      price > 0 &&
      !approvedPriceByBarcode.has(barcode)
    ) {
      approvedPriceByBarcode.set(barcode, price)
    }
  }
  const combinedCatalog = [
    ...products.map((p) => ({
      ...p,
      catalogKey: `csv-${p.product_id}`,
      catalogSource: 'supplier_csv',
      sourceLabel: 'Supplier CSV',
      supplierLabel: supplierNameById[p.supplier_id] || p.supplier_id || '-',
    })),
    ...manualProducts.map((m) => {
      const csvMatch = supplierProductByBarcode.get(String(m.barcode || '').trim())
      return {
        ...m,
        selling_price:
          m.selling_price ??
          csvMatch?.selling_price ??
          approvedPriceByBarcode.get(String(m.barcode || '').trim()) ??
          null,
        catalogKey: `manual-${m.product_id}-${m.barcode}`,
        catalogSource: 'manual',
        sourceLabel: 'Manual Entry',
        supplierLabel: m.supplier_name || 'Manual / External Entry',
      }
    }),
  ]
  const pricedCatalog = combinedCatalog.filter((item) => Number(item.selling_price) > 0)
  const normalizedCatalogSearch = catalogSearch.trim().toLowerCase()
  const visibleCatalog = pricedCatalog.filter((item) => {
    const matchesSource =
      catalogSourceFilter === 'all' || item.catalogSource === catalogSourceFilter
    const searchable = [
      item.product_id,
      item.product_name,
      item.barcode,
      item.supplierLabel,
      item.category,
    ].join(' ').toLowerCase()
    return matchesSource && (!normalizedCatalogSearch || searchable.includes(normalizedCatalogSearch))
  })
  const visibleSuppliers = suppliers

  if (!session) {
    return <Login onLogin={handleLogin} />
  }

  return (
    <div
      className="app-layout"
      style={{ backgroundImage: `url(${clothesBg})`, height: '100vh', overflow: 'hidden' }}
    >
      <Sidebar activeTab={activeTab} onSelectTab={setActiveTab} onSignOut={handleSignOut} />

      <main className="main-content" style={{ overflowY: 'auto', height: '100vh', boxSizing: 'border-box' }}>
        {(actionError || actionMessage) && (
          <div className="global-alerts" role="status" aria-live="polite">
            {actionError && (
              <div className="alert error alert-row">
                <span>{actionError}</span>
                <button
                  type="button"
                  className="alert-dismiss"
                  aria-label="Dismiss error"
                  onClick={() => setActionError('')}
                >
                  ×
                </button>
              </div>
            )}
            {actionMessage && (
              <div className="alert success alert-row">
                <span>{actionMessage}</span>
                <button
                  type="button"
                  className="alert-dismiss"
                  aria-label="Dismiss notification"
                  onClick={() => setActionMessage('')}
                >
                  ×
                </button>
              </div>
            )}
          </div>
        )}

        {activeTab === 'overview' && (
          <Dashboard
            summary={summary}
            workflows={workflows}
            loading={loadingInitial}
            onStartWorkflow={() => setActiveTab('workflow')}
            onOpenApprovals={() => setActiveTab('approvals')}
            onSelectTab={setActiveTab}
          />
        )}

        {activeTab === 'workflow' && (
          <PricingWorkflow
            googleSearchConfigured={Boolean(summary?.google_search_configured)}
            catalogProducts={products}
            onWorkflowUpdated={() => refreshData(statusFilter)}
            onApprovalComplete={async () => {
              await refreshData('')
              setActionMessage('')
              setActiveTab('pos')
            }}
            onGlobalMessage={setActionMessage}
            onGlobalError={setActionError}
          />
        )}

        {activeTab === 'approvals' && (
          <div className="dashboard">
            <section className="panel">
              <div className="panel-header">
                <div>
                  <h3>
                    Manager Approval Queue &amp; Workflow History ({visibleWorkflows.length}
                    {normalizedSearch ? ` of ${workflows.length}` : ''})
                  </h3>
                  <p className="muted compact">
                    Filter by workflow status, search workflows, or select any
                    workflow to inspect full saved details.
                  </p>
                </div>

                <div className="filter-bar" role="group" aria-label="Workflow status filter">
                  {WORKFLOW_FILTERS.map((opt) => (
                    <button
                      key={opt.value || 'ALL'}
                      type="button"
                      className={`chip-btn ${statusFilter === opt.value ? 'active' : ''}`}
                      disabled={loadingInitial || loadingWorkflows}
                      onClick={() => handleFilterChange(opt.value)}
                    >
                      {opt.label}
                    </button>
                  ))}
                </div>
              </div>

              <div className="search-bar-row">
                <input
                  type="search"
                  aria-label="Search workflows"
                  placeholder="Search by Workflow ID (#16), barcode, product name, or brand..."
                  value={workflowSearch}
                  onChange={(e) => setWorkflowSearch(e.target.value)}
                />
                {workflowSearch && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setWorkflowSearch('')}
                  >
                    Clear Search
                  </button>
                )}
              </div>

              {loadingInitial || loadingWorkflows ? (
                <p className="muted">Loading workflows...</p>
              ) : visibleWorkflows.length === 0 ? (
                <div className="read-only-note">
                  {normalizedSearch
                    ? `No workflows match "${workflowSearch.trim()}"${statusFilter ? ` under status ${statusFilter}` : ''}. Try clearing the search or changing the status filter.`
                    : statusFilter
                      ? `No workflows found with status ${statusFilter}.`
                      : 'No pricing workflows yet. Use Barcode & Pricing to analyze a product.'}
                </div>
              ) : (
                <div className="table-responsive">
                  <table className="data-table">
                  <thead>
                    <tr>
                      <th>ID</th>
                      <th>Barcode</th>
                      <th>Product</th>
                      <th>Recommended</th>
                      <th>Final Price</th>
                      <th>Margin %</th>
                      <th>Status</th>
                      <th>POS Ref</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleWorkflows.map((wf) => {
                      const isSelected = selectedWorkflow?.id === wf.id
                      return (
                        <tr
                          key={wf.id}
                          className={isSelected ? 'selected-row' : ''}
                        >
                          <td>#{wf.id}</td>
                          <td>{wf.barcode}</td>
                          <td>{formatProductName(wf.product?.product_name)}</td>
                          <td>₹{Number(wf.recommended_price).toFixed(2)}</td>
                          <td>₹{Number(wf.final_selling_price).toFixed(2)}</td>
                          <td>{Number(wf.final_margin_pct).toFixed(2)}%</td>
                          <td>
                            <span className={`status-tag ${wf.status}`}>
                              {wf.status}
                            </span>
                          </td>
                          <td>
                            {wf.pos_synced ? (
                              <code>{formatPosReference(wf.pos_reference_id)}</code>
                            ) : (
                              <span className="muted compact">Not synced</span>
                            )}
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                  </table>
                </div>
              )}
            </section>

            {loadingDetails && (
              <section className="panel">
                <p className="muted compact">Loading workflow details...</p>
              </section>
            )}

            {!loadingDetails && selectedWorkflow && (
              <>
                <section className="panel detail-banner">
                  <div>
                    <h3>Inspecting Saved Workflow #{selectedWorkflow.id}</h3>
                    <p className="muted compact">
                      Barcode: {selectedWorkflow.barcode} · Status:{' '}
                      <strong>{selectedWorkflow.status}</strong>
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setSelectedWorkflow(null)}
                  >
                    Close Details
                  </button>
                </section>

                <WorkflowDetailSections
                  key={`${selectedWorkflow.id}-${selectedWorkflow.updated_at}`}
                  workflow={selectedWorkflow}
                  showProductSummary
                  onWorkflowChange={async (updated) => {
                    setSelectedWorkflow(updated)
                    setActionMessage('')
                    await refreshData(statusFilter)
                    if (['APPROVED', 'MODIFIED_AND_APPROVED'].includes(updated.status)) {
                      setActiveTab('pos')
                    }
                  }}
                  onError={setActionError}
                />
              </>
            )}
          </div>
        )}

        {activeTab === 'suppliers' && (
          <div
            className="dashboard directory-dashboard"
            style={{
              minHeight: 'calc(100vh - 80px)',
              alignContent: 'center',
              maxWidth: '860px',
              margin: '0 auto',
              gridTemplateColumns: (showSupplierList || showProductList) ? 'minmax(0, 1fr)' : undefined,
            }}
          >
            {!showProductList && (
            <section className={`panel directory-panel ${showSupplierList ? '' : 'directory-panel-collapsed'}`}>
              <div className="directory-header">
                <span className="directory-card-icon" aria-hidden="true">
                  <svg viewBox="0 0 48 48" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M7 20 11 9h26l4 11" />
                    <path d="M7 20h34v19H7z" />
                    <path d="M7 20a5 5 0 0 0 10 0 5 5 0 0 0 10 0 5 5 0 0 0 10 0 5 5 0 0 0 4 0" />
                    <path d="M14 39V28h10v11m6 0V28h6v11" />
                  </svg>
                </span>
                <div className="directory-title">
                  <h3>Suppliers</h3>
                  <p>{suppliers.length} active vendors</p>
                </div>
                <div className="directory-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setShowSupplierList((visible) => !visible)}
                  >
                    {showSupplierList ? 'Hide Suppliers' : 'View Suppliers'}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!suppliers.length}
                    onClick={() => downloadCsv(
                      'suppliers.csv',
                      ['Supplier ID', 'Supplier Name'],
                      suppliers.map((supplier) => [supplier.supplier_id, supplier.supplier_name])
                    )}
                  >Export CSV</button>
                </div>
              </div>
              {showSupplierList && (
                <>
                  {loadingInitial ? (
                    <p className="muted compact">Loading suppliers...</p>
                  ) : suppliers.length === 0 ? (
                    <p className="muted compact directory-empty">No suppliers loaded.</p>
                  ) : (
                    <div className="directory-list supplier-directory-list">
                      {visibleSuppliers.map((supplier) => (
                        <div className="directory-row supplier-directory-row" key={supplier.supplier_id}>
                          <span className={`supplier-logo ${supplier.supplier_id === 'SUP-002' ? 'supplier-logo-wordmark' : ''}`} aria-hidden="true">
                            {String(supplier.supplier_name || 'S').charAt(0).toUpperCase()}
                            {getSupplierLogoUrl(supplier.supplier_id) && (
                              <img
                                src={getSupplierLogoUrl(supplier.supplier_id)}
                                alt=""
                                loading="lazy"
                                onError={(event) => { event.currentTarget.remove() }}
                              />
                            )}
                          </span>
                          <strong>{supplier.supplier_name}</strong>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </section>
            )}

            {!showSupplierList && (
            <section className="panel directory-panel">
              <div className="directory-header product-directory-header">
                <span className="directory-card-icon" aria-hidden="true">
                  <svg viewBox="0 0 48 48" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                    <path d="M24 8a5 5 0 0 0-5 5c0 3 2 5 5 5" />
                    <path d="M24 18 8 29c-2 1-1 4 1 4h30c2 0 3-3 1-4L24 18Z" />
                  </svg>
                </span>
                <div className="directory-title">
                  <h3>Products</h3>
                  <p>{combinedCatalog.length.toLocaleString()} catalog items</p>
                </div>
                <div className="directory-actions">
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setShowProductList((visible) => !visible)}
                  >{showProductList ? 'Hide Products' : 'View Products'}</button>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!visibleCatalog.length}
                    onClick={() => downloadCsv(
                      'products.csv',
                      ['Product ID', 'Source', 'Supplier', 'Barcode', 'Product Name', 'Category', 'Gender', 'MRP', 'Selling Price', 'Cost'],
                      visibleCatalog.map((product) => [product.product_id, product.sourceLabel, product.supplierLabel, product.barcode, product.product_name, product.category, product.gender_segment, product.mrp, product.selling_price, product.purchase_cost])
                    )}
                  >Export CSV</button>
                </div>
              </div>
              {showProductList && (
                <>
              <div className="directory-product-toolbar">
                <div className="filter-bar" role="group" aria-label="Catalog source filter">
                  <button type="button" className={`chip-btn ${catalogSourceFilter === 'all' ? 'active' : ''}`} onClick={() => setCatalogSourceFilter('all')}>All ({pricedCatalog.length})</button>
                  <button type="button" className={`chip-btn ${catalogSourceFilter === 'manual' ? 'active' : ''}`} onClick={() => setCatalogSourceFilter('manual')}>Manual Entry ({pricedCatalog.filter((product) => product.catalogSource === 'manual').length})</button>
                </div>
                <input
                  className="directory-search"
                  type="search"
                  placeholder="Search products, barcode, or supplier..."
                  aria-label="Search products"
                  value={catalogSearch}
                  onChange={(event) => setCatalogSearch(event.target.value)}
                />
              </div>
              {loadingInitial ? (
                <p className="muted compact">Loading catalog products...</p>
              ) : visibleCatalog.length === 0 ? (
                <p className="muted compact directory-empty">No catalog products match this search.</p>
              ) : (
                <div className="directory-list product-directory-list">
                  {visibleCatalog.map((product) => (
                    <div className="directory-row product-directory-row" key={product.catalogKey}>
                      <div className="product-directory-main">
                        <div className="product-directory-name">
                          <strong>{formatProductName(product.product_name)}</strong>
                        </div>
                        <span className="product-directory-meta">
                          {product.supplierLabel} · {product.category}
                        </span>
                      </div>
                      <div className="product-directory-price">
                        <strong>{product.selling_price ? formatRupees(product.selling_price) : 'No selling price'}</strong>
                      </div>
                    </div>
                  ))}
                </div>
              )}
                </>
              )}
            </section>
            )}
          </div>
        )}

        {activeTab === 'pos' && (
          <div className="dashboard">
            <section className="panel atelier-panel overview-panel pos-records-panel">
              <div className="panel-header">
                <div>
                  <h3>POS Integration Records</h3>
                </div>
              </div>
              {loadingInitial ? (
                <p className="muted">Loading Mock POS records...</p>
              ) : posRecords.length === 0 ? (
                <p className="muted">No approved prices pushed to Mock POS yet.</p>
              ) : (
                <div className="table-responsive">
                  <table className="data-table">
                    <thead style={{ color: '#2c2520' }}>
                      <tr style={{ color: '#1f1916' }}>
                        <th style={{ color: '#1f1916' }}>POS Ref</th>
                        <th style={{ color: '#1f1916' }}>Barcode</th>
                        <th style={{ color: '#1f1916' }}>Product</th>
                        <th style={{ color: '#1f1916' }}>Approved Price</th>
                        <th style={{ color: '#1f1916' }}>MRP</th>
                        <th style={{ color: '#1f1916' }}>Discount %</th>
                        <th style={{ color: '#1f1916' }}>Synced At</th>
                      </tr>
                    </thead>
                    <tbody>
                      {posRecords.map((rec) => (
                        <tr key={rec.id}>
                          <td>
                            <code>{formatPosReference(rec.pos_reference_id)}</code>
                          </td>
                          <td>{String(rec.barcode || '').replace(/^[-\s]+/, '')}</td>
                          <td>{rec.product_name}</td>
                          <td>₹{Number(rec.approved_selling_price).toFixed(2)}</td>
                          <td>₹{Number(rec.mrp).toFixed(2)}</td>
                          <td>{Number(rec.discount_pct).toFixed(2)}%</td>
                          <td>
                            {rec.synced_at
                              ? formatSyncTime(rec.synced_at)
                              : '-'}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </section>
          </div>
        )}
      </main>
    </div>
  )
}

export default App
