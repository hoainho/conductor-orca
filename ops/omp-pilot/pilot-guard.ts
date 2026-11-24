// Scoped item-24 pilot guard for OMP 19.1.0. Loaded only via `omp --no-extensions -e <this file>`.
// Fail closed: without a valid OMP_PILOT_POLICY file every sub-agent spawn and every sub-agent tool call is blocked.
// Policy JSON: {root, events_path, max_children, parent_tools[], children: {<id>: {agent, selector, scope[]}}}
// tool_call + before_subagent_spawn are the enforcement points. Their coverage is proven by tests/test_omp_pilot.py
// (offline mock provider): task.speculativeLaunch stays false because speculative launches bypass tool_call.
import * as fs from "node:fs";
import * as path from "node:path";

const CHILD_TOOLS = new Set(["read", "grep", "glob", "yield"]);
const PATH_TOOLS = new Set(["read", "grep", "glob"]);
const SELECTOR_SUFFIX = /:(raw|[0-9][0-9,+:raw-]*)$/;

type Child = { agent: string; selector: string; scope: string[] };
type Policy = { root: string; events_path: string; max_children: number; parent_tools: string[]; children: Record<string, Child> };

function loadPolicy(): Policy | null {
	try {
		const file = process.env.OMP_PILOT_POLICY;
		if (!file) return null;
		const raw = JSON.parse(fs.readFileSync(file, "utf8"));
		if (typeof raw.root !== "string" || !path.isAbsolute(raw.root) || typeof raw.children !== "object") return null;
		if (!Array.isArray(raw.parent_tools) || typeof raw.events_path !== "string") return null;
		return { ...raw, root: fs.realpathSync(raw.root) } as Policy;
	} catch {
		return null;
	}
}

const policy = loadPolicy();
const spawned = new Set<string>();

function record(entry: Record<string, unknown>) {
	if (!policy) return;
	try {
		fs.appendFileSync(policy.events_path, JSON.stringify({ ts: Date.now(), ...entry }) + "\n");
	} catch {
		// Evidence write failure must not widen authority; the runner treats a missing record as unsettled.
	}
}

function within(base: string, candidate: string): boolean {
	return candidate === base || candidate.startsWith(base + path.sep);
}

/** Every `;`-separated path term must be a relative term, free of URLs, `..`, braces/brackets, `.git`/`.omp`, whose
 *  static prefix (before the first `*`/`?`) resolves, symlinks included, inside one of the assigned scope paths. */
export function pathAllowed(root: string, scope: string[], value: unknown): string | null {
	if (typeof value !== "string" || value === "" || value.length > 400) return "path is required (short string)";
	const scopes = scope.map(s => path.resolve(root, s));
	for (const rawTerm of value.split(";")) {
		const term = rawTerm.trim().replace(SELECTOR_SUFFIX, "");
		const bad = () => `path term ${JSON.stringify(rawTerm)} is not an in-scope relative path`;
		if (!term || /[\\~{}[\]$]|:\/\/|^\/|^!|\0|\.\./.test(term) || /^[A-Za-z]:/.test(term)) return bad();
		if (term.split("/").some(seg => seg === ".git" || seg === ".omp")) return bad();
		const star = term.search(/[*?]/);
		const staticPart = star === -1 ? term : term.slice(0, star).includes("/") ? term.slice(0, term.slice(0, star).lastIndexOf("/")) : "";
		const resolved = path.resolve(root, staticPart || ".");
		if (!within(root, resolved) || !scopes.some(s => within(s, resolved))) return bad();
		let real = resolved;
		try {
			real = fs.realpathSync(resolved);
		} catch {
			// A path that does not exist cannot be a symlink escape; the read simply fails.
		}
		const realScopes = scopes.map(s => {
			try {
				return fs.realpathSync(s);
			} catch {
				return s;
			}
		});
		if (!within(root, real) || !realScopes.some(s => within(s, real))) return bad();
	}
	return null;
}

