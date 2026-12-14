import { lazy, StrictMode, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import 'leaflet/dist/leaflet.css'

const RnmcaPreview = (import.meta.env.DEV || import.meta.env.VITE_RNMCA_MAP === '1')
  && new URLSearchParams(location.search).get('source') === 'rnmca'
  ? lazy(() => import('./RnmcaPreview.tsx'))
  : null

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {RnmcaPreview ? <Suspense fallback={<p role="status">Se încarcă harta RNMCA…</p>}><RnmcaPreview /></Suspense> : <App />}
  </StrictMode>,
)
