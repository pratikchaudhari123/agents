const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'dashboard.js'), 'utf8');
const start = source.indexOf('function btcAiFreshness(');
const end = source.indexOf('\n}', start) + 2;
assert.ok(start >= 0 && end > start, 'BTC freshness helper exists');
const freshness = vm.runInNewContext(`(${source.slice(start, end)})`, {});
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

console.log('BTC OpenAI heartbeat and assessment freshness cases passed.');
