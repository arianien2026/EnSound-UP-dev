import test, { before, after, beforeEach, afterEach } from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { once } from 'node:events'
import { readFile } from 'node:fs/promises'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { BuyerClient, DEVICE_KEY, PRODUCT, STAGE, consumeClaim, consumeStageInvite, consumeResumeOrder, detectDevice } from '../../.buyer-test/BuyerClient.js'
import { BuyerPanel, submitCheckout } from '../../.buyer-test/BuyerPanel.js'
let child, base, email
let clients=[]
const origin='http://localhost:5173'
const storage=()=>{const map=new Map();return {getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)}}
const localFetch=(url,init={})=>{assert.ok(String(url).startsWith(base+'/'),'External fetch forbidden');return fetch(url,{...init,headers:{...init.headers,Origin:origin}})}
const fixture=async(path,body)=>{const r=await localFetch(base+'/__fixture__/'+path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});assert.equal(r.status,200);return r.json()}
const api=async(path,body)=>localFetch(base+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
function client(store=storage(),fetcher=localFetch){const c=new BuyerClient(base,store,fetcher);clients.push(c);return c}
async function checkout(c){await c.createOrder(email,email);const {token}=await fixture('email');assert.equal((await api('/orders/verify-email',{token})).status,200);await c.refreshOrder();return c.checkout()}
async function paid(c){const data=await checkout(c);assert.equal((await fixture('pay',{fields:data.fields})).ack,'1|OK');return data}
async function claim(c){await c.claimEmail(email);const {token}=await fixture('email');const r=await api('/access/email-links/redeem',{token});assert.equal(r.status,200);const {claim_session}=await r.json();await c.acceptClaim(claim_session);return claim_session}
before(async()=>{
 child=spawn(process.env.ENSOUND_TEST_PYTHON||'python3',['tests/frontend/fixture.py'],{stdio:['ignore','pipe','pipe']})
 let errors='';child.stderr.on('data',v=>{errors+=v.toString()})
 const port=await new Promise((resolve,reject)=>{let output='';const timeout=setTimeout(()=>reject(new Error('Fixture startup timed out: '+errors.slice(-1000))),15000)
 child.once('exit',code=>{clearTimeout(timeout);reject(new Error('Fixture exited '+code+': '+errors.slice(-1000)))})
 child.stdout.on('data',v=>{output+=v.toString();if(output.includes('\n')){clearTimeout(timeout);resolve(JSON.parse(output.split('\n')[0]).port)}})})
 base='http://127.0.0.1:'+port
})
beforeEach(async()=>{({email}=await fixture('reset',{}))})
afterEach(()=>{clients.forEach(c=>c.dispose());clients=[]})
after(async()=>{if(child && child.exitCode === null){const ended=once(child,'exit');child.kill('SIGTERM');await ended}})

test('browser-native fetch keeps its Window receiver during device activation',async()=>{
 const originalFetch=globalThis.fetch
 const requests=[]
 globalThis.fetch=function(url,init){
  assert.equal(this,globalThis,'Native browser fetch requires its global receiver')
  requests.push(new URL(url).pathname)
  const body=String(url).endsWith('/access/devices')
   ? {device_credential:'c'.repeat(43),credential_expires_at:new Date(Date.now()+30*86400000).toISOString()}
   : {status:'active',product_code:PRODUCT,credential_expires_at:new Date(Date.now()+30*86400000).toISOString()}
  return Promise.resolve(new Response(JSON.stringify(body),{status:200,headers:{'Content-Type':'application/json'}}))
 }
 try {
  const c=new BuyerClient(base,storage())
  clients.push(c)
  await c.start('p'.repeat(43))
  assert.deepEqual(requests,['/access/devices','/access/status'])
  assert.equal(c.state.full,true)
 } finally {globalThis.fetch=originalFetch}
})

test('buyer order → verify email → Stage fields → paid → email claim → device → backend FULL; duplicate callback is idempotent',async()=>{
 const c=client();await c.start();assert.equal(c.state.full,false)
 await c.createOrder(email,'different@example.com');assert.equal((await fixture('counts')).orders,0)
 await c.createOrder(email,email);assert.equal(c.state.message,'verify_email');assert.equal(await c.checkout(),null)
 assert.equal(c.state.full,false)
 const {token}=await fixture('email');assert.equal((await api('/orders/verify-email',{token})).status,200)
 await c.refreshOrder();assert.equal(c.state.emailVerified,true)
 const data=await c.checkout();assert.equal(data.checkout_url,STAGE);assert.equal(c.state.full,false)
 await fixture('pay',{fields:data.fields});await fixture('pay',{fields:data.fields});await c.refreshOrder()
 assert.equal(c.state.orderStatus,'paid');assert.equal(c.state.full,false)
 await claim(c);assert.equal(c.state.full,true);assert.equal((await fixture('counts')).entitlements,1)
})
test('overlapping buyer clicks submit one order', async () => {
  const requests = [];
  const c = client(storage(), (url, init) => {
    requests.push(new URL(url).pathname);
    return localFetch(url, init);
  });
  await Promise.all([c.createOrder(email, email), c.createOrder(email, email)]);
  assert.equal(requests.filter(path => path === '/orders').length, 1);
  assert.equal((await fixture('counts')).orders, 1);
})

test('overlapping checkout clicks return only one Stage form', async () => {
  const requests = [];
  const c = client(storage(), (url, init) => {
    requests.push(new URL(url).pathname);
    return localFetch(url, init);
  });
  await c.createOrder(email, email);
  const {token} = await fixture('email');
  assert.equal((await api('/orders/verify-email', {token})).status, 200);
  await c.refreshOrder();
  const results = await Promise.all([c.checkout(), c.checkout()]);
  assert.equal(requests.filter(path => path.endsWith('/checkout')).length, 1);
  assert.equal(results.filter(Boolean).length, 1);
})

test('payment pending, failed result, and SimulatePaid notifications keep FREE',async()=>{
 const c=client();const data=await checkout(c);assert.equal(c.state.full,false)
 await fixture('pay',{fields:data.fields,changes:{RtnCode:'10300066'}})
 await fixture('pay',{fields:data.fields,changes:{SimulatePaid:'1'}})
 await c.refreshOrder();await c.revalidate();assert.equal(c.state.orderStatus,'pending');assert.equal(c.state.full,false)
 assert.equal((await fixture('counts')).entitlements,0)
})
test('invalid or expired claim session never unlocks; no persisted FULL flags are trusted',async()=>{
 const store=storage();store.setItem('ensound-full','true');store.setItem('accessLevel','full')
 const c=client(store);await c.start();assert.equal(c.state.full,false)
 await c.acceptClaim('x'.repeat(43));assert.equal(c.state.message,'link_expired');assert.equal(c.state.full,false)
})
test('reload checks backend; invalid device credential cannot authorize',async()=>{
 const store=storage(),c=client(store);await paid(c);await claim(c);assert.equal(c.state.full,true)
 let checks=0;const next=client(store,(url,init)=>{if(url.endsWith('/access/status'))checks++;return localFetch(url,init)})
 assert.equal(next.state.full,false);await next.start();assert.equal(checks,1);assert.equal(next.state.full,true);assert.equal(next.state.message,'active')
 const d=JSON.parse(store.getItem(DEVICE_KEY));d.credential='z'.repeat(43);store.setItem(DEVICE_KEY,JSON.stringify(d))
 await next.revalidate();assert.equal(next.state.full,false);assert.equal(store.getItem(DEVICE_KEY),null)
})
test('refund pending immediately blocks access; confirmed refund revokes device authorization and reload',async()=>{
 const store=storage(),c=client(store);await paid(c);await claim(c)
 await fixture('state',{refund:'refund_pending'});await c.revalidate();assert.equal(c.state.full,false)
 await fixture('state',{refund:'refunded'});await c.revalidate();assert.equal(c.state.full,false)
 const next=client(store);await next.start();assert.equal(next.state.full,false)
})
test('expired credential and offline validation remain FREE; a future local expiry cannot override backend expiry',async()=>{
 const store=storage(),c=client(store);await paid(c);await claim(c)
 await fixture('state',{expire_device:true});await c.revalidate();assert.equal(c.state.full,false)
 const offline=client(store,async()=>{throw new Error('offline')});await offline.start();assert.equal(offline.state.full,false)
 const d={deviceId:crypto.randomUUID(),credential:'z'.repeat(43),expiresAt:'2000-01-01T00:00:00Z'}
 store.setItem(DEVICE_KEY,JSON.stringify(d));const expired=client(store);await expired.start();assert.equal(expired.state.full,false)
})
test('three separate browser devices activate; fourth is rejected through the real API',async()=>{
 const first=client();await paid(first)
 for(let i=0;i<4;i++){
  await fixture('state',{advance_claim:i+1});const c=i===0?first:client();await claim(c)
  assert.equal(c.state.full,i<3);if(i===3)assert.equal(c.state.message,'device_limit')
 }
 assert.equal((await fixture('counts')).devices,3)
})
test('late successful status response cannot restore access after a newer denial',async()=>{
 const store=storage(),seed=client(store);await paid(seed);await claim(seed)
 let resolveFirst;let n=0
 const c=client(store,async()=>{n++;if(n===1)return new Promise(r=>{resolveFirst=r});return new Response('{}',{status:401})})
 const first=c.revalidate();await c.revalidate();resolveFirst(new Response(JSON.stringify({status:'active',product_code:PRODUCT,credential_expires_at:new Date(Date.now()+10000).toISOString()})))
 await first;assert.equal(c.state.full,false)
})
test('claim proof is removed from the URL before requests; payment query or flags never grant access',async()=>{
 const proof='a'.repeat(43), calls=[]
 assert.equal(consumeClaim({hash:'#access_claim='+proof,pathname:'/EnSound-UP-dev/',search:'?paid=1'}, {replaceState:(...args)=>calls.push(args)}),proof)
 assert.equal(calls[0][2],'/EnSound-UP-dev/?paid=1')
 assert.ok(!JSON.stringify(calls).includes(proof));assert.equal(consumeClaim({hash:'#paid=true',pathname:'/',search:''},{replaceState(){}}),null)
 const c=client();await c.start();assert.equal(c.state.full,false)
})
test('checkout uses a POST form only to Stage, escapes values as DOM data, and never sends secrets',()=>{
 const submitted=[];const inputs=[]
 const form={appendChild:v=>inputs.push(v),submit(){submitted.push(this.action)},remove(){},hidden:false}
 const doc={createElement:tag=>tag==='form'?form:{},body:{appendChild(){}}}
 submitCheckout({checkout_url:STAGE,fields:{MerchantTradeNo:'synthetic',ItemName:'<img onerror=bad>'}},doc)
 assert.equal(form.method,'POST');assert.equal(form.target,'_self');assert.equal(form.rel,'noopener noreferrer');assert.equal(submitted[0],STAGE)
 assert.equal(inputs[1].value,'<img onerror=bad>')
 assert.throws(()=>submitCheckout({checkout_url:'https://other.invalid',fields:{}},doc))
})
test('buyer UI separates purchase, activation and management in the selected language without manual FULL control',()=>{
 const c=client();const zh=renderToStaticMarkup(React.createElement(BuyerPanel,{client:c,isZh:true}))
 const en=renderToStaticMarkup(React.createElement(BuyerPanel,{client:c,isZh:false}))
 assert.match(zh,/第一次購買/);assert.match(zh,/我已付費，需啟用完整版/);assert.match(zh,/管理我的裝置/);assert.match(zh,/role="status"/)
 assert.match(en,/First-time purchase/);assert.match(en,/Already paid\? Activate Full Access/);assert.match(en,/Manage my devices/)
 assert.doesNotMatch(zh,/Confirm email|First-time purchase|setAccessLevel|type="email"/)
 assert.doesNotMatch(en,/第一次購買|setAccessLevel|type="email"/)
})
test('frozen learning modules stay outside the buyer integration and release preview cannot authorize',async()=>{
 const source=await readFile('src/App.tsx','utf8')
 assert.match(source,/const isFull = buyer\.full/)
 assert.doesNotMatch(source,/UI_PREVIEW|setAccessLevel|DevAccessSwitch/)
})

test('a failed online check with an otherwise valid stored credential cannot retain FULL',async()=>{
 const store=storage(),c=client(store);await paid(c);await claim(c);assert.equal(c.state.full,true)
 const offline=client(store,async()=>{throw new Error('network unavailable')});await offline.revalidate()
 assert.equal(offline.state.full,false);assert.equal(offline.state.message,'unavailable')
})
test('credential expiry demotes an already active client without reload',async()=>{
 const store=storage(),seed=client(store);await paid(seed);await claim(seed)
 const c=client(store,async()=>new Response(JSON.stringify({status:'active',product_code:PRODUCT,credential_expires_at:new Date(Date.now()+40).toISOString()})))
 await c.revalidate();assert.equal(c.state.full,true)
 await new Promise(r=>setTimeout(r,80));assert.equal(c.state.full,false);assert.equal(c.state.message,'expired')
})

test('returning from checkout restores the pending order but never restores FULL from its paid state',async()=>{
 const store=storage(),first=client(store);await paid(first)
 const returned=client(store);assert.ok(returned.state.orderId);assert.equal(returned.state.full,false)
 await returned.start();assert.equal(returned.state.orderStatus,'paid');assert.equal(returned.state.full,false)
 await claim(returned);assert.equal(returned.state.full,true);assert.equal(returned.state.orderId,null)
 const later=client(store);assert.equal(later.state.orderId,null);await later.start();assert.equal(later.state.full,true)
})

test('separate tabs and a lost order response reuse one server purchase key', async () => {
  const shared = storage();
  const calls = [];
  const dropResponse = async (url, init) => {
    const response = await localFetch(url, init);
    calls.push(JSON.parse(init.body).idempotency_key);
    assert.equal(response.status, 201);
    throw new Error('Synthetic response timeout after commit');
  };
  const first = client(shared, dropResponse);
  await first.createOrder(email, email);
  assert.equal(first.state.message, 'unavailable');
  const fetchRetry = (url, init) => {
    calls.push(JSON.parse(init.body).idempotency_key);
    return localFetch(url, init);
  };
  const tabA = client(shared, fetchRetry);
  const tabB = client(shared, fetchRetry);
  await Promise.all([tabA.createOrder(email, email), tabB.createOrder(email, email)]);
  assert.equal(new Set(calls).size, 1);
  assert.equal((await fixture('counts')).orders, 1);
  assert.ok(tabA.state.orderId);
  assert.equal(tabA.state.orderId, tabB.state.orderId);
})

test('production buyer permits only the explicitly selected provider endpoint', async () => {
  const { PRODUCTION } = await import('../../.buyer-test/BuyerClient.js');
  const f = () => Promise.resolve(new Response(JSON.stringify({
    checkout_url: STAGE, fields: {MerchantTradeNo:'synthetic',CheckMacValue:'synthetic'},
  }), {status:200}));
  assert.throws(() => new BuyerClient('https://ensound-up-dev.onrender.com',storage(),f,undefined,undefined,'production'));
  const c = new BuyerClient('https://synthetic-api.example.test',storage(),f,undefined,undefined,'production');
  clients.push(c);
  c.state.orderId = 'a1b2c3d4-e5f6-4789-8234-567890abcdef';
  assert.equal(await c.checkout(),null);
  assert.throws(() => submitCheckout({checkout_url:STAGE,fields:{}}, {}, 'production'));
  assert.throws(() => submitCheckout({checkout_url:PRODUCTION,fields:{}}, {}, 'stage'));
})

test('a stale rejection in another tab cannot erase a rotated device credential', async () => {
 const store = storage(), first = client(store)
 await paid(first); await claim(first)
 let release
 const stale = client(store, (url, init) => {
   if (release) return localFetch(url, init)
   return new Promise(resolve => { release = () => resolve(localFetch(url, init)) })
 })
 const checking = stale.revalidate()
 await fixture('state', {advance_claim: 1})
 // Advance the browser clock alongside the fixture's server cooldown.
 const next = new BuyerClient(base,store,localFetch,()=>Date.now()+600001);clients.push(next)
 await claim(next)
 const rotated = store.getItem(DEVICE_KEY)
 release()
 await checking
 assert.ok(store.getItem(DEVICE_KEY) === rotated, "rotated device credential was lost")
 const reopened = client(store)
 await reopened.start()
 assert.equal(reopened.state.full, true)
 assert.equal((await fixture('counts')).devices, 1)
})

test('a transient status failure preserves the credential and recheck restores access', async () => {
 const store = storage(), first = client(store)
 await paid(first); await claim(first)
 const saved = store.getItem(DEVICE_KEY)
 let transient = true
 const reopened = client(store, (url, init) => {
   if (transient && url.endsWith('/access/status')) throw new TypeError('network unavailable')
   return localFetch(url, init)
 })
 await reopened.start()
 assert.equal(reopened.state.full, false)
 assert.equal(store.getItem(DEVICE_KEY), saved)
 transient = false
 await reopened.revalidate()
 assert.equal(reopened.state.full, true)
 const separate = client()
 await separate.start()
 assert.equal(separate.state.full, false)
})

test('manual recheck explains missing credentials and a pending order cannot overwrite it', async () => {
 const c = client()
 await c.createOrder(email, email)
 await c.revalidate(true)
 assert.equal(c.state.message, 'device_missing')
 await c.revalidate()
 await c.refreshOrder()
 assert.equal(c.state.message, 'device_missing')
 assert.equal(c.state.full, false)
})

test('device management requests only the release email and acknowledges generically', async () => {
 const requests = []
 const c = client(storage(), async (url, options) => {
  requests.push([String(url), options.method, JSON.parse(options.body)])
  return new Response('{}', {status: 202})
 })
 assert.equal(c.state.deviceManagement, null)
 const panel = renderToStaticMarkup(React.createElement(BuyerPanel, {client: c,isZh:false}))
 assert.match(panel, /Manage my devices/)
 assert.match(panel, /one release per 30 days/)
 await c.requestDeviceReleaseEmail('  synthetic@example.com  ')
 assert.deepEqual(requests, [[base + '/access/device-release/email-links', 'POST', {email: 'synthetic@example.com'}]])
 assert.equal(c.state.message, 'release_requested')
 assert.equal(c.state.full, false)
 assert.equal(c.state.busy, false)
})

test('verified device panel renders backend counts and hides them without access', async () => {
 const c = client()
 await paid(c)
 await claim(c)
 assert.equal(c.state.full, true)
 assert.deepEqual([c.state.deviceManagement.occupied, c.state.deviceManagement.limit, c.state.deviceManagement.remaining], [1, 3, 2])
 let panel = renderToStaticMarkup(React.createElement(BuyerPanel, {client: c,isZh:false}))
 assert.match(panel, /Used <strong>1\/3<\/strong>/)
 assert.match(panel, /Remaining 2/)
 assert.match(panel, /Current browser code/)
 c.suspend()
 panel = renderToStaticMarkup(React.createElement(BuyerPanel, {client: c,isZh:false}))
 assert.doesNotMatch(panel, /Used <strong>1\/3<\/strong>/)
})

test('launch quote validates price, currency, slot count, and availability',async()=>{
 const end=new Date(Date.now()+60000).toISOString()
 const c=client(storage(),()=>Promise.resolve(new Response(JSON.stringify(quote),{status:200})))
 let quote={amount:88,currency:'TWD',first10_remaining:10,ends_at:end}
 assert.deepEqual(await c.priceQuote(),quote)
 quote={...quote,amount:99,first10_remaining:0}
 assert.equal((await c.priceQuote()).amount,99)
 quote={...quote,amount:199,first10_remaining:null,ends_at:null}
 assert.equal((await c.priceQuote()).amount,199)
 quote={...quote,amount:88}
 assert.equal(await c.priceQuote(),null)
 quote={amount:88,currency:'USD',first10_remaining:10,ends_at:end}
 assert.equal(await c.priceQuote(),null)
})
test('existing order amount survives browser reopening and is checked before payment',async()=>{
 const store=storage(), original=client(store)
 await original.createOrder(email,email)
 const reopened=client(store)
 await reopened.refreshOrder()
 assert.equal(reopened.state.amount,original.state.amount)
 const {token}=await fixture('email')
 assert.equal((await api('/orders/verify-email',{token})).status,200)
 await reopened.refreshOrder()
 assert.equal((await reopened.checkout()).fields.TotalAmount,String(original.state.amount))
 const mismatch=client(store,async(url,init)=>{
  const r=await localFetch(url,init)
  if(!String(url).endsWith('/checkout')) return r
  const result=await r.json()
  result.fields.TotalAmount='88'
  return new Response(JSON.stringify(result),{status:r.status})
 })
 await mismatch.refreshOrder()
 assert.equal(await mismatch.checkout(),null)
})

test('near-expiry renewal persists server expiry and stale local expiry never blocks backend recovery', async()=>{
 const store=storage(), now=Date.now(), id=crypto.randomUUID(), secret='a'.repeat(43)
 const old=new Date(now-1000).toISOString(), near=new Date(now+86400000).toISOString(), renewed=new Date(now+30*86400000).toISOString()
 store.setItem(DEVICE_KEY,JSON.stringify({deviceId:id,credential:secret,expiresAt:old}))
 const paths=[]
 const response=expiry=>new Response(JSON.stringify({status:'active',product_code:PRODUCT,credential_expires_at:expiry}),{status:200})
 const c=client(store,async(url,init)=>{
  paths.push(new URL(url).pathname);assert.equal(init.headers.Authorization,'Bearer '+secret)
  assert.equal(init.headers['X-Device-Id'],id)
  if(url.endsWith('/renew')){assert.equal(init.method,'POST');return response(renewed)}
  return response(near)
 })
 await c.revalidate();assert.equal(c.state.full,true);assert.deepEqual(paths,['/access/status','/access/renew'])
 assert.deepEqual(JSON.parse(store.getItem(DEVICE_KEY)),{deviceId:id,credential:secret,expiresAt:renewed})
 const next=client(store,async()=>response(renewed));await next.start();assert.equal(next.state.full,true)
})
test('renewal refusal after valid status fails closed; temporary renewal failure preserves current verified access',async()=>{
 const now=Date.now(), expiry=new Date(now+86400000).toISOString(), id=crypto.randomUUID()
 const payload=JSON.stringify({status:'active',product_code:PRODUCT,credential_expires_at:expiry})
 for(const status of [401,403,503]){
  const store=storage();store.setItem(DEVICE_KEY,JSON.stringify({deviceId:id,credential:'a'.repeat(43),expiresAt:expiry}))
  const c=client(store,async(url)=>url.endsWith('/renew')?new Response('{}',{status}):new Response(payload,{status:200}))
  await c.revalidate();assert.equal(c.state.full,status===503);assert.equal(!!store.getItem(DEVICE_KEY),status===503)
 }
})

test('device identification distinguishes desktop and iPad desktop-mode without collecting raw UA', () => {
 const samples = [
  [{userAgent:'Mozilla/5.0 (Windows NT 10.0) Chrome/130.0 Safari/537.36',platform:'Win32',maxTouchPoints:0},'windows','chrome'],
  [{userAgent:'Mozilla/5.0 (Windows NT 10.0) Chrome/130.0 Safari/537.36 Edg/130.0',platform:'Win32',maxTouchPoints:1},'windows','edge'],
  [{userAgent:'Mozilla/5.0 (Linux; Android 13) Chrome/130.0 Mobile Safari/537.36',platform:'Linux arm',maxTouchPoints:5},'android','chrome'],
  [{userAgent:'Mozilla/5.0 (iPhone) Version/18.0 Mobile Safari/604.1',platform:'iPhone',maxTouchPoints:5},'iphone','safari'],
  [{userAgent:'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18.0 Safari/605.1.15',platform:'MacIntel',maxTouchPoints:5},'ipad','safari'],
  [{userAgent:'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18.0 Safari/605.1.15',platform:'MacIntel',maxTouchPoints:0},'mac','safari'],
 ]
 for(const [nav,device_type,browser_name] of samples) assert.deepEqual(detectDevice(nav),{device_type,browser_name})
})
test('three browser records can be named independently; UI only shows an authorized list', async () => {
 const one=client(), two=client(), three=client()
 await paid(one); await fixture('state',{advance_claim:1}); await claim(one); await fixture('state',{advance_claim:2}); await claim(two); await fixture('state',{advance_claim:3}); await claim(three)
 await fixture('state',{profile_test:true})
 assert.equal(await one.saveDeviceProfile('Home ASUS'), true)
 assert.equal(await two.saveDeviceProfile('Android phone'), true)
 assert.equal(await three.saveDeviceProfile('iPad'), true)
 await one.revalidate()
 const records=one.state.deviceManagement.devices
 assert.equal(records.length,3);assert.equal(records.filter(d=>d.current).length,1)
 assert.equal(records.find(d=>d.current).nickname,'Home ASUS')
 assert.ok(records.some(d=>d.nickname==='iPad') && records.some(d=>d.nickname==='Android phone'))
 const panel=renderToStaticMarkup(React.createElement(BuyerPanel,{client:one,isZh:false}))
 assert.match(panel,/Home ASUS/);assert.match(panel,/Registered devices/);assert.match(panel,/This device/)
 one.suspend()
 assert.doesNotMatch(renderToStaticMarkup(React.createElement(BuyerPanel,{client:one,isZh:false})),/Home ASUS/)
})

test('private Stage invitation removed from address, sent only for Stage mail requests', async () => {
 const invitation = 'a'.repeat(64), session = storage(), calls = []
 const fakeLocation = {hash:'#stage_test='+invitation, pathname:'/EnSound-UP-dev/', search:''}
 consumeStageInvite(fakeLocation, {replaceState:(...args)=>calls.push(args)}, session)
 assert.ok(!JSON.stringify(calls).includes(invitation))
 assert.equal(calls[0][2],'/EnSound-UP-dev/')
 const originalWindow = globalThis.window
 globalThis.window = {sessionStorage:session}
 try {
   const seen = []
   const stub = async (url, init) => {seen.push({url,headers:init.headers});return new Response(JSON.stringify({message:'ok'}),{status:202})}
   const stage = new BuyerClient(base,storage(),stub)
   await stage.claimEmail(email); await stage.requestDeviceReleaseEmail(email); await stage.priceQuote()
   assert.equal(seen[0].headers.Authorization,'Bearer '+invitation)
   assert.equal(seen[1].headers.Authorization,'Bearer '+invitation)
   assert.equal(seen[2].headers.Authorization,undefined)
   const prod = new BuyerClient('https://ensound-up-payment-prod.onrender.com',storage(),stub,undefined,undefined,'production')
   await prod.claimEmail(email)
   assert.equal(seen[3].headers.Authorization,undefined)
 } finally { if(originalWindow===undefined) delete globalThis.window; else globalThis.window=originalWindow }
})

test('issued checkout cannot be resubmitted after reload or repeated click',async()=>{
 const store=storage(), first=client(store)
 const form=await checkout(first)
 assert.ok(form); assert.equal(first.state.checkoutIssued,true)
 assert.equal(await first.checkout(),null)
 const reopened=client(store);await reopened.start()
 assert.equal(reopened.state.checkoutIssued,true)
 assert.equal(await reopened.checkout(),null)
 assert.equal(reopened.state.full,false)
 const html=renderToStaticMarkup(React.createElement(BuyerPanel,{client:reopened,isZh:true}))
 assert.match(html,/請勿再次付款/)
 assert.doesNotMatch(html,/前往綠界測試付款/)
})


test('hosted Stage invitation missing: preflight blocks repeated purchases and leaves old local order intact', async () => {
 const store=storage(), old=crypto.randomUUID(), requests=[]
 store.setItem('ensound-dev-pending-order-v1',old)
 const c = new BuyerClient('https://ensound-up-dev.onrender.com',store,async(url,init)=>{
   const path=new URL(url).pathname; requests.push([path,init.method])
   assert.equal(path,'/stage-test/status'); return new Response('{}',{status:403})
 })
 clients.push(c)
 await c.start()
 assert.equal(c.state.stageWindow,'denied');assert.equal(c.state.orderId,null)
 await Promise.all([c.createOrder(email,email),c.createOrder(email,email),c.createOrder(email,email)])
 assert.ok(requests.every(([path,method])=>path==='/stage-test/status' && method==='GET'))
 assert.equal(store.getItem('ensound-dev-pending-order-v1'),old)
 assert.equal(c.state.full,false)
})

test('valid Stage invite recovers only its scoped order, keeps old pointer and never repeats POST after lost response', async () => {
 const store=storage(), old=crypto.randomUUID(), scoped=crypto.randomUUID(), session=storage()
 store.setItem('ensound-dev-pending-order-v1',old)
 const invite='a'.repeat(64), requests=[];let established=false
 consumeStageInvite({hash:'#stage_test='+invite,pathname:'/EnSound-UP-dev/',search:''},{replaceState(){}},session)
 const previous=globalThis.window;globalThis.window={sessionStorage:session}
 try{
   const fetcher=async(url,init)=>{
     const path=new URL(url).pathname;requests.push([path,init.method])
     if(path==='/stage-test/status'){
       assert.equal(init.headers.Authorization,'Bearer '+invite)
       return Response.json({status:'ready',order_id:established?scoped:null})
     }
     if(path==='/orders'){
       assert.equal(init.headers.Authorization,'Bearer '+invite)
       established=true;throw new Error('synthetic lost response')
     }
     assert.equal(path,'/orders/'+scoped+'/status')
     return Response.json({status:'pending',email_verified:false,checkout_issued:false,amount:199,currency:'TWD'})
   }
   const c=new BuyerClient('https://ensound-up-dev.onrender.com',store,fetcher);clients.push(c)
   await c.start();assert.equal(c.state.orderId,null);assert.equal(c.state.stageWindow,'ready')
   await c.createOrder(email,email);assert.equal(c.state.message,'unavailable')
   await c.createOrder(email,email);assert.equal(c.state.orderId,scoped)
   assert.equal(c.state.orderCheck,'ready');assert.equal(c.state.emailVerified,false)
   assert.equal(requests.filter(([path,method])=>path==='/orders'&&method==='POST').length,1)
   const reopened=new BuyerClient('https://ensound-up-dev.onrender.com',store,fetcher);clients.push(reopened)
   await reopened.start();assert.equal(reopened.state.orderId,scoped)
   assert.equal(store.getItem('ensound-dev-pending-order-v1'),old)
 }finally{if(previous===undefined)delete globalThis.window;else globalThis.window=previous}
})

test('saved order denied or temporarily unavailable never shows email-sent or payment buttons', async () => {
 const store=storage(), id=crypto.randomUUID()
 store.setItem('ensound-dev-pending-order-v1',id)
 for(const code of [403,503]){
   const c=client(store,async()=>new Response('{}',{status:code}))
   await c.start();assert.equal(c.state.orderId,id)
   assert.equal(c.state.emailVerified,false);assert.equal(await c.checkout(),null)
   const html=renderToStaticMarkup(React.createElement(BuyerPanel,{client:c,isZh:true}))
   assert.match(html,/重新確認原訂單/)
   assert.doesNotMatch(html,/請查收驗證信|前往綠界測試付款|建立訂單並寄驗證信/)
 }
})

test('hosted Stage payment return in a fresh tab recovers the scoped paid order and requests activation once', async()=>{
 const shared=storage(), original=storage(), fresh=storage(), invitation='b'.repeat(64), id=crypto.randomUUID(), requests=[]
 const now=Date.now()
 consumeStageInvite({hash:'#stage_test='+invitation,pathname:'/EnSound-UP-dev/',search:''},{replaceState(){}},original,shared,now)
 assert.equal(fresh.getItem('ensound-stage-buyer-invite-v1'),null)
 const previous=globalThis.window;globalThis.window={sessionStorage:fresh,localStorage:shared}
 try{
  const c=new BuyerClient('https://ensound-up-dev.onrender.com',shared,async(url,init)=>{
   const path=new URL(url).pathname;requests.push([path,init.method,init.headers.Authorization])
   if(path==='/stage-test/status'){assert.equal(init.headers.Authorization,'Bearer '+invitation);return Response.json({status:'ready',order_id:id})}
   if(path==='/orders/'+id+'/status')return Response.json({status:'paid',email_verified:true,checkout_issued:true,amount:199,currency:'TWD'})
   if(path==='/access/email-links'){assert.equal(init.headers.Authorization,'Bearer '+invitation);return Response.json({message:'ok'},{status:202})}
   assert.fail('Unexpected request: '+path)
  },()=>now+1000);clients.push(c)
  await c.start();assert.equal(c.state.orderStatus,'paid');assert.equal(c.state.full,false)
  const html=renderToStaticMarkup(React.createElement(BuyerPanel,{client:c,isZh:true}))
  assert.match(html,/付款成功！只差最後一步/);assert.doesNotMatch(html,/前往綠界測試付款/)
  await c.claimEmail(email);assert.equal(c.state.message,'claim_sent')
  assert.equal(requests.filter(([p,m])=>p==='/access/email-links'&&m==='POST').length,1)
  assert.equal(requests.filter(([p,m])=>p==='/orders'&&m==='POST').length,0)
  assert.equal(c.state.full,false)
 }finally{if(previous===undefined)delete globalThis.window;else globalThis.window=previous}
})

test('expired Stage tab handoff cannot trigger mail, and a denied activation never says purchase denied', async()=>{
 const shared=storage(), now=Date.now(), invite='c'.repeat(64)
 consumeStageInvite({hash:'#stage_test='+invite,pathname:'/EnSound-UP-dev/',search:''},{replaceState(){}},storage(),shared,now)
 const prev=globalThis.window;globalThis.window={sessionStorage:storage(),localStorage:shared}
 try{
  const calls=[]
  const c=new BuyerClient('https://ensound-up-dev.onrender.com',shared,async(url,init)=>{
   calls.push([new URL(url).pathname,init.method]);assert.equal(init.headers.Authorization,undefined);return new Response('{}',{status:403})
  },()=>now+3600001);clients.push(c)
  await c.start();await c.claimEmail(email)
  assert.equal(c.state.message,'claim_invite_unavailable')
  assert.ok(calls.every(([p,m])=>p==='/stage-test/status'&&m==='GET'))
  assert.equal(shared.getItem('ensound-dev-stage-handoff-v1'),null)
  const prod=new BuyerClient('https://ensound-up-payment-prod.onrender.com',shared,async(url,init)=>{
    assert.equal(init.headers.Authorization,undefined);return new Response('{}',{status:403})
  },undefined,undefined,'production');clients.push(prod)
  await prod.claimEmail(email);assert.equal(prod.state.message,'claim_denied')
 }finally{if(prev===undefined)delete globalThis.window;else globalThis.window=prev}
})

test('Production never reads a valid Development handoff or sends its invitation',async()=>{
 const shared=storage(), invite='d'.repeat(64)
 consumeStageInvite({hash:'#stage_test='+invite,pathname:'/EnSound-UP-dev/',search:''},{replaceState(){}},storage(),shared)
 const prev=globalThis.window;globalThis.window={sessionStorage:storage(),localStorage:shared}
 try{
  const c=new BuyerClient('https://ensound-up-payment-prod.onrender.com',shared,async(url,init)=>{
   assert.equal(init.headers.Authorization,undefined);assert.equal(new URL(url).pathname,'/access/email-links');return Response.json({message:'ok'},{status:202})
  },undefined,undefined,'production');clients.push(c)
  await c.claimEmail(email);assert.equal(c.state.message,'claim_sent')
 }finally{if(prev===undefined)delete globalThis.window;else globalThis.window=prev}
})

test('verification in fresh tab resumes exactly the verified order; no automatic writes or access grant', async()=>{
 const a=client();await a.createOrder(email,email)
 const {token}=await fixture('email')
 const reply=await api('/orders/verify-email',{token});assert.equal(reply.status,200)
 const {order_id:id}=await reply.json();assert.equal(id,a.state.orderId)
 let cleaned;assert.equal(consumeResumeOrder({hash:'#resume_order='+id,pathname:'/',search:''},{replaceState(_s,_t,u){cleaned=u}}),id)
 assert.equal(cleaned,'/')
 const fresh=storage(), b=client(fresh)
 await b.start(null,id)
 assert.equal(b.state.orderId,id);assert.equal(b.state.emailVerified,true);assert.equal(b.state.full,false)
 assert.equal(fresh.getItem('ensound-dev-pending-order-v1'),id)
 assert.equal((await fixture('counts')).orders,1)
 const html=renderToStaticMarkup(React.createElement(BuyerPanel,{client:b,isZh:true}))
 assert.match(html,/buyer-status-success/);assert.match(html,/前往綠界測試付款/);assert.doesNotMatch(html,/建立訂單並寄驗證信/)
})

test('mismatched Stage resume cannot read either order or initiate payment',async()=>{
 const c=new BuyerClient('https://ensound-up-dev.onrender.com',storage(),async(url,init)=>{
   assert.equal(new URL(url).pathname,'/stage-test/status');assert.equal(init.method,'GET')
   return Response.json({status:'ready',order_id:crypto.randomUUID()})
 });clients.push(c)
 await c.start(null,crypto.randomUUID());assert.equal(c.state.stageWindow,'denied')
 assert.equal(c.state.orderId,null);assert.equal(await c.checkout(),null);assert.equal(c.state.full,false)
})

test('buyer home uses independent step labels and explains rechecking without mixing button colors',()=>{
 const c=client()
 const html=renderToStaticMarkup(React.createElement(BuyerPanel,{client:c,isZh:true}))
 assert.match(html,/buyer-step-label">1\. 先購買<\/p><button class="buyer-choice buyer-purple"/)
 assert.match(html,/buyer-step-label">2\. 再啟用<\/p><button class="buyer-choice buyer-blue"/)
 assert.match(html,/重新驗證完整版授權/);assert.match(html,/此瀏覽器曾啟用完整版，但目前顯示免費版時使用/)
})

test('claim reminder is local, generic, persisted and expires without contacting server',async()=>{
 const shared=storage();let now=Date.now(),posts=0
 const fetcher=async(url,init)=>{ assert.equal(new URL(url).pathname,'/access/email-links');assert.equal(init.method,'POST');posts++;return Response.json({message:'ok'},{status:202}) }
 const make=()=>{const c=new BuyerClient(base,shared,fetcher,()=>now);clients.push(c);return c}
 const a=make();await a.claimEmail(email);assert.equal(posts,1)
 assert.equal(await a.claimRetryUntil(email),now+600000)
 const b=make();await b.claimEmail(email);assert.equal(b.state.message,'claim_wait_local');assert.equal(posts,1)
 assert.equal(await b.claimRetryUntil('other@example.com'),0)
 const prod=new BuyerClient('https://ensound-up-payment-prod.onrender.com',shared,fetcher,()=>now,undefined,'production');clients.push(prod)
 assert.equal(await prod.claimRetryUntil(email),0)
 now+=600000;assert.equal(await b.claimRetryUntil(email),0)
 await b.claimEmail(email);assert.equal(posts,2)
})

test('fresh scoped Stage test clears only local dev keys, refuses occupied scope or Production',async()=>{
 const shared=storage(),invite='e'.repeat(64),now=Date.now(),requests=[]
 consumeStageInvite({hash:'#stage_test='+invite,pathname:'/EnSound-UP-dev/',search:''},{replaceState(){}},storage(),shared,now)
 const previous=globalThis.window;globalThis.window={sessionStorage:storage(),localStorage:shared}
 try{
  const devKeys=[DEVICE_KEY,'ensound-dev-device-id-v1','ensound-device-limit-v1','ensound-dev-pending-order-v1']
  for(const key of devKeys){shared.setItem(key,key===devKeys[2]?JSON.stringify({rejected:true}):'old');shared.setItem('production:'+key,'keep')}
  let scope=null
  const c=new BuyerClient('https://ensound-up-dev.onrender.com',shared,async(url,init)=>{
   requests.push([new URL(url).pathname,init.method]);assert.equal(init.headers.Authorization,'Bearer '+invite)
   return Response.json({status:'ready',order_id:scope})
  },()=>now);clients.push(c)
  await c.start();assert.equal(c.canStartFreshStageTest,true)
  scope=crypto.randomUUID();assert.equal(await c.startFreshStageTest(),false);assert.equal(shared.getItem(DEVICE_KEY),'old')
  scope=null;await c.checkStageWindow();assert.equal(await c.startFreshStageTest(),true)
  for(const key of devKeys){assert.equal(shared.getItem(key),null);assert.equal(shared.getItem('production:'+key),'keep')}
  assert.equal(c.state.full,false);assert.equal(c.state.deviceLimit,null)
  assert.ok(requests.every(([p,m])=>p==='/stage-test/status'&&m==='GET'))
  const prod=new BuyerClient('https://ensound-up-payment-prod.onrender.com',shared,async()=>assert.fail('no requests'),()=>now,undefined,'production');clients.push(prod)
  assert.equal(await prod.startFreshStageTest(),false)
 }finally{if(previous===undefined)delete globalThis.window;else globalThis.window=previous}
})

test('cold price quote is single-flight, GET-only, and permits retry after failure',async()=>{
 let count=0, finish
 const c=client(storage(),(url,init)=>{
  assert.equal(new URL(url).pathname,'/pricing')
  assert.equal(init.method,'GET')
  assert.equal(init.body,undefined)
  count++
  return new Promise(resolve=>{finish=resolve})
 })
 const first=c.priceQuote(), second=c.priceQuote()
 assert.equal(first,second)
 assert.equal(count,1)
 finish(new Response('unavailable',{status:503}))
 assert.equal(await first,null)
 const retry=c.priceQuote()
 assert.equal(count,2)
 finish(new Response(JSON.stringify({amount:199,currency:'TWD',first10_remaining:null,ends_at:null}),{status:200}))
 assert.equal((await retry).amount,199)
})
