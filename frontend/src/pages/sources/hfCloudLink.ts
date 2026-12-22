import type { HFCloudLinkStatus } from '../../lib/api'

/**
 * What the Hugging Face source card shows about OllaBridge Cloud.
 *
 * The key saved here and the Cloud's Hugging Face connection are two
 * separate grants. The Cloud one is made by signing in to Hugging Face on the
 * Cloud's own page, so the only thing this card can do is open that page:
 * nothing is copied from this PC. These helpers are React-free so the rules
 * are covered by `npm run test:unit`.
 */

export const HF_SOURCE_NAME = 'huggingface'

export type HFCloudLinkAction = 'connect' | 'reconnect' | 'manage'

export type HFCloudLinkView =
  | { kind: 'hidden' }
  | {
      kind: 'shown'
      action: HFCloudLinkAction
      /** Text of the button. */
      label: string
      /** One line saying where things stand on the Cloud. */
      summary: string
      /** What the button does, and what it does not. */
      hint: string
      url: string
      host: string
    }

const HIDDEN: HFCloudLinkView = { kind: 'hidden' }

/** The card asks the Cloud only for a Hugging Face source that has a key. */
export function showsHFCloudLink(source: { name: string; key_configured: boolean }): boolean {
  return source.name === HF_SOURCE_NAME && source.key_configured === true
}

/**
 * A URL the browser may be sent to: http(s) only, no embedded credentials.
 * The gateway already checks the address it reports; this is the same rule
 * applied again where the link is rendered.
 */
export function openableUrl(value: unknown): { url: string; host: string } | null {
  if (typeof value !== 'string' || value.length === 0) return null
  let parsed: URL
  try {
    parsed = new URL(value)
  } catch {
    return null
  }
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null
  if (parsed.username || parsed.password || !parsed.hostname) return null
  return { url: parsed.toString(), host: parsed.host }
}

/**
 * Hidden unless there is something true and useful to offer: the gateway is
 * paired, the Cloud has the feature, and the account either may connect or is
 * already connected. Not paired, an older Cloud, or a Cloud that cannot be
 * reached all show nothing, because none of them is a problem with this
 * source.
 */
export function hfCloudLinkView(status: HFCloudLinkStatus | null | undefined): HFCloudLinkView {
  if (!status || status.paired !== true || status.offered !== true) return HIDDEN
  const target = openableUrl(status.manage_url)
  if (!target) return HIDDEN
  const { url, host } = target
  const keyStays = 'The key saved here stays on this PC.'

  if (status.connected === true) {
    if (status.state === 'active') {
      return {
        kind: 'shown',
        action: 'manage',
        label: 'Manage on Cloud',
        summary: 'Also connected on Cloud',
        hint: `Hugging Face is connected on ${host} with its own sign-in, separate from the key saved here.`,
        url,
        host,
      }
    }
    return {
      kind: 'shown',
      action: 'reconnect',
      label: 'Reconnect on Cloud',
      summary: 'Cloud connection needs a new sign-in',
      hint: `Opens ${host}, where you sign in to Hugging Face again. ${keyStays}`,
      url,
      host,
    }
  }

  if (status.can_link !== true) return HIDDEN
  return {
    kind: 'shown',
    action: 'connect',
    label: 'Also connect on Cloud',
    summary: 'Not connected on Cloud',
    hint: `Opens ${host}, where you sign in to Hugging Face for the Cloud. ${keyStays}`,
    url,
    host,
  }
}
