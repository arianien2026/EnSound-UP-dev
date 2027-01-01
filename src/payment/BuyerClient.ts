export const PRODUCT = 'ensound_up_web_full_access'
export const STAGE = 'https://payment-stage.ecpay.com.tw/Cashier/AioCheckOut/V5'
export const PRODUCTION = 'https://payment.ecpay.com.tw/Cashier/AioCheckOut/V5'
export type PriceQuote = { amount: 88 | 99 | 199; currency: "TWD"; first10_remaining: number | null; ends_at: string | null }
export type PaymentMode = 'stage' | 'production'
export const DEVICE_KEY = 'ensound-dev-device-v1'
const ORDER_KEY = 'ensound-dev-pending-order-v1'
const DEVICE_LIMIT_KEY = 'ensound-device-limit-v1'
const DEVICE_ID_KEY = 'ensound-dev-device-id-v1'
const RENEWAL_WINDOW_MS = 7 * 24 * 60 * 60 * 1000
const tokenPattern = /^[A-Za-z0-9_-]{43}$/
const uuidPattern = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i
export type StorageLike = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
export type DeviceType = 'windows' | 'mac' | 'linux' | 'android' | 'android_tablet' | 'iphone' | 'ipad' | 'unknown'
export type BrowserName = 'chrome' | 'edge' | 'safari' | 'firefox' | 'opera' | 'samsung' | 'unknown'
type DeviceDetection = {device_type: DeviceType; browser_name: BrowserName}
export type DeviceSummary = {browser_code: string; current: boolean; registered_at: string; device_type: DeviceType | null; browser_name: BrowserName | null; nickname: string | null}
const deviceTypes = ['windows','mac','linux','android','android_tablet','iphone','ipad','unknown']
const browserNames = ['chrome','edge','safari','firefox','opera','samsung','unknown']
export function detectDevice(nav: Pick<Navigator,'userAgent'|'platform'|'maxTouchPoints'> | undefined = globalThis.navigator): DeviceDetection {
  const ua = nav?.userAgent || '', platform = nav?.platform || ''
  const device_type: DeviceType = /iPad/i.test(ua) || (/Mac/i.test(platform || ua) && (nav?.maxTouchPoints || 0) > 1) ? 'ipad'
    : /iPhone|iPod/i.test(ua) ? 'iphone' : /Android/i.test(ua) ? (/Mobile/i.test(ua) ? 'android' : 'android_tablet')
    : /Windows/i.test(ua) ? 'windows' : /Macintosh|Mac OS X/i.test(ua) ? 'mac' : /Linux|CrOS/i.test(ua) ? 'linux' : 'unknown'
  const browser_name: BrowserName = /Edg(?:e|A|iOS)?\//i.test(ua) ? 'edge' : /OPR\/|OPiOS\//i.test(ua) ? 'opera'
    : /SamsungBrowser\//i.test(ua) ? 'samsung' : /Firefox\/|FxiOS\//i.test(ua) ? 'firefox'
    : /Chrome\/|CriOS\//i.test(ua) ? 'chrome' : /Safari\//i.test(ua) && /Version\//i.test(ua) ? 'safari' : 'unknown'
  return {device_type, browser_name}
}
function readDeviceSummaries(value: unknown, occupied: number, code: string): DeviceSummary[] | undefined {
  if (!Array.isArray(value) || value.length !== occupied || value.length > 3) return undefined
  if (!value.every(d => d && typeof d === 'object' && /^[a-f0-9]{8}$/i.test(d.browser_code)
      && typeof d.current === 'boolean' && typeof d.registered_at === 'string' && Number.isFinite(Date.parse(d.registered_at))
      && (d.device_type === null || deviceTypes.includes(d.device_type))
      && (d.browser_name === null || browserNames.includes(d.browser_name))
      && (d.nickname === null || (typeof d.nickname === 'string' && d.nickname.length <= 80)))) return undefined
  if (value.filter(d=>d.current).length !== 1 || value.find(d=>d.current)?.browser_code !== code) return undefined
  return value
}
type DeviceManagement = {
  occupied: number; limit: number; remaining: number; browser_code: string;
  release_available: boolean; release_available_at: string | null;
  devices?: DeviceSummary[];
}
function readDeviceManagement(value: unknown): DeviceManagement | null {
  if (!value || typeof value !== 'object') return null
  const data = value as DeviceManagement
  const validCount = (count: number) => Number.isSafeInteger(count) && count >= 0
  if (!validCount(data.occupied) || !validCount(data.limit) || data.limit === 0 ||
      !validCount(data.remaining) || typeof data.browser_code !== 'string' ||
      !/^[a-f0-9]{8}$/i.test(data.browser_code) || typeof data.release_available !== 'boolean' ||
      (data.release_available ? data.release_available_at !== null :
        typeof data.release_available_at !== 'string' || !Number.isFinite(Date.parse(data.release_available_at)))) return null
  return {...data, devices: readDeviceSummaries(data.devices, data.occupied, data.browser_code)}
}
type DeviceCapacity = { occupied: number; limit: number; entitlement_active: true }
export type DeviceLimitNotice = { capacity: DeviceCapacity | null }
function readCapacity(value: unknown): DeviceCapacity | null {
  if (!value || typeof value !== 'object') return null
  const {occupied, limit, entitlement_active} = value as DeviceCapacity
  if (!Number.isSafeInteger(occupied) || !Number.isSafeInteger(limit) ||
      limit <= 0 || occupied < limit || entitlement_active !== true) return null
  return {occupied, limit, entitlement_active}
}
type StageWindow = 'not_applicable' | 'checking' | 'ready' | 'unscoped' | 'denied' | 'unavailable'
type OrderCheck = 'idle' | 'checking' | 'ready' | 'denied' | 'unavailable'
export type BuyerState = { stageWindow: StageWindow; orderCheck: OrderCheck; full: boolean; deviceLimit: DeviceLimitNotice | null; deviceManagement: DeviceManagement | null; busy: boolean; message: string; orderId: string | null;
  orderStatus: string; emailVerified: boolean; checkoutIssued: boolean | null; amount: number | null }
