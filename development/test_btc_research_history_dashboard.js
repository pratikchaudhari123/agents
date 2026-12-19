"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { buildBtcResearchHistoryRows, renderBtcResearchHistoryTable } = require("../static/btc-research-history.js");

test("formats versioned baseline and candidate results without hiding losses", () => {
  const rows = buildBtcResearchHistoryRows({ research_history: { records: [{
    title: "MTF diagnostic",
    state: "completed",
    updated_at_utc: 1795800000,
    evidence_refs: ["dataset:delta-btcusd-1m"],
    reason: "Candidate rejected: net paper P&L remains negative.",
    horizons: { "1": {
      holdout_n: 1205,
      model_version: "mtf-v1",
      promoted: false,
      reason: "Candidate rejected: net paper P&L remains negative.",
      baseline: { accuracy: .5386, brier: .24899, net_bps: -1356.36 },
      candidate: { accuracy: .5461, brier: .24845, net_bps: -911.79,
        stress_24bps_net_bps: -1359.79 },
    } },
  }] } });

  assert.equal(rows.length, 1);
  assert.equal(rows[0][2], new Date(1795800000 * 1000).toISOString());
  assert.equal(rows[0][3], "1m · mtf-v1");
  assert.equal(rows[0][4], "1,205");
  assert.match(rows[0][5], /53\.86% → 54\.61% \(0\.75 pp\)/);
  assert.equal(rows[0][6], "— → —");
  assert.match(rows[0][7], /0\.24899 → 0\.24845/);
  assert.match(rows[0][9], /-1,356\.36 → -911\.79 bps/);
  assert.match(rows[0][9], /24-bps stress -1,359\.79/);
  assert.match(rows[0][10], /Candidate rejected/);
  assert.equal(rows[0][11], "dataset:delta-btcusd-1m");
});

test("shows class balance and calibration trade-offs without inventing paper P&L", () => {
  const rows = buildBtcResearchHistoryRows({ research_history: { records: [{
    title: "Class-weighting shadow", state: "completed", evidence_refs: ["dataset:sha256"],
    horizons: { "1": {
      holdout_n: 7010, model_version: "class-weight-v1", promoted: false,
      reason: "Shadow diagnostic only; calibration and cost gates failed.",
      baseline: { accuracy: .980, balanced_accuracy: .440, brier: .030, log_loss: .077,
        directional_prediction_fraction: .012 },
      candidate: { accuracy: .623, balanced_accuracy: .559, brier: .463, log_loss: .974,
        directional_prediction_fraction: .274 },
    } },
  }] } });
  assert.equal(rows[0][6], "44.00% → 55.90% (11.90 pp)");
  assert.match(rows[0][7], /Brier 0\.03000 → 0\.46300/);
  assert.match(rows[0][7], /log loss 0\.07700 → 0\.97400/);
  assert.match(rows[0][8], /1\.20% → 27\.40%/);
  assert.equal(rows[0][9], "Not evaluated");
  assert.match(rows[0][10], /calibration and cost gates failed/);
});

test("retains completed results with no horizon metrics and handles empty history", () => {
  const rows = buildBtcResearchHistoryRows({ research_history: { records: [{
    title: "No-data replay", state: "withheld", reason: "No verified candles.", horizons: {},
  }] } });
  assert.equal(rows.length, 1);
  assert.equal(rows[0][0], "No-data replay");
  assert.equal(rows[0][10], "No verified candles.");
  assert.deepEqual(buildBtcResearchHistoryRows({ research_history: { records: [] } }), []);
});

test("renders through the existing dashboard table API and explains an unpublished feed", () => {
  let captured;
  const table = (...args) => { captured = args; return { type: "table", args }; };
  const result = renderBtcResearchHistoryTable({ research_history: { available: true, records: [] } }, table);
  assert.equal(result.type, "table");
  assert.equal(captured[0][3], "Algorithm version");
  assert.equal(captured[1].length, 0);
  assert.equal(captured[2], "No completed research results are available.");
  renderBtcResearchHistoryTable({}, table);
  assert.equal(captured[2], "Research history is not published by the current worker.");
});
