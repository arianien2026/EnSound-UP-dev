import { consumeClaim, consumeStageInvite } from './BuyerClient.js'
// Runs before React, telemetry effects, and any buyer request.
if (typeof window !== 'undefined' && import.meta.env.MODE !== 'production-site') {
  try { consumeStageInvite(window.location, window.history, window.sessionStorage) }
  catch { /* Storage unavailable: test invitation cannot be used. */ }
}
export const initialClaim = typeof window === 'undefined' ? null : consumeClaim(window.location, window.history)
