import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';
const context = { require: () => ({test: () => {}}) };
vm.createContext(context);
vm.runInContext(fs.readFileSync(new URL('../ops/checkly/rnmca-snapshot.check.js', import.meta.url), 'utf8'), context);
const hour = 3600000;
const now = Date.parse('2026-12-14T20:00:00Z');
const snapshot = (captureAge, measurementAge) => ({
  capturedAt: new Date(now - captureAge).toISOString().replace('Z', '+00:00'),
  stations: [
    {id: 1, providerHour: new Date(now - measurementAge).toISOString().replace('Z', '+00:00')},
    {id: 2, providerHour: null}
  ]
});
test('Checkly RNMCA monitor applies the nine and eleven hour limits exactly', () => {
  for (const [captureAge, expected] of [[0, true], [9 * hour, true], [9 * hour + 1, false], [-1, false]]) {
    const report = context.assessRnmcaSnapshot(snapshot(captureAge, Math.max(captureAge, 0) + hour), now);
    assert.equal(report.capture_is_recent, expected);
    assert.equal(report.capture_age_hours, captureAge / hour);
  }
  for (const [measurementAge, expected] of [[hour, true], [11 * hour, true], [11 * hour + 1, false]]) {
    const report = context.assessRnmcaSnapshot(snapshot(0, measurementAge), now);
    assert.equal(report.measurement_is_recent, expected);
    assert.equal(report.stations, 2);
    assert.equal(report.stations_with_data, 1);
  }
});
test('Checkly RNMCA monitor rejects malformed snapshots', () => {
  const mutations = [
    document => document.stations = [],
    document => delete document.stations,
    document => document.capturedAt = '2026-12-14T20:00:00',
    document => document.stations[1].id = 1,
    document => document.stations[0].providerHour = null,
    document => document.stations[0].providerHour = 'bad',
    document => document.stations[0].providerHour = new Date(now + hour).toISOString()
  ];
  for (const mutate of mutations) {
    const document = snapshot(0, hour);
    mutate(document);
    assert.throws(() => context.assessRnmcaSnapshot(document, now));
  }
  assert.throws(() => context.assessRnmcaSnapshot(null, now));
});
