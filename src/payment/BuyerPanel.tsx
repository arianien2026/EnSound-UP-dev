import { useEffect, useRef, useState } from 'react'
import { BuyerClient, STAGE, PRODUCTION, type PaymentMode, type DeviceLimitNotice, type PriceQuote } from './BuyerClient.js'
export const messages: Record<string, [string, string]> = {
  free: ['目前使用免費版。已購買者可要求啟用信。', 'Free access. Already purchased? Request an access email.'],
  device_missing: ['此瀏覽器沒有可驗證的裝置憑證。已付款者可用原購買信箱要求啟用信。', 'No device credential was found in this browser. Already paid? Request an access email using your purchase email.'],
  checking: ['正在驗證使用權，暫以免費版使用。', 'Checking access; Free remains available.'],
  verify_email: ['請開啟驗證信，再返回此頁確認 Email。', 'Open your verification email, then check again here.'],
  ready_checkout: ['Email 已驗證，可前往綠界測試結帳。', 'Email verified. ECPay Stage checkout is available.'],
  pending: ['付款確認中，尚未開通完整版。', 'Payment pending. Full Access has not been activated.'],
  paid_claim: ['後端已確認付款。請要求啟用信以授權此裝置。', 'Payment confirmed by the backend. Request an access email for this device.'],
  claim_sent: ['已收到啟用信申請。請查看信箱，重寄需間隔 10 分鐘。', 'Access email request received. Check your inbox and wait 10 minutes before requesting again.'],
  active: ['此裝置已由後端驗證，完整版已啟用。', 'This device is verified. Full Access is active.'],
  denied: ['使用權無效或已撤銷，已回到免費版。', 'Access is invalid or revoked. Free access restored.'],
  expired: ['裝置憑證已過期，請重新要求啟用信。', 'Device credential expired. Request a new access email.'],
  link_expired: ['啟用連結或驗證階段已失效，請重新取得啟用信。', 'Access link or claim session expired. Request a new access email.'],
  device_limit: ['已達 3 個授權瀏覽器環境上限。請回原瀏覽器，或先要求裝置釋放信。', 'All three browser slots are in use. Return to an activated browser or request a device release email.'],
  release_requested: ['若符合條件，系統會寄出裝置釋放信。', 'If eligible, you will receive a device release email.'],
  release_unavailable: ['暫時無法要求裝置釋放信，請稍後重試。', 'Device release email is temporarily unavailable. Please try again later.'],
  unavailable: ['目前無法完成，請稍後重試；不會因此開通完整版。', 'Unavailable. Please retry; Full Access remains locked.'],
  email_mismatch: ['兩次輸入的 Email 必須相同。', 'Both email entries must match.'],
  order_closed: ['此訂單目前無法結帳，請確認訂單或聯絡客服。', 'This order cannot be checked out. Review it or contact support.'],
}
export function submitCheckout(data: { checkout_url: string; fields: Record<string, string> }, doc: Document = document, mode: PaymentMode = 'stage') {
  const destination = mode === 'production' ? PRODUCTION : STAGE
  if (data.checkout_url !== destination) throw new Error('Invalid checkout target')
  const form = doc.createElement('form'); form.method = 'POST'; form.action = destination
  form.target = '_self'; form.rel = 'noopener noreferrer'; form.hidden = true
  for (const [name, value] of Object.entries(data.fields)) {
    const input = doc.createElement('input'); input.type = 'hidden'; input.name = name; input.value = value; form.appendChild(input)
  }
  doc.body.appendChild(form)
  try { form.submit() } finally { form.remove() }
}
export function DeviceLimitAlert({ notice, onManage, onDismiss }: {
  notice: DeviceLimitNotice; onManage: () => void; onDismiss: () => void
}) {
  return <aside className="device-limit-alert" role="alert">
    <strong>裝置名額已滿 / Device limit reached</strong>
    <p>此瀏覽器未啟用，仍為免費版。 / This browser was not activated and remains on Free.</p>
    {notice.capacity && <p>上次申請時已使用 / Used at last attempt <strong>{notice.capacity.occupied}/{notice.capacity.limit}</strong><br />
      當時既有付費資格仍有效。 / Your paid entitlement was still active at the time of the request.</p>}
    <div className="device-limit-actions">
      <button type="button" onClick={onManage}>管理裝置 / Manage devices</button>
      <button type="button" onClick={onDismiss}>關閉此提示 / Dismiss notice</button>
    </div>
  </aside>
}
export function BuyerPanel({ client }: { client: BuyerClient }) {
  const [state, setState] = useState(client.state)
  const [quote, setQuote] = useState<PriceQuote | null>(null)
  const quoteSequence = useRef(0)
  const refreshQuote = () => {
    const sequence = ++quoteSequence.current
    void client.priceQuote().then(q => { if (sequence === quoteSequence.current) setQuote(q) })
  }
  useEffect(() => {
    refreshQuote()
    const timer = setInterval(refreshQuote, 30000)
    return () => { ++quoteSequence.current; clearInterval(timer) }
  }, [client])
  const releaseButton = useRef<HTMLButtonElement>(null)
  const emailInput = useRef<HTMLInputElement>(null)
  const [checkoutError, setCheckoutError] = useState(false)
  const [email, setEmail] = useState(''); const [confirmation, setConfirmation] = useState('')
  useEffect(() => { setState(client.state); return client.subscribe(() => setState(client.state)) }, [client])
  const msg = checkoutError ? messages.unavailable : client.paymentMode === 'production' && state.message === 'ready_checkout'
    ? ['Email 已驗證，可前往綠界結帳。', 'Email verified. ECPay checkout is available.']
    : messages[state.message] || messages.unavailable
  const devices = state.full ? state.deviceManagement : null
  const releaseTime = devices?.release_available_at
    ? new Date(devices.release_available_at).toLocaleString(undefined, { timeZoneName: 'short' }) : null
  return <section className="buyer-panel" aria-label="購買與啟用 / Purchase and access">
    <h3>購買與啟用 / Purchase and access</h3>
    {state.deviceLimit && <DeviceLimitAlert notice={state.deviceLimit}
      onDismiss={() => client.dismissDeviceLimit()}
      onManage={() => (email.trim() ? releaseButton.current : emailInput.current)?.focus()} />}
    {client.paymentMode === 'stage' && <p>Development · ECPay Stage（測試付款）</p>}
    <p>完整版需連線驗證及使用。<br />Full Access requires an internet connection.</p>
    <p role="status" aria-live="polite">{msg[0]}<br />{msg[1]}</p>
    <p>一次購買可授權 3 個瀏覽器環境。Chrome、Edge 與不同瀏覽器設定檔各占一個名額。請固定使用同一設定檔。清除網站資料可能需要重新啟用，舊名額仍占用。<br />
      One purchase covers three browser environments. Chrome, Edge, and separate browser profiles each use a slot. Use the same profile. Clearing site data can require reactivation while the old slot stays occupied.</p>
    {devices ? <div aria-label="裝置授權 / Device authorization">
      <p>已使用 / Used {devices.occupied}/{devices.limit} · 剩餘 / Remaining {devices.remaining}</p>
      <p>目前瀏覽器代碼 / Current browser code <code>{devices.browser_code}</code></p>
      <p>{devices.release_available
        ? '30 天冷卻已結束，可以釋放裝置。 / No release cooldown is active.'
        : `30 天冷卻中，可再次釋放時間：${releaseTime} / Release cooldown until ${releaseTime}`}</p>
    </div> : state.full && <p>目前無法顯示裝置名額，請重查。 / Device information is unavailable. Recheck this device.</p>}
    <label>Email<input ref={emailInput} type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} /></label>
    <p>已付款？輸入購買時的 Email 並要求啟用信，再用此瀏覽器開啟信中連結。<br />
      Already paid? Enter your purchase email, request an access email, and open the link in this browser.</p>
    <button type="button" disabled={state.busy || !email} onClick={() => { setCheckoutError(false); void client.claimEmail(email) }}>要求啟用信 / Request access email</button>
    <button ref={releaseButton} type="button" disabled={state.busy || !email.trim()} onClick={() => { setCheckoutError(false); void client.requestDeviceReleaseEmail(email) }}>
      要求裝置釋放信 / Request device release email
    </button>
    <p>使用原購買信箱開啟釋放信，依註冊時間及代碼選擇要釋放的裝置。釋放會立即停用該裝置，每份授權每 30 天可釋放一次。<br />
      Use the purchase email to open the release link. Match the device by registration time and code. Releasing it disables that device immediately. Each license allows one release per 30 days.</p>
    <div aria-label="目前價格 / Current price">
      {quote ? <>
        <p><strong>{quote.amount === 199 ? '正式售價 / Regular price' : '🌻 新作上市限定 / Launch offer'}：NT${quote.amount}</strong></p>
        {quote.ends_at && <p>限時 7 天優惠 NT$99，截止 / Seven-day NT$99 offer until {new Date(quote.ends_at).toLocaleString(undefined, {timeZoneName: 'short'})}</p>}
        {quote.first10_remaining !== null && <p>🎁 前 10 個優惠名額 NT$88 · 目前可預約 {quote.first10_remaining}/10 / First 10 offer slots NT$88 · Currently available {quote.first10_remaining}/10</p>}
        {quote.first10_remaining !== null && <p>名額依有效訂單保留；未取得付款表單的逾期訂單會釋出。已發出付款表單或已付款的名額不再釋出。 / Slots are reserved by valid orders. Expired orders without an issued payment form release their slot; issued forms and paid orders do not.</p>}
        <p>價格及名額可能變動，請在付款前確認實際訂單金額。 / Price and availability may change; confirm the order total before payment.</p>
      </> : <p role="status">正在取得價格或目前無法取得報價，請稍後重試。 / Loading price or quote unavailable. Please retry.</p>}
    </div>
    <label>再次確認 Email / Confirm email<input type="email" autoComplete="off" value={confirmation} onChange={e => setConfirmation(e.target.value)} /></label>
    <button type="button" disabled={state.busy || !quote || !email || email !== confirmation} onClick={() => { setCheckoutError(false); void client.createOrder(email, confirmation).then(refreshQuote) }}>建立訂單並寄驗證信 / Create order</button>
    {state.amount !== null && <p>後端訂單金額 / Order total: NT${state.amount}</p>}
    {state.orderId && <><button type="button" disabled={state.busy} onClick={() => { setCheckoutError(false); void client.refreshOrder() }}>確認 Email／付款狀態 / Check status</button>
      <button type="button" disabled={state.busy || !state.emailVerified || state.amount === null || state.orderStatus !== 'pending'} onClick={async () => {
        setCheckoutError(false)
        const data = await client.checkout()
        if (data) {
          try { submitCheckout(data, document, client.paymentMode) }
          catch { setCheckoutError(true) }
        }
      }}>{client.paymentMode === 'production' ? '綠界結帳 / ECPay checkout' : '綠界測試結帳 / ECPay Stage checkout'}</button></>}
    <button type="button" disabled={state.busy} onClick={() => { setCheckoutError(false); void client.revalidate(true) }}>重新驗證此裝置 / Recheck this device</button>
    <p>付款返回頁面不會自動授權；啟用信需在 15 分鐘內使用。<br />Returning from checkout does not grant access. Use access email within 15 minutes.</p>
  </section>
}
