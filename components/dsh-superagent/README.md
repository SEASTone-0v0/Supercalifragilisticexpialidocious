# dsh-superagent

> **Research prototype for reference only, not an official DeepSeek product.** This code grew out of our team's day-to-day development work, with much of the engineering done by coding agents. Treat it as research code, not production-ready software. It may still contain bugs, and its coding style and engineering practices may be inconsistent. Review and adapt it before using it in your own environment.
>
> We have adapted it for publication, so it is not identical to our internal version or the implementation described in *Exploring Super-agent Design: Towards a More Autonomous Agent System*. Some designs discussed in the article are directions for future development and are not implemented in this prototype.

dsh-superagent is a proactive coding agent for one GitHub repository, packaged as a bundle for [DeepSeek Harness](https://www.deepseek.com/en/harness/). It listens to GitHub and, optionally, Feishu. When someone allowed asks the agent for work, it opens a work item, works on it in its own agent session and directory, and answers in the original conversation, for example with a pull request. A web panel shows what needs a person.

It is also a way of working with an agent: **take as little human attention as possible, and give as much value as possible.** An agent that can act for a whole team can also waste a whole team's attention, so it acts only when asked or when a rule the team wrote allows it, and speaks only when someone must act or can use a result. [docs/000-philosophy.md](docs/000-philosophy.md) explains the principle and what it asks of the operator.

## Local remediation quarantine — NOT APPROVED

This workspace copy is **disabled for plugin activation**. The main, GitHub and Feishu plugin `apply` functions unconditionally reject before reading the host/configuration or registering effects. There is no environment, configuration, test-mode or caller-supplied approval override. The main entry does not load its stateful Runtime on this rejected path.

This prevents accidental activation through these three normal plugin entries only. It is **not** Host integration, an OS sandbox, a global tool gate, or a defense against direct library imports (`Runtime`, `Sessions`, `Commands`, etc.), direct calls to publicly exported source helpers (`githubKind`, `feishuKind`, `backfillChat`, `pollThreads`, etc.), or source modification. Bundle patch/preset installation is outside the `apply` guard; refusing activation does not roll back those installation effects. Existing domain/runtime tests deliberately keep using synthetic fixtures directly; their success does not release this quarantine. Legacy tests that still demand successful `apply` activation remain incompatible with the new quarantine: they are retained and reported as failures, not skipped or given a test-mode bypass.

Host Task Board remains the only Task/Run authority. Before release, the prototype's independent Ticket/execution state needs a reviewed Host adapter with trusted activation, Grant/epoch/lease fencing, cost/concurrency enforcement, cancellation ACK and independently verified worker isolation. No P3/P4 approval or P5 start is implied. See the [local integration gate](<src/host-integration-gate.ts>) and [second-round remediation report](<../../docs/security/Host接入与worker隔离-2026-11-13.md>).

The upstream setup instructions below are retained as reference, **not permission to install or enable this quarantined copy**. Do not edit out the guard just to complete setup.

## Setup (upstream reference; activation blocked)

Setup has many steps, so an agent does it with you. Ask your coding agent:

> Read SETUP.md in this repository and set up dsh-superagent with me.

It asks one short question at a time, shows the full plan once, and then installs and configures everything. [SETUP.md](SETUP.md) is what it follows.

## Documentation

Read the numbered documents in order; each builds only on the ones before it.

- [000 Philosophy](docs/000-philosophy.md)
- [001 Domain model](docs/001-domain.md)
- [002 Authorization](docs/002-authorization.md)
- [003 Execution](docs/003-execution.md)
- [004 Prompts](docs/004-prompts.md)
- [005 Panel](docs/005-panel.md)
- [006 Deployment](docs/006-deployment.md): manual setup, configuration, upgrades and troubleshooting
- [007 Architecture](docs/007-architecture.md)
- [008 Cookbook](docs/008-cookbook.md): adding a Source

## Development

`pnpm check` runs the typecheck, the tests and the build.

## License

[MIT](LICENSE)
