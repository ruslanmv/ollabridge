import { Cloud, ExternalLink } from 'lucide-react'
import { useHFCloudLink } from '../../lib/hooks'
import { hfCloudLinkView } from './hfCloudLink'

/**
 * "Also connect on Cloud" for the Hugging Face source card.
 *
 * A plain link to the Cloud's own page, opened in a new tab. The Cloud asks
 * the user to sign in to Hugging Face there; the key saved on this PC is not
 * sent anywhere. Renders nothing when there is nothing to offer (see
 * hfCloudLinkView).
 */
export function AlsoConnectOnCloud() {
  const { data } = useHFCloudLink()
  const view = hfCloudLinkView(data)
  if (view.kind === 'hidden') return null

  const done = view.action === 'manage'
  const warn = view.action === 'reconnect'
  const tone = done ? '#5eead4' : warn ? '#fcd34d' : '#22d3ee'

  return (
    <div
      className="px-2.5 py-2 mb-4 rounded-lg"
      style={{ background: 'rgba(255,255,255,0.03)', border: '1px solid rgba(255,255,255,0.08)' }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 text-[11px] min-w-0" style={{ color: tone }}>
          <Cloud size={12} className="shrink-0" />
          <span className="truncate">{view.summary}</span>
        </span>
        <a
          href={view.url}
          target="_blank"
          rel="noopener noreferrer"
          title={view.hint}
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] font-medium transition-colors shrink-0"
          style={{
            background: done ? 'rgba(255,255,255,0.04)' : 'rgba(34,211,238,0.12)',
            border: `1px solid ${done ? 'rgba(255,255,255,0.08)' : 'rgba(34,211,238,0.3)'}`,
            color: done ? 'rgba(255,255,255,0.7)' : '#22d3ee',
          }}
        >
          {view.label}
          <ExternalLink size={11} aria-hidden="true" />
          <span className="sr-only"> (opens {view.host} in a new tab)</span>
        </a>
      </div>
      <p className="mt-1.5 text-[10px] leading-relaxed text-white/40">{view.hint}</p>
    </div>
  )
}
