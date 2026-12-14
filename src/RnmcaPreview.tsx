import { useEffect, useRef, useState } from 'react'
import { divIcon, type LatLngBoundsExpression } from 'leaflet'
import { MapContainer, Marker, TileLayer, useMap } from 'react-leaflet'
import { formatTime, searchText } from './stationView'
import './RnmcaPreview.css'

type Reading = {
  pollutant: string
  instrument: string
  value: number
  unit: string
  validated: boolean
}

type Station = {
  id: number
  code: string
  name: string
  networkLabel: string
  latitude: number
  longitude: number
  providerHour: string | null
  readingCapturedAt: string | null
  retained: boolean
  readings: Reading[]
}

type Snapshot = { capturedAt: string; stations: Station[] }

const bounds: LatLngBoundsExpression = [[43.55, 20.2], [48.3, 29.8]]
const pollutants: Record<string, string> = {
  'PM2.5': 'PM₂.₅', PM10: 'PM₁₀', NO2: 'NO₂', O3: 'O₃', SO2: 'SO₂', CO: 'CO',
}
const formatValue = new Intl.NumberFormat('ro-RO', { maximumFractionDigits: 2 })
const marker = (state: string) => divIcon({
  className: `station-marker ${state}`,
  iconSize: [16, 16],
  iconAnchor: [8, 8],
})
const markers = {
  present: marker('is-recent'), retained: marker('is-retained'), missing: marker('is-old'),
  selectedPresent: marker('is-recent is-selected'), selectedRetained: marker('is-retained is-selected'),
  selectedMissing: marker('is-old is-selected'),
}

function StationMapPosition({ station }: { station: Station | null }) {
  const map = useMap()
  useEffect(() => {
    if (station) map.setView([station.latitude, station.longitude], 11, { animate: false })
    else map.fitBounds(bounds, { animate: false, padding: [12, 12] })
  }, [map, station])
  useEffect(() => {
    const observer = new ResizeObserver(() => map.invalidateSize())
    observer.observe(map.getContainer())
    return () => observer.disconnect()
  }, [map])
  return null
}

function stationStatus(station: Station) {
  if (!station.providerHour) return 'Date indisponibile'
  const hour = formatTime(station.providerHour)
  return station.retained ? `Ultima valoare cunoscută · ${hour}` : hour
}

function StationReadings({ station, now }: { station: Station; now: number }) {
  const hour = station.providerHour
  const ageMinutes = hour ? Math.max(0, Math.floor((now - Date.parse(hour)) / 60_000)) : 0
  const available = new Set(station.readings.map((reading) => reading.pollutant))
  const missing = Object.keys(pollutants).filter((value) => !available.has(value))
  return (
    <>
      {hour ? (
        <p className="helper-text">
          Ora raportată de RNMCA <time dateTime={hour}>{formatTime(hour)}</time>.
          {' '}Vechime: {ageMinutes < 60 ? `${ageMinutes} min.` : `${Math.floor(ageMinutes / 60)} h ${ageMinutes % 60} min.`}
        </p>
      ) : <p className="empty-state">Date indisponibile în captura curentă.</p>}
      {station.retained && station.readingCapturedAt && (
        <p className="helper-text">Ultima valoare cunoscută, din captura din {formatTime(station.readingCapturedAt)}.</p>
      )}
      <div className="measurement-list">
        {station.readings.map((reading) => (
          <article className="measurement" key={`${reading.pollutant}:${reading.instrument}`}>
            <div className="measurement-heading"><span>{pollutants[reading.pollutant]}</span></div>
            <div className="measurement-value">
              {formatValue.format(reading.value)} <small>{reading.unit}</small>
            </div>
            <p className="pollutant-name">{reading.instrument}</p>
            <p className="age-line">{reading.validated ? 'Validată' : 'Preliminară'}</p>
          </article>
        ))}
      </div>
      {hour && missing.length > 0 && (
        <p className="helper-text">Fără valori la această oră: {missing.map((value) => pollutants[value]).join(', ')}.</p>
      )}
    </>
  )
}

