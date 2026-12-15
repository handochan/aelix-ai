# Aelix User Guides

Status: Accepted

Task-oriented guides for using `aelix`. (Design rationale and decisions live in
the numbered docs and [`docs/decisions/`](https://github.com/handochan/aelix-ai/blob/main/docs/decisions/README.md).)

These guides also ship **inside the wheel**, so an installed user can read them
with no network and no checkout: `aelix docs` lists them, `aelix docs <topic>`
prints one. That is why every cross-directory link here is an absolute URL —
`../decisions/` does not exist next to the bundled copy.

- [getting-started.md](getting-started.md) — install, set a key, run, modes,
  common flags, and the interactive TUI.
- [sessions.md](sessions.md) — where sessions are saved, opening one again
  (`-c`, `-r`, `--session`, `/resume`), what a long one shows when it opens and
  `/history`, the `/resume` list's cache, and archiving, removing and restoring
  sessions (`/resume`'s Ctrl+X and Ctrl+D, `aelix sessions`).
- [providers-and-models.md](providers-and-models.md) — selecting and
  switching models, how a `--model` string finds its provider, automatic
  retry, thinking levels, and what this build can run.
- [compaction.md](compaction.md) — automatic compaction: when it runs, the
  `compaction` settings, what a failed one leaves, and how much each request
  asks the model to write.
- [credentials.md](credentials.md) — provider API keys: the environment
  variables, `--api-key`, a `models.json` `apiKey`, and `/login`.
- [models-json.md](models-json.md) — `~/.aelix/agent/models.json`: add custom
  providers/models, headers, Bearer auth, and built-in overrides.
- [skills-and-prompts.md](skills-and-prompts.md) — turning skills and prompt
  templates on and off: the `/skill` panel, the `skills` / `prompts` settings
  lists, which same-name skill wins, and when a change takes effect.
- [tools.md](tools.md) — turning tools on and off: `--exclude-tools`, the tool
  flags as locks, the `/tool` panel, the `defaultTools` setting, and what a
  delegated agent gets.
- [mcp-servers.md](mcp-servers.md) — `mcp.json`: which file is read, the
  entry fields, `"enabled": false` and the `/mcp` panel that writes it, the
  server states `/mcp list`, `/extension` and `aelix status` show, and how an
  extension's servers relate.
- [agent-profiles.md](agent-profiles.md) — define a sub-agent: the frontmatter keys, where profiles live, and what each one is allowed to do
- [agent-approvals.md](agent-approvals.md) — when a delegated agent asks you before
  a change: what asks, the dialog and "Yes, for this agent", the answers given for
  you, RPC's `childApprovals`, and ACP's `session/request_permission` (aelix-acp
  PR #39).
- [background-jobs.md](background-jobs.md) — work the model did not wait for: a
  background agent or `bash` command, the footer and `/jobs`, how a result comes
  back, the `backgroundJobs` settings, what is left when aelix is killed, and what
  an RPC host sees and steers (`children/*`).
- [extension-authoring.md](extension-authoring.md) — write and load an extension
  (tools, slash commands, hooks, flags), and turn one off in `/extension`.
- [extension-providers.md](extension-providers.md) — a model provider from an
  extension: `register_provider`, its own `/login` method, and a custom wire
  adapter.
- [project-trust.md](project-trust.md) — the gate in front of a cloned repo's
  `.aelix/` resources: what it covers, what it deliberately does not
  (`AGENTS.md`), `--approve` / `--no-approve`, `/trust`, and where the answer is
  stored.
- [tls-and-corporate-ca.md](tls-and-corporate-ca.md) — `CERTIFICATE_VERIFY_FAILED`
  on a corporate network: reading `aelix status`, installing a private root CA,
  `SSL_CERT_FILE`, and why Python 3.13 rejects certificates 3.12 accepts.
- [private-catalog.md](private-catalog.md) — run your own extension catalog:
  generate one from a directory of wheels, register it, and install from it on a
  closed or air-gapped network.
