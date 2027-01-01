import { useEffect, useRef, useState } from 'react'
import { BuyerClient, STAGE, PRODUCTION, type PaymentMode, type DeviceLimitNotice, type PriceQuote, detectDevice, type DeviceSummary } from './BuyerClient.js'
export const messages: Record<string, [string, string]> = {
  free: ['目前使用免費版。已購買者可要求啟用信。', 'Free access. Already purchased? Request an access email.'],
  device_missing: ['此瀏覽器沒有可驗證的裝置憑證。已付款者可用原購買信箱要求啟用信。', 'No device credential was found in this browser. Already paid? Request an access email using your purchase email.'],
  checking: ['正在驗證使用權，暫以免費版使用。', 'Checking access; Free remains available.'],
  verify_email: ['請開啟驗證信，驗證後將在目前視窗接續付款。', 'Open your verification email to continue payment in that tab.'],
  ready_checkout: ['Email 已驗證，可前往綠界測試結帳。', 'Email verified. ECPay Stage checkout is available.'],
  pending: ['付款確認中，尚未開通完整版。', 'Payment pending. Full Access has not been activated.'],
  paid_claim: ['後端已確認付款。請要求啟用信以授權此裝置。', 'Payment confirmed by the backend. Request an access email for this device.'],
  claim_invite_unavailable: ['測試資格尚未確認，未寄出啟用信。已付款者不必再次購買。', 'Test invitation not verified; no access email was requested. Do not purchase again.'],
  claim_denied: ['啟用信申請未獲受理。若已付款，請勿再次購買；請確認原購買信箱或聯絡客服。', 'Access email request was not accepted. If already paid, do not purchase again; check your purchase email or contact support.'],
  claim_rate_limited: ['啟用信申請次數暫達上限，請稍後重試。無需再次付款。', 'Access email request limit reached. Wait before retrying. Do not pay again.'],
  claim_unavailable: ['暫時無法確認啟用信是否寄出。請先查收信箱，勿重複申請或付款。', 'Cannot confirm whether the access email was sent. Check your inbox before retrying; do not pay again.'],
  claim_sent: ['已收到啟用信申請，請查看信箱（含垃圾郵件）。','Access email request received. Check your inbox and spam folder.'],
  claim_wait_local: ['請等候本次啟用信申請的倒數結束。','Wait until the local resend countdown ends.'],
  active: ['此裝置已由後端驗證，完整版已啟用。', 'This device is verified. Full Access is active.'],
  denied: ['使用權無效或已撤銷，已回到免費版。', 'Access is invalid or revoked. Free access restored.'],
  expired: ['裝置憑證已過期，請重新要求啟用信。', 'Device credential expired. Request a new access email.'],
  link_expired: ['啟用連結或驗證階段已失效，請重新取得啟用信。', 'Access link or claim session expired. Request a new access email.'],
  device_limit: ['已達 3 個授權瀏覽器環境上限。請回原瀏覽器，或先要求裝置釋放信。', 'All three browser slots are in use. Return to an activated browser or request a device release email.'],
  release_requested: ['若符合條件，系統會寄出裝置釋放信。', 'If eligible, you will receive a device release email.'],
  release_unavailable: ['暫時無法要求裝置釋放信，請稍後重試。', 'Device release email is temporarily unavailable. Please try again later.'],
  unavailable: ['目前無法完成，請稍後重試；不會因此開通完整版。', 'Unavailable. Please retry; Full Access remains locked.'],
  purchase_rate_limited: ['申請次數暫時達上限。請稍後再試，不要連續寄信。', 'Request limit reached. Wait before retrying; do not request repeatedly.'],
  purchase_denied: ['這次購買未獲受理，請確認資格或聯絡客服。', 'Purchase was not accepted. Check eligibility or contact support.'],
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
type View = 'home' | 'purchase' | 'activate' | 'devices'

export function DeviceLimitAlert({ notice, onManage, onDismiss, isZh = true }: {
  notice: DeviceLimitNotice; onManage: () => void; onDismiss: () => void; isZh?: boolean
}) {
  const t = (zh: string, en: string) => isZh ? zh : en
  return <aside className="device-limit-alert" role="alert">
    <strong>{t('裝置名額已滿', 'Device limit reached')}</strong>
    <p>{t('此瀏覽器尚未啟用。請移除一個不再使用的裝置，再重新啟用。', 'This browser is not activated. Remove an unused device, then try activating again.')}</p>
    {notice.capacity && <p>{t('上次申請時已使用', 'Used at last attempt')} <strong>{notice.capacity.occupied}/{notice.capacity.limit}</strong> · {t('當時付費資格仍有效。', 'Your paid access was active at that time.')}</p>}
    <div className="device-limit-actions">
      <button type="button" onClick={onManage}>{t('管理裝置', 'Manage devices')}</button>
      <button type="button" onClick={onDismiss}>{t('關閉提示', 'Dismiss notice')}</button>
    </div>
  </aside>
}

export function BuyerPanel({ client, isZh = true, onClose, initialPurchase = false }: { client: BuyerClient; isZh?: boolean; onClose?: () => void; initialPurchase?: boolean }) {
  const t = (zh: string, en: string) => isZh ? zh : en
  useEffect(() => { client.setLanguage(isZh) }, [client, isZh])
  const [state, setState] = useState(client.state)
  const [view, setView] = useState<View>(() => client.state.deviceLimit ? 'devices' :
    (client.state.orderId || initialPurchase) ? 'purchase' : 'home')
  const [quote, setQuote] = useState<PriceQuote | null>(null)
  const quoteSequence = useRef(0)
  const quoteInFlight = useRef(false)
  const quoteFailures = useRef(0)
  const [quoteFailed, setQuoteFailed] = useState(false)
  const refreshQuote = (manual = false) => {
    if (manual) quoteFailures.current = 0
    if (quoteInFlight.current || quoteFailures.current >= 2) return
    const sequence = ++quoteSequence.current
    quoteInFlight.current = true
    setQuoteFailed(false)
    void client.priceQuote().then(q => {
      if (sequence !== quoteSequence.current) return
      quoteInFlight.current = false
      quoteFailures.current = q ? 0 : quoteFailures.current + 1
      setQuote(q)
      setQuoteFailed(!q)
    })
  }
  const [checkoutError, setCheckoutError] = useState(false)
  const [email, setEmail] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [claimUntil, setClaimUntil] = useState(0)
  const [clock, setClock] = useState(Date.now)
  const [freshTestError, setFreshTestError] = useState(false)
  useEffect(() => {
    let alive = true
    setClaimUntil(0)
    void client.claimRetryUntil(email).then(until => { if (alive) { setClaimUntil(until); setClock(Date.now()) } })
    return () => { alive = false }
  }, [client, email, state.message, state.busy])
  useEffect(() => {
    if (!claimUntil) return
    const timer = window.setInterval(() => { const now = Date.now(); setClock(now); if (now >= claimUntil) window.clearInterval(timer) }, 1000)
    return () => window.clearInterval(timer)
  }, [claimUntil])
  const claimSeconds = Math.max(0, Math.ceil((claimUntil-clock)/1000))
  const claimClock = String(Math.floor(claimSeconds/60)).padStart(2,'0') + ':' + String(claimSeconds%60).padStart(2,'0')
  const [releaseOpen, setReleaseOpen] = useState(false)
  const [editingName, setEditingName] = useState(false)
  const [nickname, setNickname] = useState('')
  const [profileNotice, setProfileNotice] = useState('')
  const [lastAction, setLastAction] = useState<'purchase' | 'activate' | 'devices' | 'recheck' | null>(null)
  useEffect(() => { setState(client.state); return client.subscribe(() => setState(client.state)) }, [client])
  const checking = !state.full && state.message === 'checking'
  const current: View = state.full ? 'devices' : state.deviceLimit ? 'devices' :
    view === 'purchase' && state.orderStatus === 'paid' ? 'activate' : view
  const stageBlocked = !['not_applicable','ready','unscoped'].includes(state.stageWindow)
  const stageHelp = state.stageWindow === 'checking'
    ? [t('正在確認測試資格…','Checking test invitation…')]
    : state.stageWindow === 'denied'
      ? [t('本次測試邀請無效、未帶入或信箱不符。請使用原始完整測試連結與指定信箱，不要重複下單。','Test invitation or email missing or rejected. Open the original complete test link and use the designated email; do not order again.')]
      : [t('暫時無法確認測試資格，測試窗口可能已失效。請重新檢查，不會建立訂單或寄信。','Cannot check the test invitation; the test window may have expired. Recheck without creating an order or sending email.')]
  const showQuote = !checking && current === 'purchase' && (!state.orderId || (state.stageWindow !== 'ready' && state.checkoutIssued === false && ['expired','cancelled'].includes(state.orderStatus)))
  useEffect(() => {
    if (!state.orderId || stageBlocked || state.orderCheck === 'denied' || !['purchase','activate'].includes(current) || state.full) return
    const refresh = () => { if (!client.state.busy && document.visibilityState === 'visible') void client.refreshOrder() }
    refresh()
    const timer = setInterval(refresh, 10000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => { clearInterval(timer); window.removeEventListener('focus', refresh); document.removeEventListener('visibilitychange', refresh) }
  }, [client, state.orderId, current, state.full, stageBlocked, state.orderCheck === 'denied'])
  // Warm the service once when the service menu opens. Purchase-only polling
  // stops when hidden or after two failed attempts; it is not a keep-alive job.
  const warmQuote = !checking && !stageBlocked && !state.full && current === 'home' && !state.orderId
  useEffect(() => {
    if (!showQuote && !warmQuote) return
    if (document.visibilityState !== 'hidden') refreshQuote()
    const timer = showQuote ? setInterval(() => {
      if (document.visibilityState === 'visible') refreshQuote()
    }, 30000) : undefined
    return () => { ++quoteSequence.current; quoteInFlight.current = false; clearInterval(timer) }
  }, [client, showQuote, warmQuote])
  const navigate = (next: View) => {
    setCheckoutError(false); setReleaseOpen(false); setLastAction(null); setView(next)
  }
  const recheck = () => { setLastAction('recheck'); setCheckoutError(false); void client.revalidate(true) }
  const release = () => { setLastAction('devices'); setCheckoutError(false); void client.requestDeviceReleaseEmail(email) }
  const claim = () => { setLastAction('activate'); setCheckoutError(false); void client.claimEmail(email) }
  const msg = checkoutError ? messages.unavailable : client.paymentMode === 'production' && state.message === 'ready_checkout' ? ['Email 已驗證，可前往綠界付款。', 'Email verified. ECPay checkout is available.'] : messages[state.message] || messages.unavailable
  const devices = state.full ? state.deviceManagement : null
  const detected = detectDevice()
  const currentDevice = devices?.devices?.find(d => d.current)
  const typeLabel = (kind: string | null) => ({windows:t('Windows 電腦','Windows computer'), mac:t('Mac 電腦','Mac computer'), linux:t('Linux 電腦','Linux computer'), android:t('Android 手機','Android phone'), android_tablet:t('Android 平板','Android tablet'), iphone:'iPhone', ipad:'iPad'} as Record<string,string>)[kind || ''] || t('未辨識裝置','Unknown device')
  const browserLabel = (kind: string | null) => ({chrome:'Chrome',edge:'Edge',safari:'Safari',firefox:'Firefox',opera:'Opera',samsung:'Samsung Internet'} as Record<string,string>)[kind || ''] || t('未辨識瀏覽器','Unknown browser')
  const deviceLabel = (d: DeviceSummary) => {
    const type = d.device_type || (d.current ? detected.device_type : null)
    const browser = d.browser_name || (d.current ? detected.browser_name : null)
    return typeLabel(type) + ' · ' + browserLabel(browser)
  }
  const releaseTime = devices?.release_available_at
    ? new Date(devices.release_available_at).toLocaleString(isZh ? 'zh-TW' : 'en', { timeZoneName: 'short' }) : null
  const emailField = (label: string) => <label>{label}<input type="email" autoComplete="email" value={email} onChange={e => setEmail(e.target.value)} /></label>
  type Tone = 'info' | 'success' | 'warning' | 'error'
  const messageTone: Tone = ['active','ready_checkout','paid_claim','claim_sent','release_requested'].includes(state.message) ? 'success' :
    ['unavailable','claim_invite_unavailable','claim_unavailable','claim_rate_limited','claim_wait_local','purchase_rate_limited','checking','pending','device_missing','expired','release_unavailable'].includes(state.message) ? 'warning' :
    ['denied','claim_denied','link_expired','purchase_denied','email_mismatch','order_closed'].includes(state.message) ? 'error' : 'info'
  const status = (zh: string, en: string, tone: Tone = 'info') => <p className={`buyer-status buyer-status-${tone}`} role="status" aria-live="polite">{t(zh,en)}</p>
  const rules = <details className="buyer-details">
    <summary>{t('裝置與啟用說明', 'Device and activation help')}</summary>
    <h4>{t('第一次購買','First-time purchase')}</h4>
    <ol className="buyer-steps">
      <li>{t('輸入 Email 並開啟驗證信。','Enter your email and open the verification link.')}</li>
      <li>{t('前往綠界，完整填寫所有必填資料並完成付款驗證。','Complete all required ECPay fields and payment verification.')}</li>
      <li>{t('付款確認後寄送啟用信，在想使用的瀏覽器開啟連結，看到藍色「管理完整版」即完成。','After payment is confirmed, request an access email, open its link in the intended browser, and look for the blue Full Access button.')}</li>
    </ol>
    <h4>{t('新增第二或第三個瀏覽器','Add a second or third browser')}</h4>
    <ol className="buyer-steps">
      <li>{t('在想使用的瀏覽器開啟 EnSound UP，選擇「我已付費」。','Open EnSound UP in the intended browser and choose Already paid.')}</li>
      <li>{t('輸入原購買信箱。每次申請啟用信至少間隔 10 分鐘（包含其他裝置）。','Enter the original purchase email. Wait at least 10 minutes between access-email requests, including on other devices.')}</li>
      <li>{t('在原瀏覽器開啟新啟用信；若郵件預設開啟其他瀏覽器，請複製連結再貼到想啟用的瀏覽器。無需再次付款。','Open the new link in the intended browser. If email opens a different browser, copy the link and paste it into the intended browser. No second payment.')}</li>
    </ol>
    <p>{t('一次購買可在 3 個瀏覽器環境使用。Chrome、Edge、Safari 或不同瀏覽器設定檔各占一個名額。請使用一般模式及相同設定檔；清除網站資料可能需要重新啟用，舊名額仍占用。',
      'One purchase covers three browser environments. Chrome, Edge, Safari and separate browser profiles each use a slot. Use the same regular browser profile; clearing site data may require reactivation while the old slot remains occupied.')}</p>
    <p>{t('完整版需要網路連線。每份授權每 30 天可移除一個裝置，移除後該裝置立即停用。', 'Full Access requires internet. Each license allows one release per 30 days; removing a device disables it immediately.')}</p>
  </details>
  const existingOrder = Boolean(state.orderId && (state.stageWindow === 'ready' || state.checkoutIssued !== false || !['expired','cancelled'].includes(state.orderStatus)))
  const refund = ['refund_pending','refunded'].includes(state.orderStatus)
  const canPay = !stageBlocked && !state.busy && state.orderCheck === 'ready' && state.checkoutIssued === false && state.emailVerified && state.amount !== null && state.orderStatus === 'pending'
  const step = state.orderStatus === 'paid' ? 3 : state.emailVerified ? 2 : 1
  const progress = <ol className="buyer-progress" aria-label={t('購買進度','Purchase progress')}>{[t('驗證信箱','Verify email'),t('付款','Payment'),t('啟用','Activate')].map((label,i)=><li key={i} aria-current={step === i+1 ? 'step' : undefined} className={step > i+1 ? 'complete' : step === i+1 ? 'current' : ''}>{step > i+1 ? '✓' : i+1} {label}</li>)}</ol>
  return <section className="buyer-panel" data-buyer-view={checking ? 'checking' : current} aria-label={t('購買與啟用', 'Purchase and access')}>
    {client.paymentMode === 'stage' && <p className="buyer-stage">Development · {t('綠界測試付款', 'ECPay Stage')}</p>}
    {checking ? <>
      <h3>{t('正在驗證完整版授權…', 'Verifying Full Access…')}</h3>
      {status('請稍候，首次連線可能需要較長時間。無需再次購買。', 'Please wait. The first connection may take longer. Do not purchase again.')}
    </> : <>
      {current !== 'home' && !state.full && !state.deviceLimit && <button className="buyer-back" type="button" disabled={state.busy} onClick={() => navigate('home')}>{t('← 返回服務選單', '← Back to services')}</button>}
      {state.deviceLimit && <DeviceLimitAlert notice={state.deviceLimit} isZh={isZh}
        onDismiss={() => { client.dismissDeviceLimit(); navigate('devices') }}
        onManage={() => { navigate('devices'); setReleaseOpen(true) }} />}
      {current === 'home' && <>
        <h3>{t('EnSound UP 完整版','EnSound UP Full Access')}</h3>
        {status(state.message === 'unavailable' ? '暫時無法驗證。已購買者請先重新驗證，不需重新購買。' : msg[0],
          state.message === 'unavailable' ? 'Access is temporarily unavailable. If you purchased already, recheck instead of buying again.' : msg[1], messageTone)}
        <p className="buyer-step-label">{t('1. 先購買','1. Purchase first')}</p>
        <button className="buyer-choice buyer-purple" type="button" disabled={state.busy} onClick={() => navigate('purchase')}>
          <strong>{existingOrder ? t('繼續既有訂單','Continue existing order') : t('第一次購買','First-time purchase')}</strong>
          <span>{t('進入付費流程','Start the payment process')}</span>
        </button>
        <p className="buyer-step-label">{t('2. 再啟用','2. Then activate')}</p>
        <button className="buyer-choice buyer-blue" type="button" disabled={state.busy} onClick={() => navigate('activate')}>
          <strong>{t('我已付費，需啟用完整版','Already paid? Activate Full Access')}</strong>
          <span>{t('第一次啟用／重新啟用／換手機／換電腦','First activation / reactivation / new phone / new computer')}</span>
        </button>
        <button className="buyer-choice" type="button" disabled={state.busy} onClick={() => navigate('devices')}>
          <strong>{t('管理我的裝置','Manage my devices')}</strong>
          <span>{t('查看名額或移除舊裝置','Check slots or remove an unused device')}</span>
        </button>
        <button className="buyer-secondary" type="button" disabled={state.busy} onClick={recheck}>{t('重新驗證完整版授權','Recheck Full Access')}</button>
        <p className="buyer-recheck-help">{t('此瀏覽器曾啟用完整版，但目前顯示免費版時使用。','Use when this browser was activated but now shows Free.')}</p>
      </>}
      {current === 'purchase' && <>
        <h3>{t('購買完整版','Purchase Full Access')}</h3>{progress}
        <p>{t('一次購買，完整挑戰、測驗、計分結果與無限 Repeat，最多 3 個瀏覽器環境。','One-time purchase: full challenges, tests, scores and unlimited Repeat, for up to three browser environments.')}</p>
        {!existingOrder && <div className="buyer-price">
          {quote ? <>
            <strong>{quote.amount === 199 ? t('正式售價','Regular price') : t('🌻 新作上市限定','🌻 Launch offer')}: NT${quote.amount}</strong>
            {quote.ends_at && <p>{t('限時 7 天優惠 NT$99，截止','Seven-day NT$99 offer until')} {new Date(quote.ends_at).toLocaleString(isZh?'zh-TW':'en',{timeZoneName:'short'})}</p>}
            {quote.first10_remaining !== null && <>
              <p>{t('🎁 前 10 名限定 NT$88 · 目前可預約','🎁 First 10 slots NT$88 · Available')} {quote.first10_remaining}/10</p>
              <details className="buyer-details"><summary>{t('優惠名額規則','Offer slot rules')}</summary><p>{t('有效訂單保留名額；未取得付款表單的逾期訂單會釋出。已發出付款表單或已付款的名額不再釋出。','Valid orders reserve slots. Expired orders without issued payment forms release them; issued forms and paid orders do not.')}</p></details>
            </>}
          </> : <div aria-live="polite">
            {quoteFailed ? <>
              {status('暫時無法取得價格。你的 Email 已保留，請重新取得價格，不用重新填寫。','Price temporarily unavailable. Your email entries are preserved; retry without re-entering them.','warning')}
              <button type="button" className="buyer-secondary" onClick={()=>refreshQuote(true)}>{t('重新取得價格','Retry price')}</button>
            </> : status('⏳ 系統正在準備服務，首次載入可能需要 1～2 分鐘。請稍候，無須重新整理。','⏳ Preparing the service. The first load may take 1–2 minutes. Please wait; no refresh needed.')}
          </div>}
          <p>{t('價格可能變動，付款前請確認實際訂單金額。','Prices may change. Confirm your order total before paying.')}</p>
        </div>}
        {stageBlocked && <div role="alert" className={state.stageWindow === 'denied' ? 'buyer-status buyer-status-error' : 'buyer-status buyer-status-warning'}>
          <p>{stageHelp[0]}</p>
          {state.stageWindow === 'unavailable' && <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.checkStageWindow().then(ok=>{if(ok)void client.refreshOrder()})}>{t('重新檢查測試資格','Recheck test invitation')}</button>}
        </div>}
        {!stageBlocked && lastAction === 'purchase' && (checkoutError || ['unavailable','email_mismatch','purchase_denied','purchase_rate_limited'].includes(state.message)) &&
          status(state.message === 'unavailable' && !existingOrder && !checkoutError
            ? t('尚未確認訂單是否建立。請勿更換信箱重複下單；可確認同一次申請。','Order creation not confirmed. Do not order again using a different email; check the same attempt.')
            : msg[0], state.message === 'unavailable' && !existingOrder && !checkoutError ? 'Order creation not confirmed. Do not order again using a different email; check the same attempt.' : msg[1], checkoutError ? 'warning' : messageTone)}
        <p className="buyer-policy">{t('綠界線上付款。購買後 7 日內可聯絡客服提出退款申請；退款申請登記後，立即停止完整版使用。','Online payment by ECPay. Contact support within 7 days of purchase to request a refund. Access stops as soon as the refund request is recorded.')}</p>
        {!existingOrder ? <>
          <p className="buyer-note">{t('為避免信箱輸入錯誤，請輸入兩次電子郵件地址，以便順利收到驗證及啟用信。','Enter your email twice to avoid mistakes and receive verification and activation emails.')}</p>
          {emailField(t('購買信箱','Purchase email'))}
          <label>{t('再次確認 Email','Confirm email')}<input type="email" autoComplete="off" value={confirmation} onChange={e=>setConfirmation(e.target.value)} /></label>
          {confirmation && email.trim() !== confirmation.trim() && status('兩次信箱不一致，請重新確認。','Email addresses do not match.','error') }
          <button className="buyer-primary buyer-purple" type="button" disabled={stageBlocked || state.busy || !quote || !email.trim() || email.trim() !== confirmation.trim()} onClick={()=>{setLastAction('purchase');setCheckoutError(false);void client.createOrder(email,confirmation).then(()=>refreshQuote())}}>{state.busy && lastAction === 'purchase' ? t('正在處理訂單與驗證信…','Preparing order and verification email…') : t('建立訂單並寄驗證信','Create order and send verification email')}</button>
          {state.busy && lastAction === 'purchase' && status('請稍候，無須再次點擊。','Please wait. No need to click again.','warning')}
          {!state.busy && stageBlocked && <p className="buyer-note">{t('測試資格未確認，暫不能建立訂單。','Test invitation must be verified before creating an order.')}</p>}
          {!state.busy && !stageBlocked && !quote && <p className="buyer-note">{quoteFailed ? t('取得價格後即可建立訂單，不需重新輸入 Email。','You can create an order once pricing is available; no need to re-enter email.') : t('取得價格後，按鈕會自動啟用。','The button will automatically enable when pricing is available.')}</p>}
        </> : <>
          <p className="buyer-note">{t('繼續既有訂單','Continuing existing order')} · {state.orderId?.slice(0,8)}</p>
          {state.amount !== null && <p className="buyer-order-total">{t('訂單金額','Order total')}: <strong>NT${state.amount}</strong></p>}
          {stageBlocked ? null : state.orderCheck !== 'ready' ? <>
              {status(state.orderCheck === 'denied' ? '無法確認這筆舊訂單。請聯絡客服，不要重新付款。' : state.orderCheck === 'unavailable' ? '暫時無法確認原訂單，請勿重新付款或寄信。' : '正在確認原訂單進度…',
                state.orderCheck === 'denied' ? 'This saved order could not be verified. Contact support; do not pay again.' : state.orderCheck === 'unavailable' ? 'Cannot confirm the original order. Do not pay or send email again.' : 'Checking the original order…', state.orderCheck === 'denied' ? 'error' : state.orderCheck === 'unavailable' ? 'warning' : 'info')}
              <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.refreshOrder()}>{t('重新確認原訂單','Check original order')}</button>
            </> : refund ? status(state.orderStatus === 'refund_pending' ? '退款處理中，完整版已停止使用。' : '此訂單已退款。', state.orderStatus === 'refund_pending' ? 'Refund pending. Full Access is suspended.' : 'This order has been refunded.','warning') :
            state.checkoutIssued === true ? <>
              {status('已開始付款，正在確認原訂單。請勿再次付款或重新下單。若付款未完成或出現錯誤，請聯絡客服查核原交易。','Payment was initiated. Checking the original order. Do not pay or order again. Contact support if interrupted or an error occurred.','warning')}
              <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.refreshOrder()}>{t('重新確認付款狀態','Check payment status')}</button>
            </> : ['expired','cancelled'].includes(state.orderStatus) ? status('此訂單已逾期或取消。請聯絡客服確認後續處理。','This order has expired or was cancelled. Contact support for next steps.','warning') : state.emailVerified && state.orderStatus === 'pending' ? <>
              {status('✓ Email 驗證成功，可以繼續付款。','✓ Email verified. Continue to payment.','success')}
              <p className="buyer-note">{t('請完整填寫綠界必填資料（包含姓名、手機等），並完成付款驗證。','Complete all required ECPay fields, including name and phone, and finish payment verification.')}</p>
              <button className="buyer-primary buyer-purple" type="button" disabled={!canPay} onClick={async()=>{
                setLastAction('purchase');setCheckoutError(false);const data=await client.checkout()
                if(data){try{submitCheckout(data,document,client.paymentMode)}catch{setCheckoutError(true)}}
              }}>{state.busy?t('正在連線綠界…','Connecting to ECPay…'):client.paymentMode==='production'?t('前往綠界付款','Pay with ECPay'):t('前往綠界測試付款','Pay with ECPay Stage')}</button>
              {state.checkoutIssued === null && <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.refreshOrder()}>{t('確認原訂單狀態','Check original order')}</button>}
            </> : <>
              {status('請查收驗證信並點擊連結。驗證成功後，會在該視窗接續付款。若未收到，請先檢查垃圾郵件。','Check your inbox and spam folder, then open the verification link to continue payment in that tab.')}
              <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.refreshOrder()}>{t('重新確認信箱驗證','Check email verification')}</button>
            </>}
        </>}
      </>}
      {current === 'activate' && <>
        <h3>{t('啟用此瀏覽器','Activate this browser')}</h3>{state.orderStatus === 'paid' && progress}
        {state.orderCheck === 'ready' && state.orderStatus === 'paid' && status('付款成功！只差最後一步：啟用此瀏覽器。無需再次付款。','Payment successful! One final step: activate this browser. No need to pay again.','success')}
        {(lastAction === 'activate' || lastAction === 'recheck') && ['claim_sent','claim_invite_unavailable','claim_denied','claim_rate_limited','claim_wait_local','claim_unavailable','unavailable','device_missing','denied','link_expired','expired'].includes(state.message) ? status(msg[0],msg[1],messageTone) :
          state.message === 'link_expired' ? status('啟用連結已失效，請重新索取啟用信。','The access link has expired. Request a new email.','error') : null}
        <ol className="buyer-steps">
          <li>{t('輸入原購買信箱，索取啟用信。','Enter your purchase email and request an access email.')}</li>
          <li>{t('在此瀏覽器的一般模式打開信中連結，15 分鐘內確認啟用。','Open the link in this same regular browser and confirm within 15 minutes.')}</li>
          <li>{t('看到藍色「管理完整版」按鈕，即可開始完整版。','When the blue Full Access button appears, start learning.')}</li>
        </ol>
        {refund && status(state.orderStatus==='refund_pending'?'此瀏覽器記錄的訂單正在退款，該訂單目前無法啟用。':'此瀏覽器記錄的訂單已退款，該訂單無法啟用。',state.orderStatus==='refund_pending'?'The order saved in this browser is pending refund and cannot be activated.':'The order saved in this browser was refunded and cannot be activated.','warning')}
        {emailField(t('原購買信箱','Purchase email'))}
        <div className="buyer-status buyer-status-info">
          <strong>{t('請確認要啟用：','Activate: ')}{typeLabel(detected.device_type)} · {browserLabel(detected.browser_name)}</strong>
          <p>{t('請在這個瀏覽器開啟啟用連結。若郵件開啟其他瀏覽器，請複製連結，再貼到這個瀏覽器網址列。','Open the access link in this browser. If email opens another browser, copy and paste the link into this browser’s address bar.')}</p>
        </div>
        <button className="buyer-primary buyer-blue" type="button" disabled={stageBlocked || state.busy || !email.trim() || claimSeconds > 0} onClick={claim}>{state.busy && lastAction==='activate' ? t('正在確認並申請啟用信…','Checking and requesting access email…') : claimSeconds > 0 ? t('本瀏覽器可再申請：','Retry in this browser: ') + claimClock : t('寄送啟用信','Send access email')}</button>
        {claimSeconds > 0 && <p className="buyer-note">{t('此倒數從本瀏覽器的上次申請開始；其他裝置的寄信間隔及每小時上限仍以系統為準。','This reminder starts from this browser’s last request. The server still enforces shared device and hourly limits.')}</p>}
        {stageBlocked && <div role="alert" className={state.stageWindow === 'denied' ? 'buyer-status buyer-status-error' : 'buyer-status buyer-status-warning'}><p>{stageHelp[0]}</p>
          {state.stageWindow !== 'checking' && <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>void client.checkStageWindow().then(ok=>{if(ok)void client.refreshOrder()})}>{t('重新檢查測試資格','Recheck test invitation')}</button>}
        </div>}
        <p className="buyer-note">{t('已付款不需再買。第二、第三個瀏覽器的啟用信也須與上次申請間隔至少 10 分鐘。未收到請先檢查垃圾郵件。','No second payment. Access-email requests for additional browsers must be at least 10 minutes apart. Check spam first.')}</p>
        <button className="buyer-secondary" type="button" disabled={state.busy} onClick={recheck}>{t('重新驗證完整版授權','Recheck Full Access')}</button>
        <p className="buyer-recheck-help">{t('此瀏覽器曾啟用完整版，但目前顯示免費版時使用。','Use when this browser was activated but now shows Free.')}</p>
        <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>navigate('devices')}>{t('管理裝置名額','Manage device slots')}</button>
      </>}
      {current === 'devices' && <>
        <h3>{t('管理我的裝置','Manage my devices')}</h3>
        {client.canStartFreshStageTest && <div className="buyer-status buyer-status-info">
          <p>{t('僅限 Development：使用新的測試邀請重新走購買流程。只清除本瀏覽器的測試授權與裝置代碼，不釋放舊名額、不影響正式版。','Development only: start a new purchase test using a fresh invitation. Clears only this browser’s test access and device ID; old slots and Production remain unchanged.')}</p>
          <button className="buyer-secondary" type="button" onClick={async()=>{setFreshTestError(false);const ok=await client.startFreshStageTest();if(ok)navigate('purchase');else setFreshTestError(true)}}>{t('開始新的測試購買','Start a fresh purchase test')}</button>
        </div>}
        {freshTestError && <p role="alert">{t('未能開始新測試，請確認新邀請及原訂單。','Could not start a fresh test. Check the invitation and order.')}</p>}
        {state.full ? <>
          <div className="buyer-full-banner">✓ {t('完整版已啟用','Full Access active')}</div>
          {devices ? <div className="buyer-capacity">
            <p>{t('已使用','Used')} <strong>{devices.occupied}/{devices.limit}</strong> · {t('剩餘','Remaining')} {devices.remaining}</p>
            <p>{t('目前瀏覽器代碼','Current browser code')} <code>{devices.browser_code}</code></p>
            {devices.devices ? <>
              <ul className="buyer-device-list" aria-label={t('已登記裝置','Registered devices')}>
                {devices.devices.map((d,index) => <li key={d.browser_code+'-'+index} className={d.current?'buyer-device-current':''}>
                  <div className="buyer-device-heading"><b>{d.nickname || deviceLabel(d)}</b>{d.current && <span className="buyer-current-tag">{t('目前裝置','This device')}</span>}</div>
                  {d.nickname && <p>{deviceLabel(d)}</p>}
                  <p>{t('代碼','Code')} <code>{d.browser_code}</code> · {t('登記','Registered')} {new Date(d.registered_at).toLocaleDateString(isZh?'zh-TW':'en')}</p>
                  {!d.device_type && <small>{d.current?t('目前為瀏覽器辨識結果，尚未儲存。','Browser estimate, not yet saved.'):t('請在該瀏覽器開啟管理頁儲存資訊。','Open management in that browser to save its information.')}</small>}
                </li>)}
              </ul>
              {currentDevice && <>
                {!editingName ? <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>{setNickname(currentDevice.nickname||'');setProfileNotice('');setEditingName(true)}}>{t('編輯目前裝置名稱','Edit this device name')}</button> : <>
                  <label>{t('自訂名稱（選填）','Device name (optional)')}<input maxLength={40} placeholder={t('例如：家用 ASUS 筆電','e.g. Home ASUS laptop')} value={nickname} onChange={e=>setNickname(e.target.value)}/></label>
                  <p>{typeLabel(detected.device_type)} · {browserLabel(detected.browser_name)}</p>
                  <button className="buyer-secondary" type="button" disabled={state.busy} onClick={async()=>{const ok=await client.saveDeviceProfile(nickname);setProfileNotice(ok?t('已儲存裝置資訊。','Device information saved.'):t('暫時無法儲存，請稍後再試。','Could not save. Please try again later.'));if(ok)setEditingName(false)}}>{t('儲存此裝置資訊','Save this device information')}</button>
                  <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>setEditingName(false)}>{t('取消','Cancel')}</button>
                </>}
                {profileNotice && <p role="status" className={'buyer-status ' + (profileNotice === t('已儲存裝置資訊。','Device information saved.') ? 'buyer-status-success' : 'buyer-status-warning')}>{profileNotice}</p>}
              </>}
            </> : <p>{typeLabel(detected.device_type)} · {browserLabel(detected.browser_name)}</p>}
            <p>{devices.release_available?t('目前可移除一個舊裝置。','You can remove one unused device.') : t('下次可移除時間：','Next release available: ')+releaseTime}</p>
          </div> : status('暫時無法取得裝置名額，請重新驗證。','Device information unavailable. Please recheck.','warning')}
          {onClose && <button className="buyer-primary buyer-blue" type="button" onClick={onClose}>{t('開始完整版練習','Start Full Access practice')}</button>}
        </> : <>
          {!state.deviceLimit && status('尚未在此瀏覽器啟用。可透過原購買信箱管理名額。','This browser is not activated. Manage slots using your purchase email.')}
          {!state.deviceLimit && <button className="buyer-primary buyer-blue" type="button" disabled={state.busy} onClick={()=>navigate('activate')}>{t('啟用此瀏覽器','Activate this browser')}</button>}
        </>}
        {(!state.full || devices?.release_available || !devices) &&
          <button className="buyer-secondary" type="button" disabled={state.busy} aria-expanded={releaseOpen} onClick={()=>setReleaseOpen(!releaseOpen)}>{t('移除不再使用的裝置','Remove an unused device')}</button>}
        {releaseOpen && (!state.full || devices?.release_available || !devices) && <div className="buyer-release">
          <p>{t('用原購買信箱取得管理連結，在信中比對裝置名稱、瀏覽器、代碼及登記時間，再選擇要移除的裝置。寄信不會直接移除裝置。','Request a management link using your purchase email. Match the device name, browser, code and registration time before selecting a device. Sending email does not remove a device.')}</p>
          <p>{t('移除後該裝置立即停用，每份授權每 30 天可移除一次。','Removal disables that device immediately; one release per 30 days per license.')}</p>
          {emailField(t('原購買信箱','Purchase email'))}
          <button className="buyer-primary buyer-purple" type="button" disabled={state.busy || !email.trim()} onClick={release}>{t('寄送裝置管理信','Send device management email')}</button>
        </div>}
        {state.deviceLimit && <button className="buyer-secondary" type="button" disabled={state.busy} onClick={()=>{client.dismissDeviceLimit();navigate('activate')}}>{t('已移除舊裝置？重新啟用','Removed an unused device? Activate again')}</button>}
        {lastAction === 'devices' && state.message === 'release_requested' && status('若符合條件，系統會寄出裝置管理信。','If eligible, you will receive a device management email.','info')}
        {lastAction === 'devices' && state.message === 'release_unavailable' && status('暫時無法寄送裝置管理信，請稍後再試。','Device management email is temporarily unavailable. Please try again later.','warning')}
        {lastAction === 'recheck' && state.message === 'unavailable' && status(msg[0],msg[1],messageTone)}
        <button className="buyer-secondary" type="button" disabled={state.busy} onClick={recheck}>{t('重新驗證完整版授權','Recheck Full Access')}</button>
        <p className="buyer-recheck-help">{t('此瀏覽器曾啟用完整版，但目前顯示免費版時使用。','Use when this browser was activated but now shows Free.')}</p>
      </>}
      {rules}
    </>}
  </section>
}
