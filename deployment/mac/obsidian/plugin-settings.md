# Obsidian plugin settings

Not templated — plugin `data.json` files are generated state (IDs, timestamps, UI state) mixed
in with the handful of settings that actually matter here, and hand-editing them risks
corrupting the plugin's store. Set these once through each plugin's settings UI instead.

## Copilot

Settings → Copilot:

- **Default chat model** → add a custom OpenAI-compatible endpoint:
  - Base URL: `https://litellm.gliese.{{ oci_parent_host }}/v1` (or `https://litellm.{{ local_host }}/v1`
    on the LAN)
  - API key: the `obsidian-copilot` virtual key (or `litellm_master_key` from
    `deployment/containers/secrets.yml` on gliese) — copy the value, don't commit it anywhere
  - Model name: `local-saras` for vault-grounded chat (see privacy note below). litellm falls
    back to `local-mac` if saras does not answer. A `openrouter-frontier`-backed mode can be
    added separately for non-vault questions.
- **Embedding model** → add a custom OpenAI-compatible embedding model, with the same base URL
  and key as above, and the model name `local-saras-embed` (Qwen3-Embedding-0.6B, 1024
  dimensions). Then rebuild the vault index once. Only a self-hosted, tailnet-only endpoint
  may embed the vault: a third-party embedding API sees every note. If you change the
  embedding model later, rebuild the index again, because old and new vectors do not match.
- **MCP servers**: Settings → Copilot → MCP Servers → add gliese's `obsidian-sync-mcp` as a
  remote HTTP server (not a local `npx` spawn — nothing MCP-related runs on the mac itself, see
  `deployment/mac/README.md`):
  - URL: `https://obsidian-sync-mcp.gliese.{{ oci_parent_host }}/mcp`
  - Auth header: `Authorization: Bearer <mcp_auth_token>` (from gliese's `secrets.yml`)
  This talks to the vault through its CouchDB LiveSync backend rather than the filesystem, so
  it works identically from any synced device, not just whichever machine has the vault folder
  open, and can't step on LiveSync's own change tracking the way a raw filesystem write would.

## Smart Connections

Settings → Smart Connections:

- Embedding model: local (default), no API key — this plugin never needs to leave the machine.
- Excluded folders: exclude anything not meant for retrieval (e.g. templates, attachments) per
  your vault's structure.

## Privacy-critical rule

Retrieved vault chunks get injected into whatever prompt Copilot sends — LiteLLM only sees the
final prompt text, so it cannot distinguish "innocuous question that happens to include private
RAG context" from a genuinely innocuous one and route accordingly. **Keep the vault-chat mode
pinned to a self-hosted model (`local-saras`, or `local-mac`).** Only switch to an
OpenRouter-backed mode for chats that deliberately exclude vault context (e.g. general coding
questions asked from within Obsidian).
