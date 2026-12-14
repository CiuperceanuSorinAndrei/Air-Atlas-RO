const { test, expect } = require('@playwright/test');

function assessRnmcaSnapshot(document, now) {
  const timestamp = value => typeof value === 'string' && /(Z|[+-]\d{2}:\d{2})$/.test(value) ? Date.parse(value) : NaN;
  if (!document || !Array.isArray(document.stations) || !document.stations.length) {
    throw new Error('Snapshot must contain stations.');
  }
  const captured = timestamp(document.capturedAt);
  if (!Number.isFinite(captured)) throw new Error('Invalid capture time.');
  if (new Set(document.stations.map(station => station.id)).size !== document.stations.length) {
    throw new Error('Duplicate station identifiers.');
  }
  const hours = document.stations.filter(station => station.providerHour !== null).map(station => timestamp(station.providerHour));
  if (!hours.length || hours.some(hour => !Number.isFinite(hour) || hour > captured)) {
    throw new Error('Invalid measurement hours.');
  }
  const latest = Math.max(...hours);
  const captureAge = now - captured;
  const measurementAge = now - latest;
  return {
    stations: document.stations.length,
    stations_with_data: hours.length,
    captured_at: new Date(captured).toISOString(),
    latest_hour: new Date(latest).toISOString(),
    capture_age_hours: captureAge / 3600000,
    measurement_age_hours: measurementAge / 3600000,
    capture_is_recent: captureAge >= 0 && captureAge <= 9 * 3600000,
    measurement_is_recent: measurementAge <= 11 * 3600000
  };
}

test('Atlas RNMCA snapshot is fresh', async ({ request }) => {
  const url = 'https://ciuperceanusorinandrei.github.io/Air-Atlas-RO/rnmca-preview.json';
  const response = await request.get(`${url}?monitor=${Date.now()}`, {
    headers: { 'Cache-Control': 'no-cache' },
    timeout: 30000,
    maxRedirects: 0
  });
  expect(response.status(), 'RNMCA snapshot HTTP status').toBe(200);
  expect(response.url().split('?')[0], 'RNMCA snapshot URL').toBe(url);
  const payload = await response.body();
  expect(payload.length, 'Snapshot size limit').toBeLessThanOrEqual(2000000);
  const report = assessRnmcaSnapshot(JSON.parse(payload.toString('utf8')), Date.now());
  console.log(JSON.stringify(report));
  expect(report.capture_is_recent, `Capture age: ${report.capture_age_hours.toFixed(2)} hours; limit: nine hours`).toBe(true);
  expect(report.measurement_is_recent, `Newest measurement age: ${report.measurement_age_hours.toFixed(2)} hours; limit: eleven hours`).toBe(true);
});