type Device = { deviceId: string; credential: string; expiresAt: string }
export class BuyerError extends Error { constructor(public status: number, public capacity: DeviceCapacity | null = null) { super('Buyer request unavailable') } }
export function consumeClaim(location: Pick<Location, 'hash' | 'pathname' | 'search'>,
  history: Pick<History, 'replaceState'>): string | null {
  const params = new URLSearchParams(location.hash.slice(1))
  const value = params.get('access_claim')
  if (value !== null) history.replaceState(null, '', location.pathname + location.search)
  return value === null ? null : tokenPattern.test(value) ? value : 'invalid'
}
export function consumeResumeOrder(location: Pick<Location, 'hash' | 'pathname' | 'search'>,
    history: Pick<History, 'replaceState'>): string | null {
  const params = new URLSearchParams(location.hash.slice(1))
  const value = params.get('resume_order')
  if (value === null) return null
  params.delete('resume_order')
  const hash = params.toString()
  history.replaceState(null, '', location.pathname + location.search + (hash ? '#' + hash : ''))
  return uuidPattern.test(value) ? value : null
}
const STAGE_INVITE_KEY = 'ensound-stage-buyer-invite-v1'
// Development-only cross-tab handoff, never a buyer or device credential.
// The server still checks the exact invitation and its own expiry.
const STAGE_HANDOFF_KEY = 'ensound-dev-stage-handoff-v1'
const STAGE_HANDOFF_MS = 60 * 60 * 1000
function readStageHandoff(store: StorageLike | undefined, now: number): string {
  try {
    const raw = store?.getItem(STAGE_HANDOFF_KEY)
    if (!raw) return ''
    const d = JSON.parse(raw)
    if (/^[a-f0-9]{64}$/.test(d.invite) && Number.isFinite(d.expiresAt) &&
        d.expiresAt > now && d.expiresAt <= now + STAGE_HANDOFF_MS) return d.invite
    store?.removeItem(STAGE_HANDOFF_KEY)
  } catch { /* Storage or record unavailable. */ }
  return ''
}
export function consumeStageInvite(location: Pick<Location, 'hash' | 'pathname' | 'search'>,
    history: Pick<History, 'replaceState'>, store: StorageLike, handoff?: StorageLike, now = Date.now()): void {
  const params = new URLSearchParams(location.hash.slice(1))
  const invite = params.get('stage_test')
  if (invite === null) return
  params.delete('stage_test')
  const hash = params.toString()
  history.replaceState(null, '', location.pathname + location.search + (hash ? '#' + hash : ''))
  try {
    store.removeItem(STAGE_INVITE_KEY)
    if (/^[a-f0-9]{64}$/.test(invite)) store.setItem(STAGE_INVITE_KEY, invite)
  } catch { /* Do not enable requests without storage. */ }
  try {
    handoff?.removeItem(STAGE_HANDOFF_KEY)
    if (/^[a-f0-9]{64}$/.test(invite)) handoff?.setItem(STAGE_HANDOFF_KEY, JSON.stringify({invite, expiresAt: now + STAGE_HANDOFF_MS}))
  } catch { /* Same-tab invitation still works without shared storage. */ }
}
export class BuyerClient {
  private listeners = new Set<() => void>()
  private revision = 0
  private booted = false
  private stageInvite = ""
  private hostedStage = false
  private language = "zh-Hant"
  private orderRefresh = 0
  private quotePending: Promise<PriceQuote | null> | null = null
  private resumeOrder: string | null = null
  setLanguage(isZh: boolean) { this.language = isZh ? "zh-Hant" : "en" }
  private expiryTimer: ReturnType<typeof setTimeout> | undefined
  state: BuyerState = { stageWindow: 'not_applicable', orderCheck: 'idle', full: false, deviceLimit: null, deviceManagement: null, busy: false, message: 'free', orderId: null,
    orderStatus: '', emailVerified: false, checkoutIssued: null, amount: null }
  constructor(private base: string, private store: StorageLike,
    private fetcher: typeof fetch = fetch, private now = () => Date.now(),
    private newId = () => crypto.randomUUID(), readonly paymentMode: PaymentMode = 'stage', initialResume: string | null = null) {
    const u = new URL(base)
    const development = u.origin === 'https://ensound-up-dev.onrender.com' ||
      (u.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(u.hostname))
    const production = u.protocol === 'https:' && u.hostname.includes('.') &&
      !u.port && u.hostname !== 'ensound-up-dev.onrender.com'
    if (!(paymentMode === 'stage' ? development : paymentMode === 'production' && production) ||
        u.pathname !== '/' || u.search || u.hash || u.username || u.password) throw new Error('Invalid payment API')
    this.base = u.origin
    this.hostedStage = paymentMode === 'stage' && u.origin === 'https://ensound-up-dev.onrender.com'
    if (this.hostedStage) this.state.stageWindow = 'checking'
    if (paymentMode === 'stage' && typeof window !== 'undefined') {
      try {
        const savedInvite = (this.hostedStage ? readStageHandoff(window.localStorage, this.now()) : '') || window.sessionStorage.getItem(STAGE_INVITE_KEY) || ''
        if (/^[a-f0-9]{64}$/.test(savedInvite)) this.stageInvite = savedInvite
      } catch { /* No invitation, no direct test access. */ }
    }
    try {
      const saved = JSON.parse(this.read(DEVICE_LIMIT_KEY) || 'null')
      if (saved?.rejected === true) this.state.deviceLimit = {capacity: readCapacity(saved.capacity)}
    } catch { /* Ignore invalid local notice. */ }
    const orderId = this.read(ORDER_KEY)
    if (!this.hostedStage && orderId && uuidPattern.test(orderId)) this.state.orderId = orderId
    if (initialResume && uuidPattern.test(initialResume) && !this.hostedStage) {
      this.state.orderId = initialResume
      this.state.orderCheck = 'checking'
    }
  }
  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn) } }
  private update(values: Partial<BuyerState>) { this.state = { ...this.state, ...values }; this.listeners.forEach(fn => fn()) }
  private storageKey(key: string) { return this.paymentMode === 'stage' ? key : 'production:' + key }
  private async purchaseKey(email: string): Promise<string> {
    const split = email.lastIndexOf('@')
    const normalized = email.slice(0, split + 1) + email.slice(split + 1).toLowerCase()
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(normalized))
    const key = 'ensound-purchase-v1:' + this.base + ':' + Array.from(
      new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0'),
    ).join('')
    const reuseOrCreate = () => {
      const value = this.read(key)
      const now = this.now()
      if (value) {
        const saved = JSON.parse(value)
        if (uuidPattern.test(saved.id) && Number.isFinite(saved.until) && saved.until > now) return saved.id as string
      }
      const id = crypto.randomUUID()
      this.write(key, JSON.stringify({id, until: now + 2 * 60 * 60 * 1000}))
      return id
    }
    if (globalThis.navigator?.locks) return navigator.locks.request(this.storageKey(key), reuseOrCreate)
    // A browser without shared locking cannot guarantee safe tab-to-tab retries.
    if (typeof window !== 'undefined') throw new Error('Shared purchase storage unavailable')
    return reuseOrCreate() // Isolated runtimes run their clients on one event loop.
  }
  private read(key: string) { try { return this.store.getItem(this.storageKey(key)) } catch { return null } }
  private write(key: string, value: string) { this.store.setItem(this.storageKey(key), value) }
  private remove(key: string) { try { this.store.removeItem(this.storageKey(key)) } catch { /* remain FREE */ } }
  // A local, conservative reminder; the server's shared rate limit remains authoritative.
  private async claimReminderKey(email: string): Promise<string | null> {
    const trimmed = email.trim()
    const split = trimmed.lastIndexOf('@')
    if (split < 1 || !globalThis.crypto?.subtle) return null
    try {
      const normalized = trimmed.slice(0, split + 1) + trimmed.slice(split + 1).toLowerCase()
      const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(normalized))
      return 'ensound-claim-reminder-v1:' + this.base + ':' + Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('')
    } catch { return null }
  }
  async claimRetryUntil(email: string): Promise<number> {
    const key = await this.claimReminderKey(email)
    if (!key) return 0
    const until = Number(this.read(key))
    return Number.isFinite(until) && until > this.now() && until <= this.now() + 600000 ? until : 0
  }
  private async rememberClaimRequest(email: string) {
    const key = await this.claimReminderKey(email)
    if (key) { try { this.write(key, String(this.now() + 600000)) } catch { /* reminder only */ } }
  }
  get canStartFreshStageTest(): boolean {
    return this.hostedStage && !!this.stageInvite && this.state.stageWindow === 'ready' &&
      !this.state.orderId && !this.state.busy && (this.state.full || !!this.state.deviceLimit)
  }
  async startFreshStageTest(): Promise<boolean> {
    if (!this.canStartFreshStageTest) return false
    this.update({busy:true})
    try {
      // Recheck the invitation and empty authoritative scope immediately before clearing local keys.
      if (!await this.checkStageWindow() || this.state.stageWindow !== 'ready' || this.state.orderId) return false
      this.deny('free')
      const localKeys = [DEVICE_KEY, DEVICE_ID_KEY, DEVICE_LIMIT_KEY, ORDER_KEY]
      for (const key of localKeys) this.store.removeItem(this.storageKey(key))
      if (localKeys.some(key => this.store.getItem(this.storageKey(key)) !== null)) return false
      this.update({full:false, deviceManagement:null, deviceLimit:null, message:'free',
        orderId:null, orderCheck:'idle', orderStatus:'', emailVerified:false, checkoutIssued:null, amount:null})
      return true
    } catch { return false }
    finally { this.update({busy:false}) }
  }
  dismissDeviceLimit() {
    this.remove(DEVICE_LIMIT_KEY)
    this.update({deviceLimit: null})
  }
  private async request(path: string, body?: unknown, headers?: Record<string, string>, timeoutMs = 10000) {
    // Native browser fetch must receive Window, not the BuyerClient instance.
    const response = await this.fetcher.call(globalThis, this.base + path, { method: body === undefined ? 'GET' : 'POST',
      cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer',
      headers: { 'Accept-Language': this.language, ...(this.stageInvite && ['/stage-test/status', '/orders', '/access/email-links', '/access/device-release/email-links'].includes(path) ?
        { Authorization: 'Bearer ' + this.stageInvite } : {}),
        ...(body === undefined ? {} : { 'Content-Type': 'application/json' }), ...headers },
      ...(body === undefined ? {} : { body: JSON.stringify(body) }), signal: AbortSignal.timeout(timeoutMs) })
    if (!response.ok) {
      let capacity = null
      if (path === '/access/devices' && response.status === 409) {
        const data = await response.json().catch(() => null)
        if (data?.code === 'device_limit') capacity = readCapacity(data.capacity)
      }
      throw new BuyerError(response.status, capacity)
    }
    return response.json()
  }
  private device(saved = this.read(DEVICE_KEY)): Device | null {
    try {
      const d = JSON.parse(saved || 'null')
      return d && uuidPattern.test(d.deviceId) && tokenPattern.test(d.credential) &&
        Number.isFinite(Date.parse(d.expiresAt)) ? d : null
    } catch { return null }
  }
  private deny(message: string) {
    ++this.revision
    clearTimeout(this.expiryTimer)
    this.update({ full: false, deviceManagement: null, message })
  }
  // A scoped order is recovered from the authoritative scope, never from another test's local order pointer.
  async checkStageWindow(): Promise<boolean> {
    if (!this.hostedStage) return true
    this.update({stageWindow:'checking'})
    try {
      const data = await this.request('/stage-test/status')
      if (data.status !== 'ready' && data.status !== 'unscoped') throw new Error('Invalid test status')
      if (data.status === 'ready' && !(data.order_id === null || typeof data.order_id === 'string' && uuidPattern.test(data.order_id))) throw new Error('Invalid test order')
      const localOrder = this.read(ORDER_KEY)
      if (data.status === 'ready' && this.resumeOrder && data.order_id !== this.resumeOrder) {
        ++this.orderRefresh
        this.update({stageWindow:'denied',orderId:null,orderStatus:'',emailVerified:false,checkoutIssued:null,amount:null,orderCheck:'denied'})
        return false
      }
      const orderId = data.status === 'ready' ? data.order_id : this.resumeOrder || (localOrder && uuidPattern.test(localOrder) ? localOrder : null)
      if (orderId !== this.state.orderId) {
        ++this.orderRefresh
        this.update({orderId, orderStatus:'', emailVerified:false, checkoutIssued:null, amount:null, orderCheck:orderId?'checking':'idle'})
      }
      this.update({stageWindow:data.status})
      return true
    } catch (error) {
      this.update({stageWindow: error instanceof BuyerError && [401,403].includes(error.status) ? 'denied' : 'unavailable'})
      return false
    }
  }
  async start(claim: string | null = null, resume: string | null = null) {
    if (this.booted) return
    this.booted = true
    this.resumeOrder = !claim && resume && uuidPattern.test(resume) ? resume : null
    if (this.resumeOrder && !this.hostedStage) {
      this.update({orderId:this.resumeOrder, orderStatus:'', emailVerified:false, checkoutIssued:null, amount:null,orderCheck:'checking'})
    }
    const stageCheck = this.checkStageWindow()
    if (claim) { await stageCheck; await this.acceptClaim(claim) }
    else { await this.revalidate(); await stageCheck }
    if (this.state.orderId) await this.refreshOrder()
  }
  async revalidate(explicit = false): Promise<void> {
    const rev = ++this.revision
    clearTimeout(this.expiryTimer)
    const saved = this.read(DEVICE_KEY)
    const d = this.device(saved)
    if (!d) {
      const previous = this.state.message
      const message = ['device_missing', 'denied', 'expired', 'link_expired', 'device_limit', 'claim_sent'].includes(previous)
        ? previous : explicit ? 'device_missing' : 'free'
      this.update({ full: false, deviceManagement: null, message })
      return
    }
    this.update({ full: false, deviceManagement: null, message: 'checking' }) // Never trust a persisted flag or a cached authorization.
    try {
      const headers = { Authorization: 'Bearer ' + d.credential, 'X-Device-Id': d.deviceId }
      let data = await this.request('/access/status', undefined, headers)
      const validExpiry = (result: any) => {
        const expiry = Date.parse(result.credential_expires_at)
        if (result.status !== 'active' || result.product_code !== PRODUCT || !Number.isFinite(expiry) || expiry <= this.now()) throw new Error('Invalid access response')
        return expiry
      }
      let expiry = validExpiry(data)
      if (rev !== this.revision) return
      if (this.read(DEVICE_KEY) !== saved) return this.revalidate(explicit)
      if (expiry - this.now() <= RENEWAL_WINDOW_MS) {
        try {
          const renewed = await this.request('/access/renew', {}, headers)
          const newExpiry = validExpiry(renewed)
          if (newExpiry < expiry) throw new Error('Invalid renewal expiry')
          data = renewed
          expiry = newExpiry
        } catch (error) {
          // A definitive refusal must never fall back to the earlier grant.
          if (error instanceof BuyerError && [401, 403].includes(error.status)) throw error
          // A lost response or temporary failure is recoverable with the same
          // credential; the earlier authoritative status is valid until expiry.
          if (expiry <= this.now()) throw error
        }
      }
      if (rev !== this.revision) return
      if (this.read(DEVICE_KEY) !== saved) return this.revalidate(explicit)
      if (expiry <= this.now()) throw new Error('Access expired')
      // Server expiry is authoritative, even if another tab renewed while this
      // tab was closed. Reuse the credential and preserve the device identity.
      if (expiry !== Date.parse(d.expiresAt)) {
        try { this.write(DEVICE_KEY, JSON.stringify({...d, expiresAt: new Date(expiry).toISOString()})) }
        catch { /* A valid online check still authorizes; retry storage next check. */ }
      }
      this.remove(DEVICE_LIMIT_KEY)
      this.update({ full: true, deviceLimit: null, deviceManagement: readDeviceManagement(data.device_management), message: 'active' })
      clearTimeout(this.expiryTimer)
      this.expiryTimer = setTimeout(() => { if (expiry <= this.now()) this.deny('expired'); else void this.revalidate() }, Math.min(expiry - this.now(), 2147483647))
    } catch (error) {
      if (rev !== this.revision) return
      if (this.read(DEVICE_KEY) !== saved) return this.revalidate(explicit)
      if (error instanceof BuyerError && [401, 403].includes(error.status)) this.remove(DEVICE_KEY)
      this.update({ full: false, deviceManagement: null, message: error instanceof BuyerError && [401, 403].includes(error.status) ? 'denied' : 'unavailable' })
    }
  }
  priceQuote(): Promise<PriceQuote | null> {
    if (this.quotePending) return this.quotePending
    this.quotePending = this.fetchPriceQuote().finally(() => { this.quotePending = null })
    return this.quotePending
  }
  private async fetchPriceQuote(): Promise<PriceQuote | null> {
    try {
      const q = await this.request('/pricing', undefined, undefined, 75000)
      const count = q.first10_remaining
      if (![88, 99, 199].includes(q.amount) || q.currency !== 'TWD' ||
          !(count === null || (Number.isInteger(count) && count >= 0 && count <= 10)) ||
          (q.amount === 88 && !(count > 0)) || (q.amount === 99 && count !== null && count !== 0) ||
          (q.amount === 199 ? q.ends_at !== null || count !== null :
            typeof q.ends_at !== 'string' || !Number.isFinite(Date.parse(q.ends_at)))) return null
      return q
    } catch { return null }
  }
  async createOrder(email: string, confirmation: string) {
    if (this.state.busy) return
    if (!email.trim() || email.trim() !== confirmation.trim()) { this.update({ message: 'email_mismatch' }); return }
    this.update({ busy: true })
    try {
      if (!await this.checkStageWindow()) return
      if (this.state.orderId && (this.state.stageWindow === 'ready' || this.state.checkoutIssued !== false || !['expired','cancelled'].includes(this.state.orderStatus))) {
        await this.refreshOrder()
        return
      }
      // An approved scoped Stage buyer uses the server's fixed purchase key.
      // Other flows retain the existing cross-tab locking requirement.
      const idempotency_key = this.state.stageWindow === 'ready' ? this.newId() : await this.purchaseKey(email.trim())
      const data = await this.request('/orders', { email: email.trim(), idempotency_key })
      if (!uuidPattern.test(data.order_id) || !Number.isInteger(data.amount) || data.amount <= 0 || data.currency !== 'TWD' || !['pending', 'paid', 'expired', 'cancelled', 'refund_pending', 'refunded'].includes(data.status)) throw new Error()
      if (this.state.stageWindow !== 'ready') this.write(ORDER_KEY, data.order_id)
      this.update({ orderCheck:'checking', orderId: data.order_id, orderStatus: data.status, emailVerified: false, checkoutIssued: null, amount: data.amount, message: 'verify_email' })
      await this.refreshOrder()
    } catch (error) {
      if (this.hostedStage && error instanceof BuyerError && [401,403].includes(error.status)) this.update({stageWindow:'denied'})
      this.update({ message: error instanceof BuyerError && error.status === 429 ? 'purchase_rate_limited' :
        error instanceof BuyerError && [401,403].includes(error.status) ? 'purchase_denied' : 'unavailable' })
    }
    finally { this.update({ busy: false }) }
  }
  async refreshOrder() {
    const orderId = this.state.orderId
    if (!orderId || (this.hostedStage && !['ready','unscoped'].includes(this.state.stageWindow))) return
    const refresh = ++this.orderRefresh
    if (this.state.orderCheck !== 'ready') this.update({orderCheck:'checking'})
    try {
      const data = await this.request('/orders/' + orderId + '/status')
      if (refresh !== this.orderRefresh || this.state.orderId !== orderId) return
      if (typeof data.email_verified !== 'boolean' || !['pending', 'expired', 'paid', 'refund_pending', 'refunded', 'cancelled'].includes(data.status)) throw new Error()
      // A fragment is a navigation hint, never proof of payment or email verification.
      if (this.resumeOrder === orderId && data.email_verified) {
        if (this.state.stageWindow !== 'ready') { try { this.write(ORDER_KEY, orderId) } catch { /* The current tab can continue without persistence. */ } }
        this.resumeOrder = null
      }
      this.update({ orderCheck:'ready', emailVerified: data.email_verified, orderStatus: data.status,
        checkoutIssued: this.state.checkoutIssued === true || data.checkout_issued === true ? true : data.checkout_issued === false ? false : null,
        amount: [88, 99, 199].includes(data.amount) && data.currency === 'TWD' ? data.amount : null,
        ...(this.state.full || !['free', 'verify_email', 'ready_checkout', 'pending', 'paid_claim', 'order_closed'].includes(this.state.message) ? {} : { message: data.status === 'paid' ? 'paid_claim' : data.email_verified && data.status === 'pending' ? (data.checkout_issued === true || this.state.checkoutIssued === true ? 'pending' : 'ready_checkout') : data.status === 'pending' ? 'verify_email' : 'order_closed' }) })
    } catch (error) {
      if (refresh === this.orderRefresh && this.state.orderId === orderId && !this.state.full) this.update({
        orderCheck: error instanceof BuyerError && [401,403,404].includes(error.status) ? 'denied' : 'unavailable',
        emailVerified:false, orderStatus:'', checkoutIssued: this.state.checkoutIssued === true ? true : null, message: 'unavailable' })
    }
  }
  async checkout(): Promise<{ checkout_url: string; fields: Record<string, string> } | null> {
    if (this.state.busy || (this.hostedStage && !['ready','unscoped'].includes(this.state.stageWindow)) || !this.state.orderId || this.state.amount === null || !this.state.emailVerified || this.state.checkoutIssued !== false || this.state.orderStatus !== 'pending') return null
    ++this.orderRefresh
    this.update({ busy: true, checkoutIssued: null })
    try {
      const data = await this.request('/orders/' + this.state.orderId + '/checkout', {})
      if (data.checkout_url !== (this.paymentMode === 'production' ? PRODUCTION : STAGE) || !data.fields || Object.values(data.fields).some(v => typeof v !== 'string') ||
          data.fields.TotalAmount !== String(this.state.amount) || data.fields.MerchantTradeNo === undefined || data.fields.CheckMacValue === undefined || 'HashKey' in data.fields || 'HashIV' in data.fields) throw new Error()
      // Checkout is only navigation; it never changes verified access.
      this.update({ message: 'pending', checkoutIssued: true })
      return data
    } catch { this.update({ message: 'unavailable' }); await this.refreshOrder(); return null }
    finally { this.update({ busy: false }) }
  }
  async requestDeviceReleaseEmail(email: string) {
    if (this.state.busy || !email.trim()) return
    this.update({ busy: true })
    try {
      await this.request('/access/device-release/email-links', { email: email.trim() })
      this.update({ message: 'release_requested' })
    } catch {
      this.update({ message: 'release_unavailable' })
    } finally {
      this.update({ busy: false })
    }
  }
  async claimEmail(email: string) {
    if (this.state.busy || !email.trim()) return
    this.update({ busy: true })
    try {
      if (this.hostedStage && !await this.checkStageWindow()) { this.update({message:'claim_invite_unavailable'}); return }
      if (await this.claimRetryUntil(email)) { this.update({message:'claim_wait_local'}); return }
      await this.request('/access/email-links', { email: email.trim() })
      await this.rememberClaimRequest(email)
      this.update({ message: 'claim_sent' })
    }
    catch (error) {
      const denied = error instanceof BuyerError && [401,403].includes(error.status)
      this.update({ message: denied ? 'claim_denied' : error instanceof BuyerError && error.status === 429 ? 'claim_rate_limited' : 'claim_unavailable' })
    }
    finally { this.update({ busy: false }) }
  }
  async acceptClaim(proof: string) {
    this.deny('checking')
    if (!tokenPattern.test(proof)) { this.update({ message: 'link_expired' }); return }
    this.update({ busy: true })
    try {
      let deviceId = this.device()?.deviceId ?? this.read(DEVICE_ID_KEY)
      if (!deviceId || !uuidPattern.test(deviceId)) { deviceId = this.newId(); this.write(DEVICE_ID_KEY, deviceId) }
      const profile = detectDevice()
      const data = await this.request('/access/devices', { claim_session: proof, device_id: deviceId, ...(profile.device_type !== 'unknown' || profile.browser_name !== 'unknown' ? {profile} : {}) })
      if (!tokenPattern.test(data.device_credential) || Date.parse(data.credential_expires_at) <= this.now() || !Number.isFinite(Date.parse(data.credential_expires_at))) throw new Error()
      this.write(DEVICE_KEY, JSON.stringify({ deviceId, credential: data.device_credential, expiresAt: data.credential_expires_at }))
      await this.revalidate()
      if (this.state.full) { if (!this.hostedStage || this.state.stageWindow === 'unscoped') this.remove(ORDER_KEY); this.update({ orderCheck:'idle', orderId: null, orderStatus: '', emailVerified: false, checkoutIssued: null, amount: null }) }
    } catch (error) {
      if (error instanceof BuyerError && error.status === 409) {
        const deviceLimit = {capacity: error.capacity}
        try { this.write(DEVICE_LIMIT_KEY, JSON.stringify({rejected: true, ...deviceLimit})) }
        catch { /* Keep the notice for the current page. */ }
        this.update({deviceLimit})
      }
      this.update({ full: false, deviceManagement: null, message: error instanceof BuyerError && error.status === 409 ? 'device_limit' :
        error instanceof BuyerError && [400, 401, 403].includes(error.status) ? 'link_expired' : 'unavailable' })
    } finally { this.update({ busy: false }) }
  }
  async saveDeviceProfile(nickname: string): Promise<boolean> {
    const d = this.device()
    if (!d || !this.state.full || this.state.busy) return false
    this.update({busy:true})
    try {
      await this.request('/access/device-profile', {...detectDevice(), nickname: nickname.trim() || null},
        {Authorization: 'Bearer ' + d.credential, 'X-Device-Id': d.deviceId})
      await this.revalidate()
      return this.state.full
    } catch (error) {
      if (error instanceof BuyerError && [401,403].includes(error.status)) await this.revalidate()
      return false
    } finally { this.update({busy:false}) }
  }
  suspend() { this.deny(this.device() || this.state.full ? 'checking' : this.state.message) }
  dispose() { ++this.revision; clearTimeout(this.expiryTimer) }
}
