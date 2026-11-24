// Scoped item-24 pilot guard for OMP 19.1.0. Loaded only via `omp --no-extensions -e <this file>`.
// Fail closed: without a valid OMP_PILOT_POLICY file every sub-agent spawn and every sub-agent tool call is blocked.
// Policy JSON: {root, events_path, max_children, parent_tools[], children: {<id>: {agent, selector, scope[], write[]}}}
// One task = one shared worktree (`root`, canonical). Children read inside `scope` and may write only inside their own
// disjoint `write` paths; the parent reads/writes anywhere in `root` except a child's write paths and .git/.omp.
// tool_call + before_subagent_spawn are the enforcement points. Their coverage is proven by tests/test_omp_pilot.py
// (offline mock provider): task.speculativeLaunch stays false because speculative launches bypass tool_call.
//
// Limit (not hidden): the decision here and the native tool's own open() are two syscalls. A same-UID process outside
// this guard that swaps a path between them is not stopped; sessions here have no symlink-creating tool and the runner
// refuses symlinks inside write scopes, but that is mitigation, not atomicity. See docs/omp-pilot.md "Missing authority".
import * as fs from "node:fs";
import * as path from "node:path";

const READ_TOOLS = new Set(["read", "grep", "glob"]);
const SELECTOR_SUFFIX = /:(raw|[0-9][0-9,+:raw-]*)$/;
const MAX_WRITE_BYTES = 1 << 20;
const WALK_LIMIT = 5000;

// Exact native 19.1.0 input schemas (additionalProperties: false). Anything else is an unknown shape and is denied.
const SHAPES: Record<string, Record<string, string>> = {
	read: { path: "string" },
	grep: { pattern: "string", path: "string", case: "boolean", gitignore: "boolean", skip: "number|null" },
	glob: { path: "string", hidden: "boolean", gitignore: "boolean", limit: "integer" },
	write: { path: "string", content: "string" },
};
const REQUIRED: Record<string, string[]> = { read: ["path"], grep: ["pattern", "path"], glob: ["path"], write: ["path", "content"] };

type Child = { agent: string; selector: string; scope: string[]; write: string[] };
type Policy = { root: string; events_path: string; max_children: number; parent_tools: string[]; children: Record<string, Child> };

function typeOk(value: unknown, kind: string): boolean {
	return kind.split("|").some(k => (k === "null" ? value === null : k === "integer" ? Number.isInteger(value) : typeof value === k));
}

/** Strict structured-input check: known tool, known fields only, right types, required fields present. */
export function shapeError(tool: string, input: unknown): string | null {
	const shape = SHAPES[tool];
	if (!shape) return `tool ${tool} has no approved input shape`;
	if (input === null || typeof input !== "object" || Array.isArray(input)) return `${tool} input must be an object`;
	const record = input as Record<string, unknown>;
	for (const key of Object.keys(record)) {
		if (!(key in shape)) return `${tool} field ${JSON.stringify(key)} is not permitted`;
		if (!typeOk(record[key], shape[key])) return `${tool} field ${key} must be ${shape[key]}`;
	}
	for (const key of REQUIRED[tool]) if (!(key in record)) return `${tool} requires ${key}`;
	return null;
}

function realOrNull(p: string): string | null {
	try {
		return fs.realpathSync(p);
	} catch {
		return null;
	}
}

/** Canonical identity of a path that may not exist yet: realpath of the deepest existing ancestor + the rest. */
function canonical(p: string): string {
	let head = p;
	const tail: string[] = [];
	for (;;) {
		const real = realOrNull(head);
		if (real !== null) return tail.length ? path.join(real, ...tail.reverse()) : real;
		const parent = path.dirname(head);
		if (parent === head) return p;
		tail.push(path.basename(head));
		head = parent;
	}
}

function loadPolicy(): Policy | null {
	try {
		const file = process.env.OMP_PILOT_POLICY;
		if (!file) return null;
		const raw = JSON.parse(fs.readFileSync(file, "utf8"));
		if (typeof raw.root !== "string" || !path.isAbsolute(raw.root) || typeof raw.children !== "object") return null;
		if (!Array.isArray(raw.parent_tools) || typeof raw.events_path !== "string") return null;
		const root = fs.realpathSync(raw.root);
		const owners: [string, string][] = [];
		for (const [id, child] of Object.entries(raw.children as Record<string, { scope?: unknown; write?: unknown }>)) {
			if (!Array.isArray(child?.scope) || !Array.isArray(child?.write)) return null;
			for (const w of child.write as unknown[]) {
				const target = path.resolve(root, String(w));
				for (const [other, theirs] of owners)
					if (other !== id && (within(theirs, target) || within(target, theirs))) return null; // overlapping write scopes
				owners.push([id, target]);
			}
		}
		return { ...raw, root } as Policy;
	} catch {
		return null;
	}
}

const policy = loadPolicy();
const spawned = new Set<string>();
const writers = new Map<string, string>(); // canonical file -> first agent that was admitted to write it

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

/** True when a directory tree under `dir` holds a symlink whose target leaves `allowed` (or the walk is too large). */
function escapingLink(dir: string, allowed: string[]): string | null {
	let visited = 0;
	const stack = [dir];
	while (stack.length) {
		const current = stack.pop()!;
		let entries: fs.Dirent[];
		try {
			entries = fs.readdirSync(current, { withFileTypes: true });
		} catch {
			continue;
		}
		for (const entry of entries) {
			if (++visited > WALK_LIMIT) return "directory is too large to verify symlink-free";
			const full = path.join(current, entry.name);
			if (entry.isSymbolicLink()) {
				const target = realOrNull(full);
				if (target === null || !allowed.some(a => within(a, target))) return `symlink ${path.relative(dir, full)} leaves the assigned scope`;
			} else if (entry.isDirectory()) stack.push(full);
		}
	}
	return null;
}

