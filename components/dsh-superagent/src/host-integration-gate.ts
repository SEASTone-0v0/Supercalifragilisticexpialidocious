/** Deployment quarantine, NOT a Host authorization hook or an OS security boundary.
 * The research engine does not yet share the Host's authoritative Task/Run ledger,
 * effect fences or trusted budget/activation checks. No config/env/test-mode switch
 * can release these plugin entry points. A reviewed integration must replace this
 * unconditional rejection; a caller-supplied "approved" object is not authority.
 * Direct library imports (Runtime, Sessions, Commands, etc.) remain outside this guard.
 */
const STATUS = Object.freeze({
  schemaVersion: 1,
  release: 'NOT_APPROVED' as const,
  scope: 'plugin-activation-only' as const,
  hostIntegrated: false,
  osIsolated: false,
  p5Started: false,
  blockedReasons: Object.freeze([
    'Host-authoritative Task/Run and activation binding not verified',
    'Host-wide effect fencing, trusted budget and cancellation ACK not verified',
    'Independent worker identity, file and network isolation not verified',
  ]),
})

/** Read-only diagnostics; never a capability or permission to execute. */
export function hostIntegrationStatus(): typeof STATUS { return STATUS }

export type PluginEntry = 'main' | 'github' | 'feishu'
/** Stable rejection diagnostics for a quarantined plugin entry; not an authorization token. */
export class HostIntegrationNotApproved extends Error {
  readonly code = 'HOST_INTEGRATION_NOT_APPROVED'
  constructor(readonly entry: PluginEntry) {
    super(`HOST_INTEGRATION_NOT_APPROVED: ${entry} plugin activation is quarantined; Host integration and worker isolation are not approved.`)
    this.name = 'HostIntegrationNotApproved'
  }
}

/** Must be the FIRST statement of every server-side plugin apply, before reading its inputs. */
export function requireApprovedHostIntegration(entry: PluginEntry): never {
  throw new HostIntegrationNotApproved(entry)
}
