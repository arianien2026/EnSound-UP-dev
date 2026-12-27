import { consumeClaim, consumeStageInvite, consumeResumeOrder } from './BuyerClient.js'
// Runs before React, telemetry effects, and any buyer request.
if (typeof window !== 'undefined' && import.meta.env.MODE !== 'production-site') {
  try { consumeStageInvite(window.location, window.history, window.sessionStorage,
    window.location.origin === 'https://arianien2026.github.io' && window.location.pathname === '/EnSound-UP-dev/' ? window.localStorage : undefined) }
  catch { /* Storage unavailable: test invitation cannot be used. */ }
}
export const initialResume = typeof window === 'undefined' ? null : consumeResumeOrder(window.location, window.history)
export const initialClaim = typeof window === 'undefined' ? null : consumeClaim(window.location, window.history)