export default function RnmcaPreview() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [loadError, setLoadError] = useState(false)
  const [query, setQuery] = useState('')
  const [selectedId, setSelectedId] = useState<number | null>(null)
  const [refreshVersion, setRefreshVersion] = useState(0)
  const [now, setNow] = useState(() => Date.now())
  const [refreshing, setRefreshing] = useState(true)
  const heading = useRef<HTMLHeadingElement>(null)
  const search = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const controller = new AbortController()
    void fetch(`${import.meta.env.BASE_URL}rnmca-preview.json`, { cache: 'no-store', signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw Error('Captura RNMCA este indisponibilă.')
        const document: Snapshot = await response.json()
        if (!controller.signal.aborted) {
          setSnapshot(document)
          setLoadError(false)
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setLoadError(true)
      })
      .finally(() => {
        if (!controller.signal.aborted) setRefreshing(false)
      })
    return () => controller.abort()
  }, [refreshVersion])

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 60_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    if (import.meta.env.DEV) return
    const timer = window.setInterval(() => setRefreshVersion((version) => version + 1), 300_000)
    return () => window.clearInterval(timer)
  }, [])

  useEffect(() => {
    if (selectedId !== null) heading.current?.focus()
  }, [selectedId])

  const stations = snapshot?.stations ?? []
  const selected = stations.find((station) => station.id === selectedId) ?? null
  const retained = stations.filter((station) => station.retained).length
  const withData = stations.filter((station) => station.providerHour).length
  const key = searchText(query)
  const results = stations.filter((station) => searchText(`${station.code} ${station.name} ${station.networkLabel}`).includes(key))

  return (
    <main className="atlas-app rnmca-preview">
      <a className="skip-link" href="#rnmca-station-search">Mergi la căutarea stațiilor</a>
      <header className="app-header">
        <a className="brand" href={import.meta.env.BASE_URL}>Atlasul Aerului</a>
        <span className="rnmca-preview-label">{import.meta.env.DEV ? 'Previzualizare locală' : 'Rețeaua națională RNMCA'}</span>
      </header>
      <div className="workspace">
        <aside className="station-panel is-open" aria-label="Stații și măsurători RNMCA">
          <div className="search-area">
            <h1>Stațiile RNMCA</h1>
            <label className="sr-only" htmlFor="rnmca-station-search">Caută o stație</label>
            <div className="search-field">
              <input ref={search} id="rnmca-station-search" value={query} placeholder="Caută după cod sau județ"
                onChange={(event) => { setQuery(event.target.value); setSelectedId(null) }} />
            </div>
            {snapshot && <p className="helper-text">Captură din {formatTime(snapshot.capturedAt)}</p>}
            <button className="inline-button rnmca-reload" disabled={refreshing} onClick={() => {
              setRefreshing(true)
              setRefreshVersion((version) => version + 1)
            }}>
              {refreshing ? 'Se încarcă…' : 'Reîncarcă captura'}
            </button>
          </div>
          <div className={`panel-content${selected ? ' has-detail' : ''}`} id="rnmca-panel">
            {loadError && <p className="empty-state" role="alert">{snapshot ? 'Captura nouă nu s-a încărcat. Sunt afișate datele anterioare.' : 'Captura RNMCA nu este disponibilă.'}</p>}
            {!snapshot && !loadError && <p className="empty-state" role="status">Se încarcă stațiile…</p>}
            {snapshot && selected && (
              <section className="station-detail" aria-labelledby="rnmca-detail-heading">
                <button className="back-button" onClick={() => { setSelectedId(null); search.current?.focus() }}>
                  ← Înapoi la stații
                </button>
                <div className="detail-heading">
                  <div>
                    <h2 id="rnmca-detail-heading" ref={heading} tabIndex={-1}>{selected.code}</h2>
                    <span className="station-code">{selected.networkLabel}</span>
                  </div>
                </div>
                <StationReadings station={selected} now={now} />
              </section>
            )}
            {snapshot && !selected && (
              <section className="station-results" aria-labelledby="rnmca-results-heading">
                <div className="results-heading">
                  <div>
                    <h2 id="rnmca-results-heading">{stations.length} stații active</h2>
                    <p>{withData} cu măsurători · {stations.length - withData} fără date eligibile{retained > 0 && ` · ${retained} din capturi anterioare`}</p>
                  </div>
                  {key && <span className="count-badge" aria-live="polite">{results.length} rezultate</span>}
                </div>
                {results.map((station) => (
                  <button className="station-result" key={station.id} onClick={() => setSelectedId(station.id)}>
                    <span className={`station-dot ${station.retained ? 'retained' : station.providerHour ? 'recent' : 'old'}`} aria-hidden="true" />
                    <span className="station-result-text">
                      <strong>{station.code}</strong><span>{station.networkLabel}</span><small>{stationStatus(station)}</small>
                    </span>
                    <span aria-hidden="true">↗</span>
                  </button>
                ))}
                {results.length === 0 && <p className="empty-state">Nicio stație găsită.</p>}
              </section>
            )}
          </div>
          <p className="rnmca-source helper-text">
            Sursa: <a href="https://www.calitateaer.ro/public/webservice-page/">RNMCA</a>.
            {' '}Date obținute gratuit prin API, cu caracter informativ, neoficial.
            {' '}Afișăm valorile orare eligibile la ultima oră disponibilă a fiecărei stații.
            {' '}Concentrațiile sunt rotunjite la două zecimale pentru afișare.
          </p>
        </aside>
        <section className="map-area" aria-label="Harta stațiilor RNMCA din România">
          <div className="map-frame">
            <MapContainer className="atlas-map" bounds={bounds} boundsOptions={{ padding: [12, 12] }} scrollWheelZoom={false} fadeAnimation={false}>
              <TileLayer attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
                url="https://tile.openstreetmap.org/{z}/{x}/{y}.png" />
              <StationMapPosition station={selected} />
              {stations.map((station) => {
                const isSelected = selected?.id === station.id
                const icon = station.retained
                  ? (isSelected ? markers.selectedRetained : markers.retained)
                  : station.providerHour
                    ? (isSelected ? markers.selectedPresent : markers.present)
                    : (isSelected ? markers.selectedMissing : markers.missing)
                return (
                  <Marker key={station.id} position={[station.latitude, station.longitude]} icon={icon}
                    title={`${station.code} · ${stationStatus(station)}`}
                    eventHandlers={{ click: () => setSelectedId(station.id) }} />
                )
              })}
            </MapContainer>
          </div>
          <p className="rnmca-map-legend helper-text"><span>● Cu măsurători</span>{retained > 0 && <span>◉ Ultima valoare cunoscută</span>}<span>○ Date indisponibile</span></p>
        </section>
      </div>
    </main>
  )
}
