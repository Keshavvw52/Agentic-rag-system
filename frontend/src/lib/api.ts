import axios from 'axios'
import toast from 'react-hot-toast'
import type {
  ClaimResult,
  Document,
  QueryResponse,
  SimpleQueryResponse,
  Stats,
  TokenResponse,
  Trace,
  User,
} from '@/types'
import { useAuthStore } from '@/store'

interface LoginPayload {
  email: string
  password: string
}

interface SignupPayload extends LoginPayload {
  username: string
  full_name?: string
}

interface DocumentsResponse {
  documents: Document[]
}

interface ClaimsResponse {
  query_id: string
  claims: ClaimResult[]
}

interface EvaluationResult {
  query_id: string
  query: string
  confidence_score: number
  hallucination_score: number
  confidence_label: string
  fallback_used: boolean
  retries?: number
  created_at: string
}

interface EvaluationResultsResponse {
  results: EvaluationResult[]
  summary: Record<string, unknown>
}

interface RoutingConfig {
  factual_strategy: string
  analytical_strategy: string
  summarization_strategy: string
  conversational_strategy: string
  routing_confidence_min: number
}

interface ThresholdConfig {
  hallucination_threshold: number
  max_retries: number
  max_iterations: number
  enable_web_search: boolean
  enable_llm_knowledge: boolean
}

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api'

const api = axios.create({
  baseURL: API_BASE_URL,
})

const getToken = (): string | null => useAuthStore.getState().token

/** The user's IANA timezone, so the backend knows what "today" means for them. */
const getTimezone = (): string | undefined => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined
  } catch {
    return undefined
  }
}

/**
 * The JWT expires (24h by default) but the auth state is persisted in
 * localStorage, so a stale token would leave the user "logged in" with every
 * request failing. On a 401 from an authenticated request, clear the session
 * and send the user back to the login page.
 */
const handleSessionExpired = () => {
  if (!useAuthStore.getState().isAuthenticated) return
  useAuthStore.getState().logout()
  toast.error('Your session has expired. Please sign in again.', { id: 'session-expired' })
  if (!window.location.pathname.startsWith('/login')) {
    window.location.assign('/login')
  }
}

api.interceptors.request.use((config) => {
  const token = getToken()

  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }

  return config
})

api.interceptors.response.use(
  response => response,
  error => {
    const status = error.response?.status
    const url: string = error.config?.url || ''
    const isAuthRequest = url.includes('/auth/login') || url.includes('/auth/signup')

    if (status === 401 && !isAuthRequest) {
      handleSessionExpired()
      return Promise.reject(error)
    }

    const detail = error.response?.data?.detail
    let message = 'Request failed'
    if (typeof detail === 'string') {
      message = detail
    } else if (Array.isArray(detail) && detail[0]?.msg) {
      // FastAPI validation errors (422)
      message = detail.map((d: { msg: string }) => d.msg).join(', ')
    } else if (!error.response) {
      message = 'Cannot reach the server. Please check that the backend is running.'
    }
    toast.error(message)
    return Promise.reject(error)
  }
)

export const authApi = {
  signup: (payload: SignupPayload) => api.post<TokenResponse>('/auth/signup', payload),
  login: (payload: LoginPayload) => api.post<TokenResponse>('/auth/login', payload),
  me: () => api.get<User>('/auth/me'),
}

export const documentsApi = {
  list: () => api.get<DocumentsResponse>('/documents'),
  upload: (file: File) => {
    const formData = new FormData()
    formData.append('file', file)
    // Let the browser set the multipart Content-Type (including the boundary).
    return api.post<Document>('/documents/upload', formData)
  },
  delete: (id: string) => api.delete<{ message: string }>(`/documents/${id}`),
}

export const queryApi = {
  agentic: (query: string, allowWebSearch = false) =>
    api.post<QueryResponse>('/query', { query, timezone: getTimezone(), allow_web_search: allowWebSearch }),
  agenticStream: async (
    query: string,
    handlers: {
      onStatus?: (message: string) => void
      onAnswerDelta?: (text: string) => void
      onAnswerReplace?: (text: string) => void
      onComplete: (result: QueryResponse) => void
    },
    allowWebSearch = false,
  ) => {
    const token = getToken()

    const response = await fetch(`${API_BASE_URL}/query/stream`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ query, timezone: getTimezone(), allow_web_search: allowWebSearch }),
    })

    if (response.status === 401) {
      handleSessionExpired()
      throw new Error('Session expired')
    }

    if (!response.ok) {
      let detail = 'Query failed'
      try {
        const payload = await response.json()
        if (typeof payload?.detail === 'string') detail = payload.detail
      } catch {
        // ignore invalid JSON errors
      }
      toast.error(detail)
      throw new Error(detail)
    }

    if (!response.body) {
      throw new Error('Streaming is not available in this browser')
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done })

      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        const trimmed = line.trim()
        if (!trimmed) continue

        const payload = JSON.parse(trimmed) as {
          event: 'status' | 'answer_delta' | 'answer_replace' | 'complete' | 'error'
          data: unknown
        }

        if (payload.event === 'status') {
          handlers.onStatus?.((payload.data as { message?: string }).message || '')
        } else if (payload.event === 'answer_delta') {
          handlers.onAnswerDelta?.((payload.data as { text?: string }).text || '')
        } else if (payload.event === 'answer_replace') {
          handlers.onAnswerReplace?.((payload.data as { text?: string }).text || '')
        } else if (payload.event === 'complete') {
          handlers.onComplete(payload.data as QueryResponse)
        } else if (payload.event === 'error') {
          const detail = (payload.data as { detail?: string }).detail || 'Query failed'
          toast.error(detail)
          throw new Error(detail)
        }
      }

      if (done) break
    }
  },
  simple: (query: string) => api.post<SimpleQueryResponse>('/query/simple', { query, timezone: getTimezone() }),
  trace: (queryId: string) => api.get<Trace>(`/query/${queryId}/trace`),
  claims: (queryId: string) => api.get<ClaimsResponse>(`/query/${queryId}/claims`),
}

export const evaluationApi = {
  results: () => api.get<EvaluationResultsResponse>('/evaluate/results'),
}

export const statsApi = {
  get: () => api.get<Stats>('/stats'),
}

export const configApi = {
  getRouting: () => api.get<Partial<RoutingConfig>>('/config/routing'),
  updateRouting: (payload: RoutingConfig) => api.put('/config/routing', payload),
  updateThresholds: (payload: ThresholdConfig) => api.put('/config/thresholds', payload),
}

export default api
