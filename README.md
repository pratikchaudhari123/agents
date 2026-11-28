# Krishna Jarvis

Local owner-approved AI coding agent. Python 3.10+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
open -e .env
python app.py
```

Open http://127.0.0.1:8765. Configure the OpenAI key in `.env` and keep it private. Set `JARVIS_WORKSPACE` to an authorized directory. Approved commands run with your OS user permissions.

The dashboard uses the existing SQLite conversation and worker databases. PostgreSQL knowledge uses the dedicated local database on port 55439 and reads its credentials from `.jarvis/memory.env`. Jarvis sends selected conversation and knowledge context to OpenAI. Public scholarly search sends only the public query to Crossref.

Pending approvals survive reloads and restarts. An action interrupted after approval requires checking its actual outcome before retrying. The dashboard reports estimated OpenAI usage and costs. Provider-side billing can differ.

Public research can use OpenAI web search or Crossref. Native web research adds the published per-search fee to the usage estimate and records citations and collection dates. The audit reviews the evidence supplied by the search stage.

An owner-supplied ChatGPT conversation export can be imported locally with `python chatgpt_archive.py /path/to/conversations.json`. Import retains text from the active branches in a separate local SQLite archive. It leaves the original export and live Jarvis conversation history intact. Attachments, project structure, and alternate branches stay in the original export. The archive is not automatically sent to a model.

For a development task, describe the change in Jarvis chat and approve the Codex mission card. The existing local Codex login runs the approved task in an isolated source candidate. The dashboard shows commands, test exit codes, edits, token usage, cancellation, and the Codex session ID. To continue a session, refer to its Jarvis mission ID in chat.

Review completed changes in the mission card before approving application to the project. Application supports ordinary text-file additions and edits and checks the reviewed patch against the current project. Core Jarvis runtime files, deletions, symlinks, binary changes, and file mode changes require a separate workflow. Codex account usage is billed or counted through the existing Codex login. Jarvis's chat API estimate is separate.

In chat, `Hire one BTC agent` starts a one-time read-only research mission. The workforce card reports independent spot checks, Delta contract data, and historical samples from existing local databases. Recurring monitoring is controlled by its own approval and can be paused in the card.

`Find my ChatGPT export` lists matching filenames in Downloads. `Import ChatGPT archive: <relative shard path>` previews an import for approval. Imported records are searchable locally with `Recall archive: <topic>`. Sharing bounded historical excerpts with master, Codex, and specialists requires the separate `Enable archive sharing` approval and can be revoked in chat.
