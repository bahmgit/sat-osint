# Contributing

This is a maintainer-led project with no promised roadmap, support, response time, or acceptance
of outside changes. Unsolicited pull requests are generally not accepted. Narrowly scoped fixes
may be considered after prior discussion with the maintainer.

Read `AGENTS.md`, `docs/architecture.md`, `docs/methods.md`, and `docs/validation.md` before
changing behavior. Preserve the strict boundary between deterministic acquisition/validation and
human/agent interpretation, and keep external data contracts fail-closed.

Each test must prove a distinct observable contract or reproduced regression using deterministic,
hermetic fixtures with no live network calls or credentials. Remove redundant tests that merely
mirror implementation. Run the full gate in `docs/validation.md`, update affected documentation,
and inspect the complete diff for private data before committing.

Never include real API keys, tokens, cached upstream payloads, personal research runs, local host
paths, or private host details in a contribution. Report security issues privately per
`SECURITY.md`.
