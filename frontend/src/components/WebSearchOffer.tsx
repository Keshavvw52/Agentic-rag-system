import { Globe } from 'lucide-react'

interface Props {
  onSearch: () => void
  disabled?: boolean
}

/** Shown when the documents had no answer: the web is only searched if the user asks. */
export default function WebSearchOffer({ onSearch, disabled }: Props) {
  return (
    <div className="flex items-center gap-3 flex-wrap">
      <button
        onClick={onSearch}
        disabled={disabled}
        className="text-xs flex items-center gap-1.5 px-3 py-1.5 bg-clay-500/10 hover:bg-clay-500/15 border border-clay-500/20 rounded-full text-clay-600 disabled:opacity-50 disabled:cursor-not-allowed transition-all"
      >
        <Globe className="w-3 h-3" /> Yes, search the web
      </button>
      <span className="text-xs text-surface-800">
        The answer will be labelled as coming from the web, not from your documents.
      </span>
    </div>
  )
}
