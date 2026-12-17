import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { motion, AnimatePresence } from 'framer-motion'
import {
  Send, Paperclip, Loader2, FileText, X,
  Zap, ChevronRight, AlertCircle, CheckCircle2, PlusCircle
} from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import toast from 'react-hot-toast'
import { AxiosError } from 'axios'
import { queryApi, documentsApi } from '@/lib/api'
import { useQueryStore, useDashboardStore } from '@/store'
import ConfidenceBadge from '@/components/ConfidenceBadge'
import ConfidenceBreakdownPanel from '@/components/ConfidenceBreakdownPanel'
import SourceBadge from '@/components/SourceBadge'
import WebSearchOffer from '@/components/WebSearchOffer'
import type { Document } from '@/types'

export default function QueryPage() {
  const navigate = useNavigate()
  const {
    currentQuery, agenticResult, isLoading, error,
    setQuery, setAgenticResult, setLoading, setError, reset
  } = useQueryStore()
  const { documents, addDocument } = useDashboardStore()

  const [inputValue, setInputValue] = useState('')
  const [isDragging, setIsDragging] = useState(false)
  // Files picked/dropped but not sent yet: they wait in the typing area.
  const [pendingFiles, setPendingFiles] = useState<File[]>([])
  const [uploadingFile, setUploadingFile] = useState<string | null>(null)
  const [uploadedInChat, setUploadedInChat] = useState<Document[]>([])
  const [streamingAnswer, setStreamingAnswer] = useState('')
  const [streamStatus, setStreamStatus] = useState('')
  const fileInputRef = useRef<HTMLInputElement>(null)
  const textareaRef = useRef<HTMLTextAreaElement>(null)

  const isSending = isLoading || Boolean(uploadingFile)
  const canSend = !isSending && (inputValue.trim().length > 0 || pendingFiles.length > 0)

  const addPendingFiles = (files: FileList | File[]) => {
    const allowed = ['pdf', 'txt', 'docx', 'doc', 'md']
    const accepted: File[] = []
    for (const file of Array.from(files)) {
      const ext = file.name.split('.').pop()?.toLowerCase() || ''
      if (!allowed.includes(ext)) {
        toast.error(`"${file.name}" is not supported. Use PDF, TXT, DOCX, DOC or MD.`)
        continue
      }
      if (file.size > 50 * 1024 * 1024) {
        toast.error(`"${file.name}" is larger than 50 MB.`)
        continue
      }
      accepted.push(file)
    }
    if (accepted.length === 0) return
    setPendingFiles(prev => {
      const key = (f: File) => `${f.name}:${f.size}:${f.lastModified}`
      const existing = new Set(prev.map(key))
      return [...prev, ...accepted.filter(f => !existing.has(key(f)))]
    })
    textareaRef.current?.focus()
  }

  const removePendingFile = (index: number) => {
    setPendingFiles(prev => prev.filter((_, i) => i !== index))
  }

  /** Upload attached files one by one. Returns false if any upload failed. */
  const uploadPendingFiles = async (files: File[]): Promise<boolean> => {
    let allOk = true
    for (const file of files) {
      setUploadingFile(file.name)
      try {
        const { data } = await documentsApi.upload(file)
        addDocument(data)
        setUploadedInChat(prev => [...prev, data])
        setPendingFiles(prev => prev.filter(f => f !== file))
      } catch {
        allOk = false // error toast handled by interceptor; file stays attached
      }
    }
    setUploadingFile(null)
    return allOk
  }

  const runQuery = async (q: string, allowWebSearch = false) => {
    reset()
    setStreamingAnswer('')
    setStreamStatus('Preparing query...')
    setQuery(q)
    setLoading(true)
    setError(null)

    try {
      await queryApi.agenticStream(q, {
        onStatus: (message) => setStreamStatus(message),
        onAnswerDelta: (text) => setStreamingAnswer(prev => prev + text),
        onAnswerReplace: (text) => setStreamingAnswer(text),
        onComplete: (result) => {
          setAgenticResult(result)
          setStreamingAnswer('')
          setStreamStatus('')
        },
      }, allowWebSearch)
    } catch (e) {
      const detail = e instanceof AxiosError
        ? e.response?.data?.detail
        : e instanceof Error
          ? e.message
          : undefined
      setError(typeof detail === 'string' ? detail : 'Query failed')
      setStreamingAnswer('')
      setStreamStatus('')
    } finally {
      setLoading(false)
    }
  }

  const handleSend = async () => {
    if (!canSend) return
    const q = inputValue.trim()
    const files = [...pendingFiles]

    if (files.length === 0 && documents.length === 0) {
      toast.error('Please attach at least one document first')
      return
    }

    setInputValue('')
    if (textareaRef.current) {
      textareaRef.current.value = ''
    }

    if (files.length > 0) {
      if (!q) {
        // A fresh upload without a question starts a clean view.
        reset()
        setQuery('')
        setError(null)
      }
      const ok = await uploadPendingFiles(files)
      if (!ok) {
        // Keep the question so the user can retry after fixing the upload.
        if (q) setInputValue(q)
        return
      }
      if (files.length === 1) {
        toast.success(`"${files[0].name}" uploaded and indexed!`)
      } else {
        toast.success(`${files.length} documents uploaded and indexed!`)
      }
    }

    if (q) {
      await runQuery(q)
    }
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    setIsDragging(false)
    if (e.dataTransfer.files.length > 0) addPendingFiles(e.dataTransfer.files)
  }

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      handleSend()
    }
  }

  const handleNewChat = () => {
    reset()
    setQuery('')
    setInputValue('')
    setUploadedInChat([])
    setPendingFiles([])
    setStreamingAnswer('')
    setStreamStatus('')
    if (textareaRef.current) {
      textareaRef.current.value = ''
    }
  }

  return (
    <div className="flex h-screen overflow-hidden p-4 gap-4">
      {/* Main Query Area */}
      <div className="flex-1 flex flex-col overflow-hidden organic-panel">
        {/* Header */}
        <div className="p-6 border-b border-timber/60 flex items-center justify-between">
          <div>
            <h1 className="font-display text-2xl font-bold text-surface-950">Agentic Query</h1>
            <p className="text-xs text-surface-800">Auto-routing · CRAG · Hallucination detection · Confidence scoring</p>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={handleNewChat}
              disabled={isLoading}
              className="text-xs flex items-center gap-1.5 px-3 py-1.5 bg-sand/50 hover:bg-sand border border-timber/60 rounded-full text-surface-900 disabled:opacity-50 disabled:cursor-not-allowed transition-all"
            >
              <PlusCircle className="w-3 h-3" /> New chat
            </button>
            {agenticResult && (
              <>
              <button
                onClick={() => navigate(`/dashboard/query/${agenticResult.query_id}/trace`)}
                className="text-xs flex items-center gap-1.5 px-3 py-1.5 bg-brand-500/10 hover:bg-brand-500/15 border border-brand-500/20 rounded-full text-brand-700 transition-all"
              >
                <Zap className="w-3 h-3" /> Decision Trace
              </button>
              <button
                onClick={() => navigate(`/dashboard/query/${agenticResult.query_id}/claims`)}
                className="text-xs flex items-center gap-1.5 px-3 py-1.5 bg-clay-500/10 hover:bg-clay-500/15 border border-clay-500/20 rounded-full text-clay-600 transition-all"
              >
                <CheckCircle2 className="w-3 h-3" /> Claims
              </button>
              </>
            )}
          </div>
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {/* Empty state */}
          {!agenticResult && !isLoading && !error && uploadedInChat.length === 0 && (
            <div className="h-full flex items-center justify-center">
              <div className="text-center max-w-md">
                <div className="w-16 h-16 rounded-2xl bg-brand-500/10 border border-brand-500/20 flex items-center justify-center mx-auto mb-4">
                  <Zap className="w-8 h-8 text-brand-600" />
                </div>
                <h3 className="font-display text-2xl font-bold text-surface-950 mb-2">Ask anything</h3>
                <p className="text-surface-800 text-sm">
                  Attach documents with the paperclip (or drag them here), add a question if you like, and press send. The agent will classify your query,
                  route it optimally, verify the answer, and score its confidence.
                </p>
                <div className="mt-6 flex flex-wrap gap-2 justify-center">
                  {['Summarize the key findings', 'What are the revenue numbers?', 'Compare Q1 vs Q2 growth'].map(q => (
                    <button
                      key={q}
                      onClick={() => setInputValue(q)}
                      className="text-xs px-3 py-1.5 bg-sand/40 hover:bg-sand border border-timber/60 rounded-full text-surface-900 transition-all"
                    >
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            </div>
          )}

          {/* Uploaded documents in chat */}
          {(uploadingFile || uploadedInChat.length > 0) && (
            <div className="space-y-3">
              {uploadingFile && (
                <motion.div
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="flex justify-end"
                >
                  <div className="max-w-xl organic-card px-4 py-3 flex items-start gap-3">
                    <div className="w-9 h-9 rounded-2xl bg-brand-500/10 border border-brand-500/20 flex items-center justify-center flex-shrink-0">
                      <Loader2 className="w-4 h-4 text-brand-600 animate-spin" />
                    </div>
                    <div className="min-w-0">
                      <p className="text-xs text-surface-800 mb-0.5">Uploading document</p>
                      <p className="text-sm font-bold text-surface-950 truncate">{uploadingFile}</p>
                      <p className="text-xs text-surface-800">Indexing now… it will appear under Documents in the sidebar.</p>
                    </div>
                  </div>
                </motion.div>
              )}
              {uploadedInChat.map(doc => (
                <motion.div
                  key={doc.id}
                  initial={{ opacity: 0, y: 12 }}
                  animate={{ opacity: 1, y: 0 }}
                  className="flex justify-end"
                >
                  <div className="max-w-xl organic-card px-4 py-3 flex items-start gap-3">
                    <div className="w-9 h-9 rounded-2xl bg-brand-500/10 border border-brand-500/20 flex items-center justify-center flex-shrink-0">
                      <FileText className="w-4 h-4 text-brand-600" />
                    </div>
                    <div className="min-w-0">
                      <p className="text-xs text-surface-800 mb-0.5">Uploaded document</p>
                      <p className="text-sm font-bold text-surface-950 truncate">{doc.filename}</p>
                      <p className="text-xs text-surface-800">{doc.chunk_count} chunks indexed · saved under Documents</p>
                    </div>
                  </div>
                </motion.div>
              ))}
            </div>
          )}

          {/* The question that was asked stays above its answer */}
          {currentQuery && (isLoading || agenticResult || error) && (
            <motion.div
              initial={{ opacity: 0, y: 12 }}
              animate={{ opacity: 1, y: 0 }}
              className="flex justify-end"
            >
              <div className="max-w-xl organic-card px-4 py-3 bg-brand-500/10 border-brand-500/20">
                <p className="text-xs text-surface-800 mb-0.5">You asked</p>
                <p className="text-sm text-surface-950 whitespace-pre-wrap break-words">{currentQuery}</p>
              </div>
            </motion.div>
          )}

          {/* Loading state */}
          {isLoading && !streamingAnswer && (
            <motion.div
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              className="flex flex-col items-center justify-center py-16"
            >
              <div className="relative w-16 h-16 mb-4">
                <div className="absolute inset-0 rounded-full border-2 border-brand-500/20" />
                <div className="absolute inset-0 rounded-full border-t-2 border-brand-500 animate-spin" />
                <Zap className="absolute inset-0 m-auto w-6 h-6 text-brand-400" />
              </div>
              <p className="text-surface-900 text-sm font-bold">{streamStatus || 'Agent is reasoning...'}</p>
              <div className="mt-3 space-y-1.5">
                {['Classifying query…', 'Retrieving documents…', 'Evaluating quality…', 'Checking for hallucinations…'].map((msg, i) => (
                  <motion.p
                    key={msg}
                    initial={{ opacity: 0, x: -10 }}
                    animate={{ opacity: 1, x: 0 }}
                    transition={{ delay: i * 0.8 }}
                    className="text-xs text-surface-800 text-center"
                  >
                    {msg}
                  </motion.p>
                ))}
              </div>
            </motion.div>
          )}

          {/* Streaming result */}
          {isLoading && streamingAnswer && (
            <motion.div
              initial={{ opacity: 0, y: 16 }}
              animate={{ opacity: 1, y: 0 }}
              className="space-y-4"
            >
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-xs px-2.5 py-1 bg-brand-500/15 border border-brand-500/20 text-brand-700 rounded-full">
                  Streaming answer
                </span>
                <span className="text-xs text-surface-800">{streamStatus || 'Generating answer...'}</span>
              </div>

              <div className="organic-card overflow-hidden">
                <div className="flex items-center justify-between px-5 py-3 border-b border-timber/60">
                  <div className="flex items-center gap-2">
                    <Loader2 className="w-4 h-4 text-brand-500 animate-spin" />
                    <span className="text-xs font-semibold text-surface-900">Answer in progress</span>
                  </div>
                </div>

                <div className="p-5 prose prose-invert prose-sm max-w-none">
                  <ReactMarkdown>{streamingAnswer}</ReactMarkdown>
                </div>
              </div>
            </motion.div>
          )}

          {/* Error */}
          {error && (
            <div className="flex items-start gap-3 p-4 bg-red-500/10 border border-red-500/20 rounded-[1.5rem]">
              <AlertCircle className="w-4 h-4 text-red-700 flex-shrink-0 mt-0.5" />
              <div>
                <p className="text-sm font-bold text-red-800">Query failed</p>
                <p className="text-xs text-red-700/80 mt-0.5">{error}</p>
              </div>
            </div>
          )}

          {/* Result */}
          {agenticResult && !isLoading && (
            <AnimatePresence>
              <motion.div
                initial={{ opacity: 0, y: 16 }}
                animate={{ opacity: 1, y: 0 }}
                className="space-y-4"
              >
                {/* Query badge */}
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs px-2.5 py-1 bg-violet-500/15 border border-violet-500/20 text-violet-300 rounded-full">
                    {agenticResult.query_type}
                  </span>
                  <span className="text-xs px-2.5 py-1 bg-sand/60 border border-timber/60 text-surface-900 rounded-full">
                    {agenticResult.retrieval_strategy?.replace('_', ' ')}
                  </span>
                  {agenticResult.fallback_used && (
                    <span className="text-xs px-2.5 py-1 bg-amber-500/15 border border-amber-500/20 text-amber-300 rounded-full">
                      Fallback used
                    </span>
                  )}
                  <span className="text-xs text-surface-800 ml-auto">
                    {Math.round(agenticResult.total_duration_ms)}ms
                  </span>
                </div>

                {/* Answer card */}
                <div className="organic-card overflow-hidden">
                  <div className="flex items-center justify-between px-5 py-3 border-b border-timber/60">
                    <div className="flex items-center gap-3">
                      <ConfidenceBadge confidence={agenticResult.confidence} />
                      <SourceBadge source={agenticResult.answer_source} />
                    </div>
                    <span className="text-xs text-surface-800">
                      {agenticResult.claims.length} claims verified
                      {agenticResult.hallucination_score > 0 && (
                        <span className="text-amber-400 ml-2">
                          · {Math.round(agenticResult.hallucination_score * 100)}% hallucination
                        </span>
                      )}
                    </span>
                  </div>

                  <div className="p-5 prose prose-invert prose-sm max-w-none">
                    <ReactMarkdown>{agenticResult.answer}</ReactMarkdown>
                  </div>
                  {agenticResult.web_search_offered && (
                    <div className="px-5 pb-5">
                      <WebSearchOffer
                        disabled={isSending}
                        onSearch={() => runQuery(agenticResult.query, true)}
                      />
                    </div>
                  )}
                </div>

                {/* Confidence Breakdown */}
                <ConfidenceBreakdownPanel breakdown={agenticResult.confidence} />

                {/* Claims preview */}
                {agenticResult.claims.length > 0 && (
                  <div className="organic-panel p-4">
                    <div className="flex items-center justify-between mb-3">
                        <h3 className="text-xs font-semibold text-surface-900 uppercase tracking-wider">
                        Claim Verification ({agenticResult.claims.length})
                      </h3>
                      <button
                        onClick={() => navigate(`/dashboard/query/${agenticResult.query_id}/claims`)}
                        className="text-xs text-brand-700 hover:text-brand-900 flex items-center gap-1"
                      >
                        View all <ChevronRight className="w-3 h-3" />
                      </button>
                    </div>
                    <div className="space-y-2">
                      {agenticResult.claims.slice(0, 3).map((claim, i) => (
                        <div key={i} className="flex items-start gap-2">
                          <span className={`flex-shrink-0 w-4 h-4 rounded-full flex items-center justify-center mt-0.5 text-[10px] font-bold ${
                            claim.status === 'SUPPORTED' ? 'bg-emerald-500/20 text-emerald-400' :
                            claim.status === 'CONTRADICTED' ? 'bg-rose-500/20 text-rose-400' :
                            'bg-amber-500/20 text-amber-400'
                          }`}>
                            {claim.status === 'SUPPORTED' ? '✓' : claim.status === 'CONTRADICTED' ? '✗' : '?'}
                          </span>
                          <p className="text-xs text-surface-900 leading-relaxed">{claim.claim}</p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </motion.div>
            </AnimatePresence>
          )}
        </div>

        {/* Input */}
        <div className="p-4 border-t border-timber/60">
          <div
            onDragOver={e => { e.preventDefault(); setIsDragging(true) }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={handleDrop}
            className={`flex items-end gap-3 rounded-[1.75rem] transition-all ${
              isDragging ? 'bg-brand-500/10 ring-2 ring-brand-500/30' : ''
            }`}
          >
            <div className="flex-1 relative organic-input rounded-[1.5rem] px-3 py-2">
              {/* Attached files waiting to be sent */}
              {pendingFiles.length > 0 && (
                <div className="flex flex-wrap gap-2 px-1 pt-1 pb-2">
                  {pendingFiles.map((file, index) => {
                    const isUploading = uploadingFile === file.name
                    return (
                      <div
                        key={`${file.name}:${file.size}:${file.lastModified}`}
                        className="flex items-center gap-2 max-w-[16rem] pl-2.5 pr-1.5 py-1.5 rounded-2xl bg-sand/60 border border-timber/60"
                      >
                        {isUploading ? (
                          <Loader2 className="w-4 h-4 text-brand-600 animate-spin flex-shrink-0" />
                        ) : (
                          <FileText className="w-4 h-4 text-brand-600 flex-shrink-0" />
                        )}
                        <div className="min-w-0">
                          <p className="text-xs font-bold text-surface-950 truncate">{file.name}</p>
                          <p className="text-[10px] text-surface-800">
                            {isUploading ? 'Uploading…' : formatFileSize(file.size)}
                          </p>
                        </div>
                        <button
                          type="button"
                          onClick={() => removePendingFile(index)}
                          disabled={isSending}
                          title="Remove attachment"
                          aria-label={`Remove ${file.name}`}
                          className="flex-shrink-0 w-5 h-5 rounded-full hover:bg-sand flex items-center justify-center text-surface-800 hover:text-red-700 disabled:opacity-40 disabled:cursor-not-allowed transition-all"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>
                    )
                  })}
                </div>
              )}
              <div className="flex items-end gap-2">
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={isSending}
                  title="Attach documents"
                  className="mb-1 flex-shrink-0 w-9 h-9 rounded-full bg-sand/60 hover:bg-sand border border-timber/60 disabled:opacity-50 disabled:cursor-not-allowed flex items-center justify-center transition-all"
                >
                  <Paperclip className="w-4 h-4 text-brand-700" />
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  multiple
                  accept=".pdf,.txt,.docx,.doc,.md"
                  className="hidden"
                  onChange={e => {
                    if (e.target.files?.length) addPendingFiles(e.target.files)
                    e.target.value = ''
                  }}
                />
                <textarea
                  ref={textareaRef}
                  value={inputValue}
                  onChange={e => setInputValue(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder={
                    uploadingFile
                      ? `Indexing ${uploadingFile}...`
                      : pendingFiles.length > 0
                        ? 'Add a question (optional), or press Enter to upload…'
                        : 'Attach a document or ask a question… (Enter to send)'
                  }
                  rows={2}
                  className="w-full bg-transparent px-1 py-2 text-sm resize-none outline-none placeholder:text-surface-800"
                />
              </div>
            </div>
            <button
              onClick={handleSend}
              disabled={!canSend}
              title={pendingFiles.length > 0 && !inputValue.trim() ? 'Upload' : 'Send'}
              className="flex-shrink-0 w-12 h-12 rounded-full bg-brand-500 hover:bg-brand-600 disabled:opacity-40 disabled:cursor-not-allowed flex items-center justify-center transition-all hover:scale-105 active:scale-95 shadow-soft"
            >
              {isSending ? (
                <Loader2 className="w-4 h-4 text-white animate-spin" />
              ) : (
                <Send className="w-4 h-4 text-white" />
              )}
            </button>
          </div>
        </div>
      </div>
    </div>
  )
}

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(0)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}