/** Every `;`-separated path term must be a relative term, free of URLs, alternate-source selectors, `..`, braces/brackets,
 *  `.git`/`.omp`, whose static prefix resolves (symlinks in every existing ancestor and the leaf included) inside one of
 *  the assigned scope paths. With `write`, the resolved leaf must not be a symlink and every term is a single file path.
 *  Returns the canonical target (writes) or null; throws a string reason on denial via the `{error}` result. */
export function pathCheck(root: string, scope: string[], value: unknown, write = false): { error: string | null; real: string | null } {
	const fail = (error: string) => ({ error, real: null });
	if (typeof value !== "string" || value === "" || value.length > 400) return fail("path is required (short string)");
	const scopes = scope.map(s => path.resolve(root, s));
	if (!scopes.length) return fail("no assigned path scope");
	const realScopes = scopes.map(s => canonical(s));
	let last: string | null = null;
	const terms = value.split(";");
	if (write && terms.length !== 1) return fail("a write takes exactly one path");
	for (const rawTerm of terms) {
		const term = rawTerm.trim().replace(SELECTOR_SUFFIX, "");
		const bad = () => fail(`path term ${JSON.stringify(rawTerm)} is not an in-scope relative path`);
		if (!term || /[\\~{}[\]$]|:|^\/|^!|\0|\.\./.test(term)) return bad();
		if (write && SELECTOR_SUFFIX.test(rawTerm.trim())) return bad();
		if (term.split("/").some(seg => seg === ".git" || seg === ".omp")) return bad();
		const star = term.search(/[*?]/);
		if (write && star !== -1) return bad();
		const staticPart = star === -1 ? term : term.slice(0, star).includes("/") ? term.slice(0, term.slice(0, star).lastIndexOf("/")) : "";
		const resolved = path.resolve(root, staticPart || ".");
		if (!within(root, resolved) || !scopes.some(s => within(s, resolved))) return bad();
		const real = canonical(resolved);
		if (!within(root, real) || !realScopes.some(s => within(s, real))) return bad();
		if (write) {
			try {
				if (fs.lstatSync(resolved).isSymbolicLink()) return bad();
			} catch {
				// a new file: its parent chain was canonicalised above
			}
		} else {
			try {
				if (fs.statSync(real).isDirectory()) {
					const link = escapingLink(real, realScopes);
					if (link) return fail(`${link}; refusing the directory read`);
				}
			} catch {
				// the read simply fails
			}
		}
		last = real;
	}
	return { error: null, real: last };
}

/** Back-compat wrapper used by the read tools. */
export function pathAllowed(root: string, scope: string[], value: unknown): string | null {
	return pathCheck(root, scope, value).error;
}

function claimWrite(agent: string, real: string): string | null {
	const owner = writers.get(real);
	if (owner !== undefined && owner !== agent) return `overlapping write: ${path.relative(policy!.root, real)} is already owned by ${owner}`;
	writers.set(real, agent);
	return null;
}

function parentCall(event: any) {
	const deny = (reason: string) => {
		record({ ev: "parent_tool_denied", tool: event.toolName, reason });
		return { block: true, reason: `pilot guard: ${reason}` };
	};
	if (!policy!.parent_tools.includes(event.toolName)) return deny(`parent tool ${event.toolName} is not permitted`);
	if (READ_TOOLS.has(event.toolName) || event.toolName === "write") {
		const shape = shapeError(event.toolName, event.input);
		if (shape) return deny(shape);
		const check = pathCheck(policy!.root, ["."], event.input.path, event.toolName === "write");
		if (check.error) return deny(check.error);
		if (event.toolName === "write") {
			if (Buffer.byteLength(event.input.content) > MAX_WRITE_BYTES) return deny("write content exceeds 1 MiB");
			for (const [id, child] of Object.entries(policy!.children))
				for (const w of child.write)
					if (within(path.join(policy!.root, w), check.real!)) return deny(`${path.relative(policy!.root, check.real!)} is in the write scope of ${id}`);
			const clash = claimWrite("parent", check.real!);
			if (clash) return deny(clash);
			record({ ev: "write_allowed", agent: "parent", path: path.relative(policy!.root, check.real!) });
		}
		return undefined;
	}
	if (event.toolName !== "task") return deny(`parent tool ${event.toolName} has no approved input shape`);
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
		const writes = child.write.length > 0;
		const allowedTool = event.toolName === "yield" || READ_TOOLS.has(event.toolName) || (event.toolName === "write" && writes);
		if (!allowedTool) return deny(`tool ${event.toolName} is not permitted for this child`);
		if (event.toolName === "yield") return record({ ev: "tool_allowed", child: ctx.agent.id, tool: "yield" });
		const shape = shapeError(event.toolName, event.input);
		if (shape) return deny(shape);
		if (event.toolName === "write") {
			const check = pathCheck(policy.root, child.write, event.input.path, true);
			if (check.error) return deny(check.error);
			if (Buffer.byteLength(event.input.content) > MAX_WRITE_BYTES) return deny("write content exceeds 1 MiB");
			const clash = claimWrite(ctx.agent.id, check.real!);
			if (clash) return deny(clash);
			record({ ev: "write_allowed", agent: ctx.agent.id, path: path.relative(policy.root, check.real!) });
		} else {
			const bad = pathCheck(policy.root, [...child.scope, ...child.write], event.input.path);
			if (bad.error) return deny(bad.error);
		}
		record({ ev: "tool_allowed", child: ctx.agent.id, tool: event.toolName });
	});
}
