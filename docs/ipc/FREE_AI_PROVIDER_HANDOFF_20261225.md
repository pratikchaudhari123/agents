# IPC: Free AI Provider Integration — Krishna JARVIS
Date: 2026-12-25
Status: INSTRUCTIONS ONLY — no API integrations or cloud deployment claimed.
Repository: pratikchaudhari123/agents
Target branch: ipc/free-ai-provider-handoff-20261225

## Mission
Connect Gemini, Groq and OpenRouter to the EXISTING Krishna JARVIS model routing, with free-tier-aware fallback. Preserve current application, local models, tools, agents, mission records, BTC research, and security restrictions.

## First inspect, do not duplicate
1. Compare the live Altare revision, local Mac revision, main and existing private backup branches. Do not assume GitHub main is current.
2. Find the existing LLM provider/router and credential management. Identify already-supported integrations.
3. Inspect existing cloud read-only gateway and authenticated API routing; do not bypass restrictions.
4. Check Development Studio Codex quota-blocking, no duplicate retries, and prior sandbox patches.
5. Report a three-column matrix: local, Git, cloud, with evidence and exact commit hashes.

## Integration specification
- Gemini: official supported API and models; verify actual current free quota before enabling.
- Groq: official supported API and models; verify actual current free quota before enabling.
- OpenRouter: free-tagged models only; verify availability and limits.
- Never assume model IDs, rates or quotas; discover from official provider docs and runtime.
- Keys only through owner-approved secret storage / environment variables; never commit or log them.
- No automatic paid fallback; spending disabled by default.
- Timeout, rate-limit, 429 and provider-unavailable handling; bounded retries and circuit breakers.
- Use existing provider adapter and routing interface; no new app/dashboard/scheduler.
- Check tool-calling compatibility, response schema, context limits, privacy and model quality.
- Keep Ollama optional when Mac online; Mac-off operation must use cloud-hosted inference.
- Preserve owner approvals for deployment and consequential actions.

## Acceptance tests
1. Each configured provider passes authenticated sandbox health + real inference test.
2. Missing key returns explicit NOT_CONFIGURED; never fake success.
3. Free quota exhaustion triggers bounded fallback; no infinite retry loop.
4. Test reasoning, code tasks, tool calling, JSON responses, latency, cost, and privacy constraints.
5. Run regression tests for BTC paper-only, Development Studio, Mission Control and existing chat.
6. Verify actual mobile cloud login, authenticated JSON responses, and cloud process after restart.
7. Document cloud env var names (without values), exact git SHA, deployment commands, rollback.
8. Report measured before/after performance; never promise accuracy improvement.

## Release rules
Sandbox-only modifications first. Max 3 repair attempts per defect. No live production changes without explicit owner approval. No broker orders, WhatsApp outreach, paid API use, secrets export or new autonomous permissions.

## IPC response format
CURRENT VERIFIED STATE | ALREADY IMPLEMENTED | EXACT MISSING PARTS | TEST RESULTS | CLOUD DIFF | OWNER ACTIONS | APPROVAL NEEDED.
