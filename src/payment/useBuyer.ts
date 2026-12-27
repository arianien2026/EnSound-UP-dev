import { useEffect, useState } from 'react'
import { BuyerClient } from './BuyerClient.js'
import { initialClaim, initialResume } from './bootstrap.js'
export function useBuyer(enabled = true) {
  const [client] = useState(() => {
    const production = import.meta.env.MODE === 'production-site'
    const configured = import.meta.env.VITE_ENSOUND_API_BASE_URL
    const expected = production ? 'https://ensound-up-payment-prod.onrender.com' : 'https://ensound-up-dev.onrender.com'
    const api = configured || expected
    try {
      const loopback = import.meta.env.DEV && !production && ['localhost', '127.0.0.1'].includes(new URL(api).hostname)
      if (new URL(api).origin !== expected && !loopback) return null
      return new BuyerClient(api, window.localStorage, undefined, undefined, undefined, production ? 'production' : 'stage', initialClaim ? null : initialResume)
    } catch {
      return null
    }
  })
  const [state, setState] = useState(() => client?.state)
  useEffect(() => {
    if (!enabled || !client) return
    const unsubscribe = client.subscribe(() => setState(client.state))
    void client.start(initialClaim, initialResume)
    const check = () => { if (document.visibilityState !== 'hidden') { void client.revalidate(); void client.refreshOrder() } }
    const visibility = () => { if (document.visibilityState === 'hidden') client.suspend(); else check() }
    const offline = () => client.suspend()
    window.addEventListener('offline', offline); window.addEventListener('online', check)
    window.addEventListener('focus', check); document.addEventListener('visibilitychange', visibility)
    const timer = window.setInterval(check, 60000)
    return () => { unsubscribe(); window.clearInterval(timer); window.removeEventListener('offline', offline); window.removeEventListener('online', check); window.removeEventListener('focus', check); document.removeEventListener('visibilitychange', visibility) }
  }, [client, enabled])
  return { client, full: state?.full ?? false, deviceLimit: state?.deviceLimit }
}
