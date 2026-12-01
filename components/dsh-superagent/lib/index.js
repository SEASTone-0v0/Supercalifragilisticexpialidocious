import { H as hostIntegrationStatus, U as requireApprovedHostIntegration, V as HostIntegrationNotApproved, a as latestReport, c as readUntil, d as threadKey, f as ticketOutcome, i as latestAssignment, l as runningAssignment, m as Config, n as followupOwners, o as liveTicket, p as waitsForPerson, r as isoTime, s as reached, t as key, u as settled, v as machineOf } from "./ids-C4D0kDgN.js";
import { a as canRetry, c as UserError, i as said, n as REASONS, o as ticketStage, r as reasonText, s as USER_ERRORS, t as Engine } from "./engine-EUgbJfBV.js";
//#region src/core/memory.ts
/** In-memory repository implementation for testing and ephemeral engine instances. */
const clone = (value) => structuredClone(value);
/**
* In-memory implementation of the Repositories port backed by cloned Map entries so caller mutations do not affect stored state.
* Provides snapshot-based atomic rollback and matches the ordering semantics of the SQLite store for Engine tests.
*/
var MemoryRepositories = class {
	triggerRows = /* @__PURE__ */ new Map();
	dispositions = /* @__PURE__ */ new Map();
	threadRows = /* @__PURE__ */ new Map();
	ticketRows = /* @__PURE__ */ new Map();
	decisionRows = /* @__PURE__ */ new Map();
	atomic(work) {
		const maps = [
			this.triggerRows,
			this.dispositions,
			this.threadRows,
			this.ticketRows,
			this.decisionRows
		];
		const snapshot = maps.map((map) => new Map(map));
		try {
			return work();
		} catch (error) {
			maps.forEach((map, index) => {
				map.clear();
				for (const [id, value] of snapshot[index]) map.set(id, value);
			});
			throw error;
		}
	}
	triggers = {
		get: (id) => clone(this.triggerRows.get(id)),
		save: (trigger) => {
			this.triggerRows.set(trigger.id, clone(trigger));
		},
		disposition: (id) => clone(this.dispositions.get(id)),
		saveDisposition: (id, value) => {
			this.dispositions.set(id, clone(value));
		}
	};
	threads = {
		get: (key) => clone(this.threadRows.get(key)),
		save: (thread) => {
			this.threadRows.set(thread.key, clone(thread));
		},
		list: () => [...this.threadRows.values()].map(clone),
		active: () => this.threads.list().filter((thread) => thread.pending.length > 0 || thread.evaluating !== void 0)
	};
	tickets = {
		get: (id) => clone(this.ticketRows.get(id)),
		save: (ticket) => {
			this.ticketRows.set(ticket.id, clone(ticket));
		},
		/** Newest first, matching the SQLite Store's order. */
		list: () => [...this.ticketRows.values()].reverse().map(clone),
		open: () => this.tickets.list().filter((ticket) => !ticket.ended),
		active: () => this.tickets.list().filter((ticket) => ticket.undelivered.length > 0 || ["pending", "running"].includes(latestAssignment(ticket)?.state ?? ""))
	};
	decisions = {
		get: (id) => clone(this.decisionRows.get(id)),
		save: (decision) => {
			this.decisionRows.set(decision.id, clone(decision));
		},
		byThread: (key) => [...this.decisionRows.values()].filter((decision) => decision.threadKey === key).map(clone)
	};
};
//#endregion
//#region src/index.ts
const name = "dsh-superagent";
const inject = [
	"agents",
	"sessionController",
	"sessionPersistence",
	"workspaceRegistry",
	"permissionPresets",
	"tools",
	"systemPrompt",
	"skills",
	"webServer",
	"llm",
	"subprocess"
];
async function apply(ctx, config) {
	requireApprovedHostIntegration("main");
	const { Runtime } = await import("./runtime-CojeX5JM.js");
	const machine = machineOf(config);
	ctx.inject(["settings"], (child) => {
		child.effect(() => child.settings.configure({ auto: false }, ctx.fiber));
	});
	const restart = () => {
		ctx.fiber.restart().then(() => {
			ctx.get("settings")?.describe();
		}).catch((error) => {
			ctx.logger.error("dsh-superagent restart failed: %s", String(error));
		});
	};
	const runtime = new Runtime(ctx, machine, restart);
	ctx.effect(() => async () => {
		await runtime.stop();
	});
	await runtime.ready;
	ctx.logger.info(runtime.configured() ? "dsh-superagent ready; the Superagent sidebar entry opens the management panel" : `dsh-superagent is waiting for setup: ${runtime.setupProblem?.detail ?? ""}`);
}
//#endregion
export { Config, Engine, HostIntegrationNotApproved, MemoryRepositories, REASONS, USER_ERRORS, UserError, apply, canRetry, followupOwners, hostIntegrationStatus, inject, isoTime, key, latestAssignment, latestReport, liveTicket, name, reached, readUntil, reasonText, runningAssignment, said, settled, threadKey, ticketOutcome, ticketStage, waitsForPerson };
