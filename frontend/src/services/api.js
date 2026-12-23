const API_BASE_URL =
  import.meta.env?.VITE_API_BASE_URL || 'http://127.0.0.1:8002'

/**
 * Format FastAPI error payloads (string detail, 422 validation arrays, or fallback objects)
 * into a human-readable message without "[object Object]" coercion.
 */
export function formatApiErrorDetail(detail, fallback = 'Backend request failed') {
  if (typeof detail === 'string') {
    const trimmed = detail.trim()
    return trimmed || fallback
  }

  if (Array.isArray(detail)) {
    const messages = detail
      .map((item) => {
        if (typeof item === 'string') {
          return item.trim()
        }
        if (item && typeof item === 'object') {
          const msg = typeof item.msg === 'string' ? item.msg.trim() : ''
          const locParts = Array.isArray(item.loc)
            ? item.loc
                .filter((part) => part !== undefined && part !== null && part !== '')
                .map(String)
            : []
          const fieldParts =
            locParts.length > 1 && ['body', 'query', 'path'].includes(locParts[0])
              ? locParts.slice(1)
              : locParts.length === 1 && locParts[0] === 'body'
                ? []
                : locParts
          const locText = fieldParts.join('.')

          if (locText && msg) {
            return `${locText}: ${msg}`
          }
          if (msg) {
            return msg
          }
          if (locText) {
            return `Invalid ${locText}`
          }
          try {
            return JSON.stringify(item)
          } catch {
            return ''
          }
        }
        return ''
      })
      .filter(Boolean)

    return messages.length > 0 ? messages.join('; ') : fallback
  }

  if (detail && typeof detail === 'object') {
    if (typeof detail.msg === 'string' && detail.msg.trim()) {
      return detail.msg.trim()
    }
    if (typeof detail.message === 'string' && detail.message.trim()) {
      return detail.message.trim()
    }
    try {
      const serialized = JSON.stringify(detail)
      return serialized && serialized !== '{}' ? serialized : fallback
    } catch {
      return fallback
    }
  }

  return fallback
}

async function requestJson(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    headers: {
      'Content-Type': 'application/json',
      ...(options.headers || {}),
    },
    ...options,
  })

  const data = await response.json().catch(() => null)
  if (!response.ok) {
    const fallback = response.status
      ? `Backend request failed (HTTP ${response.status})`
      : 'Backend request failed'
    const rawDetail =
      data && typeof data === 'object'
        ? (data.detail ?? data.message ?? data.error)
        : undefined
    throw new Error(formatApiErrorDetail(rawDetail, fallback))
  }
  return data ?? {}
}

export async function checkBackendHealth() {
  return requestJson('/health')
}

export async function fetchDashboardSummary() {
  return requestJson('/pricing/dashboard-summary')
}

export async function fetchSuppliers() {
  return requestJson('/suppliers/')
}

export async function fetchSupplierProducts() {
  return requestJson('/suppliers/products')
}

export async function fetchManualProducts() {
  return requestJson('/pricing/manual-products')
}

export async function lookupBarcode(barcode) {
  return requestJson(`/pricing/lookup/${encodeURIComponent(barcode.trim())}`)
}

export async function saveManualProduct(payload) {
  return requestJson('/pricing/manual-product', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function runPricingAnalysis(payload) {
  return requestJson('/pricing/analyze', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function discoverProductPrices(payload) {
  return requestJson('/pricing/discover', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function fetchWorkflows(status = '') {
  const query = status ? `?status=${encodeURIComponent(status)}` : ''
  return requestJson(`/pricing/workflows${query}`)
}

export async function fetchWorkflowById(workflowId) {
  return requestJson(`/pricing/workflows/${workflowId}`)
}

export async function submitManagerDecision(workflowId, payload) {
  return requestJson(`/pricing/workflows/${workflowId}/decision`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

export async function syncWorkflowToPos(workflowId) {
  return requestJson(`/pricing/workflows/${workflowId}/pos-sync`, {
    method: 'POST',
  })
}

export async function fetchPosRecords() {
  return requestJson('/pricing/pos-records')
}

export async function updateProductSellingPrice(payload) {
  return requestJson('/pricing/products/selling-price', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}