function parentCall(event: any) {
	const deny = (reason: string) => {
		record({ ev: "parent_tool_denied", tool: event.toolName, reason });
		return { block: true, reason: `pilot guard: ${reason}` };
	};
	if (!policy!.parent_tools.includes(event.toolName)) return deny(`parent tool ${event.toolName} is not permitted`);
	if (PATH_TOOLS.has(event.toolName) || event.toolName === "write") {
		const bad = pathAllowed(policy!.root, ["."], event.input?.path);
		if (bad) return deny(bad);
	}
	if (event.toolName !== "task") return undefined;
	const input = event.input ?? {};
	const items: any[] = Array.isArray(input.tasks) ? input.tasks : [];
	if (items.length === 0 || items.length > policy!.max_children) return deny("task call must carry 1..max_children items");
	const names = new Set<string>();
	for (const item of items) {
		const child = policy!.children[item?.name];
		if (!child || names.has(item.name)) return deny(`task item name ${JSON.stringify(item?.name)} is not a unique assigned child id`);
		names.add(item.name);
		if (item.agent !== child.agent) return deny(`task item ${item.name} must use agent ${child.agent}`);
		for (const key of Object.keys(item))
			if (!["name", "agent", "task", "solutionSpace"].includes(key)) return deny(`task item field ${key} is not permitted`);
	}
	for (const key of Object.keys(input)) if (!["context", "tasks"].includes(key)) return deny(`task field ${key} is not permitted`);
	return undefined;
}

export default function (pi: any) {
	pi.on("before_subagent_spawn", async (event: any, ctx: any) => {
		const deny = (reason: string) => {
			record({ ev: "spawn_denied", agent: event.agent, spawnKey: event.spawnKey, reason });
			return { block: true, reason: `pilot guard: ${reason}` };
		};
		if (!policy) return deny("no valid pilot policy loaded");
		if (ctx.agent?.kind !== "main") return deny("only the pilot parent may spawn");
		if (event.invocationKind !== "task") return deny(`invocation ${event.invocationKind} is not permitted`);
		const child = policy.children[event.spawnKey];
		if (!child) return deny(`spawn name ${JSON.stringify(event.spawnKey)} is not an assigned child id`);
		if (event.agent !== child.agent) return deny(`agent ${event.agent} is not assigned to ${event.spawnKey}`);
		if (spawned.has(event.spawnKey)) return deny(`${event.spawnKey} was already spawned`);
		if (spawned.size >= policy.max_children) return deny("child cap reached");
		const patterns: string[] = Array.isArray(event.patterns) ? event.patterns : [];
		if (patterns.length !== 1 || patterns[0] !== child.selector)
			return deny(`model patterns ${JSON.stringify(patterns)} are not the pinned ${child.selector}`);
		spawned.add(event.spawnKey);
		record({ ev: "spawn_allowed", agent: event.agent, spawnKey: event.spawnKey, selector: child.selector });
	});

	pi.on("tool_call", async (event: any, ctx: any) => {
		if (!policy) return { block: true, reason: "pilot guard: no valid policy" };
		if (ctx.agent?.kind === "main") return parentCall(event);
		const deny = (reason: string) => {
			record({ ev: "tool_denied", child: ctx.agent?.id, tool: event.toolName, reason });
			return { block: true, reason: `pilot guard: ${reason}` };
		};
		const child = policy.children[ctx.agent?.id];
		if (!child || child.agent !== ctx.agent?.name) return deny("sub-agent is not an assigned pilot child");
		if (!CHILD_TOOLS.has(event.toolName)) return deny(`tool ${event.toolName} is not permitted for read-only children`);
		if (PATH_TOOLS.has(event.toolName)) {
			const bad = pathAllowed(policy.root, child.scope, event.input?.path);
			if (bad) return deny(bad);
		}
		record({ ev: "tool_allowed", child: ctx.agent.id, tool: event.toolName });
	});
}
