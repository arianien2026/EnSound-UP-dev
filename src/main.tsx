import './payment/bootstrap'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import posthog from 'posthog-js'
import App from './App'
import './App.css'

const production = import.meta.env.MODE === 'production-site'
if (production && import.meta.env.VITE_POSTHOG_PROJECT_TOKEN) {
  posthog.init(import.meta.env.VITE_POSTHOG_PROJECT_TOKEN, {
    api_host: import.meta.env.VITE_POSTHOG_HOST,
    autocapture: false,
    capture_pageview: false,
    capture_pageleave: false,
    disable_session_recording: true,
  })
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {!production && <div className="development-build-bar">🧪 EnSound UP · Development</div>}
    <App />
  </StrictMode>,
)
