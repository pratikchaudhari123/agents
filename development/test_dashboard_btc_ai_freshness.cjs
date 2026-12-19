const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'dashboard.js'), 'utf8');
assert.match(source, /script\.src='\/static\/btc-research-history\.js'/,
  'BTC panel lazily loads the deployed research-history renderer');
assert.match(source, /script\.onload=\(\)=>render\(true\)/,
  'BTC panel rerenders when the renderer is available');
assert.match(source, /renderBtcResearchHistoryTable\(autonomy,table,number\)/,
  'BTC panel renders persisted research history through its existing table API');
const start = source.indexOf('function btcAiFreshness(');
const end = source.indexOf('\n}', start) + 2;
assert.ok(start >= 0 && end > start, 'BTC freshness helper exists');
const freshness = vm.runInNewContext(`(${source.slice(start, end)})`, {});
const deltaStart = source.indexOf('function btcDeltaFreshness(');
const deltaEnd = source.indexOf('\n}', deltaStart) + 2;
assert.ok(deltaStart >= 0 && deltaEnd > deltaStart, 'Delta source freshness helper exists');
const deltaFreshness = vm.runInNewContext(`(${source.slice(deltaStart, deltaEnd)})`, {});
const now = 7000;

const stale = freshness({state: 'verified', checked_at: 1000},
  {candle: 6500, analysis: {}, review_findings: []}, now);
assert.equal(stale.monitorStatus, 'OpenAI monitor snapshot stale');
assert.equal(stale.assessmentStatus, 'Historical assessment');
assert.match(stale.monitorWarning, /No recent OpenAI monitor heartbeat/);

const oldAssessment = freshness({state: 'verified', checked_at: 6990},
  {candle: 6700, analysis: {}, review_findings: []}, now);
assert.equal(oldAssessment.monitorStatus, 'OpenAI monitor fresh');
assert.equal(oldAssessment.assessmentStatus, 'Historical assessment');
assert.match(oldAssessment.monitorWarning, /saved OpenAI assessment is historical/);

const current = freshness({state: 'verified', checked_at: 6990},
  {candle: 6900, analysis: {}, review_findings: []}, now);
assert.equal(current.monitorFresh, true);
assert.equal(current.assessmentCurrent, true);
assert.equal(current.assessmentStatus, 'Recent assessment');
assert.equal(current.monitorWarning, null);

const paused = freshness({state: 'paused', checked_at: 6990},
  {candle: 6900, analysis: {}, review_findings: []}, now);
assert.equal(paused.monitorStatus, 'OpenAI monitor paused');
assert.match(paused.monitorWarning, /monitor is paused/);

const heldHistorical = freshness({state: 'verified', checked_at: 1000},
  {candle: 6500, analysis: {}, review_findings: ['unverified evidence']}, now);
assert.equal(heldHistorical.assessmentStatus, 'Held for evidence review');
assert.equal(heldHistorical.assessmentHistorical, true);

const missing = freshness(null, null, now);
assert.equal(missing.monitorStatus, 'OpenAI monitor unavailable');
assert.equal(missing.assessmentStatus, 'Awaiting assessment');
assert.ok(missing.monitorWarning);

const liveDelta = deltaFreshness({state: 'fresh', last_at: '1970-01-01T00:00:06.000Z',
  data_quality: {last_received_at_utc: '1970-01-01T00:00:06.500Z', market_stream: {
    state: 'connected', last_event_received_utc: 6.9,
  }}}, 7000);
assert.equal(liveDelta.candleStatus, 'fresh');
assert.equal(liveDelta.candleAgeSeconds, 1);
assert.equal(liveDelta.streamStatus, 'connected');
assert.equal(liveDelta.streamAgeSeconds, 0);

const staleDelta = deltaFreshness({state: 'fresh', data_quality: {
  last_received_at_utc: '1970-01-01T00:00:01.000Z', market_stream: {
    state: 'connected', last_event_received_utc: 1,
  },
}}, 200000);
assert.equal(staleDelta.candleStatus, 'stale');
assert.equal(staleDelta.streamStatus, 'stale');

const conflictedDelta = deltaFreshness({state: 'conflicted', data_quality: {
  last_received_at_utc: '1970-01-01T00:00:06.500Z',
}}, 7000);
assert.equal(conflictedDelta.candleStatus, 'conflicted');

console.log('BTC OpenAI heartbeat and assessment freshness cases passed.');
