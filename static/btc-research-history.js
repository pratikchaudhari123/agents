"use strict";

const BTC_RESEARCH_HISTORY_HEADERS = [
  "Research", "State", "Updated", "Algorithm version", "Holdout", "Accuracy",
  "Balanced accuracy", "Brier / log loss", "Directional coverage", "Net P&L / stress",
  "Decision", "Evidence"
];

function buildBtcResearchHistoryRows(autonomy, number = value =>
  Number.isFinite(value) ? value.toLocaleString() : "—") {
  const records = (autonomy?.research_history?.records || []).slice(0, 30);
  return records.flatMap(item => {
    const horizons = Object.entries(item.horizons || {});
    const updated = Number.isFinite(item.updated_at_utc)
      ? new Date(item.updated_at_utc * 1000).toISOString() : "—";
    const evidence = (item.evidence_refs || []).join(", ") || "—";
    if (!horizons.length) {
      return [[item.title, item.state, updated, "—", "—", "—", "—", "—", "—", "—",
        item.reason || item.state, evidence]];
    }
    return horizons.map(([horizon, result]) => {
      const candidate = result.candidate || {};
      const baseline = result.baseline || {};
      const accuracy = value => Number.isFinite(value) ? (100 * value).toFixed(2) + "%" : "—";
      const brier = value => Number.isFinite(value) ? value.toFixed(5) : "—";
      const fraction = value => Number.isFinite(value) ? (100 * value).toFixed(2) + "%" : "—";
      const net = value => Number.isFinite(value) ? number(value) : "—";
      const delta = Number.isFinite(candidate.accuracy) && Number.isFinite(baseline.accuracy)
        ? " (" + ((candidate.accuracy - baseline.accuracy) * 100).toFixed(2) + " pp)" : "";
      const balancedDelta = Number.isFinite(candidate.balanced_accuracy) && Number.isFinite(baseline.balanced_accuracy)
        ? " (" + ((candidate.balanced_accuracy - baseline.balanced_accuracy) * 100).toFixed(2) + " pp)" : "";
      const netChange = Number.isFinite(baseline.net_bps) || Number.isFinite(candidate.net_bps)
        ? net(baseline.net_bps) + " → " + net(candidate.net_bps) + " bps" : "Not evaluated";
      const stress = Number.isFinite(candidate.stress_24bps_net_bps)
        ? " · 24-bps stress " + net(candidate.stress_24bps_net_bps) : "";
      const decision = result.promoted ? "PROMOTED" : result.reason || item.reason || item.state;
      return [item.title, item.state, updated,
        horizon + "m · " + (result.model_version || candidate.model || "unversioned"),
        Number.isFinite(result.holdout_n) ? number(result.holdout_n) : "—",
        accuracy(baseline.accuracy) + " → " + accuracy(candidate.accuracy) + delta,
        accuracy(baseline.balanced_accuracy) + " → " + accuracy(candidate.balanced_accuracy) + balancedDelta,
        "Brier " + brier(baseline.brier) + " → " + brier(candidate.brier) +
          " · log loss " + brier(baseline.log_loss) + " → " + brier(candidate.log_loss),
        fraction(baseline.directional_prediction_fraction) + " → " +
          fraction(candidate.directional_prediction_fraction) + " predicted directional",
        netChange + stress, decision, evidence];
    });
  });
}

function renderBtcResearchHistoryTable(autonomy, table, number) {
  if (typeof table !== "function") throw new TypeError("Existing dashboard table renderer is required");
  const history = autonomy?.research_history;
  const empty = !history ? "Research history is not published by the current worker."
    : history.available === false ? history.reason || "Research history is unavailable."
      : "No completed research results are available.";
  return table(BTC_RESEARCH_HISTORY_HEADERS, buildBtcResearchHistoryRows(autonomy, number), empty);
}

const btcResearchHistory = { buildBtcResearchHistoryRows, renderBtcResearchHistoryTable };
if (typeof window !== "undefined") window.jarvisBtcResearchHistory = btcResearchHistory;
if (typeof module !== "undefined") module.exports = btcResearchHistory;
