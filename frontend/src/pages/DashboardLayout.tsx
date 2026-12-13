import { useEffect, useState } from 'react'
import { Outlet, NavLink, useNavigate } from 'react-router-dom'
import {
  Brain, MessageSquare, BarChart3,
  Settings, LogOut, Layers, FolderOpen, FileText, Trash2, ChevronDown
} from 'lucide-react'
import { useAuthStore, useDashboardStore } from '@/store'
import { documentsApi } from '@/lib/api'
import toast from 'react-hot-toast'

const mainNavItems = [
  { to: '/dashboard', label: 'Query', icon: MessageSquare, end: true },
  { to: '/dashboard/compare', label: 'Comparison', icon: Layers },
  { to: '/dashboard/evaluation', label: 'Evaluation', icon: BarChart3 },
]

const settingsNavItem = { to: '/dashboard/settings', label: 'Settings', icon: Settings, end: false }

const navLinkClass = ({ isActive }: { isActive: boolean }) =>
  `flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm transition-all ${
    isActive
      ? 'bg-brand-500/15 text-brand-700 font-bold shadow-soft'
      : 'text-surface-800 hover:text-surface-950 hover:bg-sand/40'
  }`

export default function DashboardLayout() {
  const { user, logout } = useAuthStore()
  const { documents, setDocuments, removeDocument } = useDashboardStore()
  const navigate = useNavigate()
  const [docsOpen, setDocsOpen] = useState(true)

  // Documents are shown in the sidebar on every dashboard page.
  useEffect(() => {
    documentsApi.list()
      .then(({ data }) => setDocuments(data.documents))
      .catch(() => { /* handled by interceptor */ })
  }, [setDocuments])

  const handleDeleteDoc = async (id: string, name: string) => {
    if (!window.confirm(`Delete "${name}"? It will no longer be used to answer questions.`)) return
    try {
      await documentsApi.delete(id)
      removeDocument(id)
      toast.success(`"${name}" deleted`)
    } catch {
      // handled by interceptor
    }
  }

  const handleLogout = () => {
    logout()
    toast.success('Signed out')
    navigate('/')
  }

  return (
    <div className="organic-page flex font-sans">
      <div className="pointer-events-none absolute -left-24 top-24 h-72 w-72 organic-blob bg-brand-500/10 blur-3xl" />
      <div className="pointer-events-none absolute bottom-10 right-10 h-80 w-80 organic-blob-alt bg-clay-500/10 blur-3xl" />
      {/* Sidebar */}
      <aside className="relative z-10 m-4 mr-0 w-64 flex-shrink-0 rounded-[2rem] border border-timber/60 bg-white/60 shadow-soft backdrop-blur-md flex flex-col h-[calc(100vh-2rem)] sticky top-4">
        {/* Logo */}
        <div className="p-5 border-b border-timber/60">
          <NavLink to="/" className="flex items-center gap-2">
            <div className="w-10 h-10 rounded-full bg-brand-500 flex items-center justify-center shadow-soft">
              <Brain className="w-5 h-5 text-brand-50" />
            </div>
            <span className="font-display font-bold text-xl text-surface-950">AgenticRAG</span>
          </NavLink>
        </div>

        {/* Nav */}
        <nav className="flex-1 min-h-0 p-3 flex flex-col gap-0.5">
          {mainNavItems.map(({ to, label, icon: Icon, end }) => (
            <NavLink key={to} to={to} end={end} className={navLinkClass}>
              <Icon className="w-4 h-4 flex-shrink-0" />
              {label}
            </NavLink>
          ))}

          {/* Documents (collapsible upload history) */}
          <button
            type="button"
            onClick={() => setDocsOpen(open => !open)}
            aria-expanded={docsOpen}
            className="flex items-center gap-3 px-3 py-2.5 rounded-xl text-sm text-surface-800 hover:text-surface-950 hover:bg-sand/40 transition-all w-full"
          >
            <FolderOpen className="w-4 h-4 flex-shrink-0" />
            <span className="flex-1 text-left">Documents</span>
            {documents.length > 0 && (
              <span className="text-[10px] font-bold px-1.5 py-0.5 rounded-full bg-brand-500/15 text-brand-700">
                {documents.length}
              </span>
            )}
            <ChevronDown className={`w-3.5 h-3.5 transition-transform ${docsOpen ? '' : '-rotate-90'}`} />
          </button>
          {docsOpen && (
            <div className="ml-4 pl-2 border-l border-timber/60 min-h-0 overflow-y-auto space-y-0.5 max-h-[40vh]">
              {documents.length === 0 ? (
                <p className="text-xs text-surface-800 px-2 py-2">No documents yet</p>
              ) : (
                documents.map(doc => (
                  <div
                    key={doc.id}
                    title={doc.filename}
                    className="group flex items-start gap-2 px-2 py-1.5 rounded-xl hover:bg-sand/40 transition-all"
                  >
                    <FileText className="w-3.5 h-3.5 text-brand-600 flex-shrink-0 mt-0.5" />
                    <div className="flex-1 min-w-0">
                      <p className="text-xs text-surface-950 truncate font-bold">{doc.filename}</p>
                      <p className="text-[11px] text-surface-800">{doc.chunk_count} chunks</p>
                    </div>
                    <button
                      type="button"
                      onClick={() => handleDeleteDoc(doc.id, doc.filename)}
                      title="Delete document"
                      aria-label={`Delete ${doc.filename}`}
                      className="opacity-0 group-hover:opacity-100 focus:opacity-100 text-surface-800 hover:text-red-700 transition-all flex-shrink-0 mt-0.5"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))
              )}
            </div>
          )}

          <NavLink to={settingsNavItem.to} end={settingsNavItem.end} className={navLinkClass}>
            <settingsNavItem.icon className="w-4 h-4 flex-shrink-0" />
            {settingsNavItem.label}
          </NavLink>
        </nav>

        {/* User */}
        <div className="p-3 border-t border-timber/60">
          <div className="flex items-center gap-3 px-3 py-2.5 mb-1">
            <div className="w-8 h-8 rounded-full bg-gradient-to-br from-clay-500 to-brand-500 flex items-center justify-center text-xs font-bold text-white shadow-soft">
              {user?.username?.[0]?.toUpperCase()}
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-sm text-surface-950 truncate font-bold">{user?.username}</p>
              <p className="text-xs text-surface-800 truncate">{user?.email}</p>
            </div>
          </div>
          <button
            onClick={handleLogout}
            className="flex items-center gap-3 px-3 py-2.5 rounded-full text-sm text-surface-800 hover:text-red-700 hover:bg-red-500/10 transition-all w-full"
          >
            <LogOut className="w-4 h-4" />
            Sign out
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <main className="relative z-10 flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  )
}
