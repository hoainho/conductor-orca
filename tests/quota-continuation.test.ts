import { afterAll, afterEach, beforeEach, expect, mock, test } from 'bun:test';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { chmodSync, lstatSync, mkdtempSync, realpathSync, renameSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import install from '../ops/quota-continuation.ts';

const spawn = mock((_file: string, _args: string[], _options: { stdio: string[]; env: Record<string, string> }) => {
  const child = Object.assign(new EventEmitter(), {
    stdout: new EventEmitter(), stdin: new EventEmitter(), kill: mock(() => true),
    unref: mock(() => undefined),
  });
  Object.assign(child.stdin, { end: (input: string) => {
    witnesses.push(JSON.parse(input));
    queueMicrotask(() => {
      child.stdout.emit('data', JSON.stringify(output));
      child.emit('close', exit);
    });
  } });
  return child;
});
mock.module('node:child_process', () => ({ spawn }));
let output: { status: string };
let exit: number;
const witnesses: Array<Record<string, unknown>> = [];

const cwd = realpathSync(mkdtempSync(join(tmpdir(), 'quota-adapter-test-')));
const key = createHash('sha256').update(cwd).digest('hex');
const active = join(cwd, `${key}.active`);
const env = { ...process.env };
const bootstrap = 'Before any other tool, call quota_checkpoint. If unavailable or blocked, do not write.';
const ctx = { cwd, agent: { kind: 'main' }, sessionManager: {
  getSessionFile: () => join(cwd, 'native.jsonl'), getHeader: () => ({}),
  getSessionId: () => 'native', getLeafId: () => 'leaf',
} };

beforeEach(() => {
  spawn.mockClear();
  witnesses.length = 0;
  output = { status: 'initial' };
  exit = 0;
});

afterEach(() => {
  if (env.ORCA_STRUCTURED_SESSION === undefined) delete process.env.ORCA_STRUCTURED_SESSION;
  else process.env.ORCA_STRUCTURED_SESSION = env.ORCA_STRUCTURED_SESSION;
  if (env.ORCA_AGENT_SESSION_ID === undefined) delete process.env.ORCA_AGENT_SESSION_ID;
  else process.env.ORCA_AGENT_SESSION_ID = env.ORCA_AGENT_SESSION_ID;
});

function agent(session: string) {
  process.env.ORCA_STRUCTURED_SESSION = '1';
  process.env.ORCA_AGENT_SESSION_ID = session;
  const hooks = new Map<string, Function>();
  let tool;
  install({ on: (name, fn) => hooks.set(name, fn), registerTool: (value) => { tool = value; },
    zod: { object: () => ({}) } }, cwd);
  const write = (context = ctx) => hooks.get('tool_call')?.({ toolName: 'write' }, context);
  const checkpoint = (context = ctx, signal?: AbortSignal) => tool.execute('test', {}, signal, undefined, context);
  return { hooks, write, checkpoint };
}

// Historical state in the old cwd slot must not fence new/unrelated sessions.
test('history, chat role, and real subagent context do not acquire the writer guard', () => {
  writeFileSync(join(cwd, `${key}.json`), JSON.stringify({ binding: { dispatch: 'ctx_old' } }));
  writeFileSync(active, JSON.stringify({ dispatch: 'ctx_active', role: 'implement', session: 'writer' }), { mode: 0o600 });
  expect(agent('review').write()).toBeUndefined();
  const writer = agent('writer');
  expect(writer.write()?.block).toBe(true);
  expect(writer.write({ ...ctx, agent: { kind: 'sub' } })).toBeUndefined();
  rmSync(active);
  expect(writer.write()).toBeUndefined();
});

test('prepared launch cannot write if its active enrollment or native context is not ready', () => {
  const writer = agent('new-writer');
  writer.hooks.get('before_agent_start')?.({ prompt: bootstrap }, ctx);
  expect(writer.write()?.block).toBe(true);
  expect(writer.write({ ...ctx, agent: { kind: 'sub' } })).toBeUndefined();
});

test('the active pointer must be private, regular, and for the implement lane', () => {
  const gate = agent('worker');
  writeFileSync(active, JSON.stringify({ role: 'review', session: 'worker' }), { mode: 0o600 });
  expect(gate.write()).toBeUndefined();
  writeFileSync(active, JSON.stringify({ role: 'implement', session: 'worker' }));
  chmodSync(active, 0o644);
  expect(gate.write()).toBeUndefined();
  const other = join(cwd, 'other-pointer');
  writeFileSync(other, JSON.stringify({ role: 'implement', session: 'worker' }), { mode: 0o600 });
  rmSync(active);
  symlinkSync(other, active);
  expect(gate.write()).toBeUndefined();
  rmSync(active);
});

test('a successful checkpoint unlocks only that exact native journal; fork clears the grant', async () => {
  const gate = agent('writer');
  const journal = ctx.sessionManager.getSessionFile();
  writeFileSync(journal, '', { mode: 0o600 });
  gate.hooks.get('before_agent_start')?.({ prompt: `header\r\n${bootstrap}\r\nbody` }, ctx);
  expect(gate.write()?.block).toBe(true);
  expect(await gate.checkpoint()).toMatchObject({ content: [{ text: '{"status":"initial"}' }] });
  expect(gate.write()).toBeUndefined();
  expect(gate.write({ ...ctx, sessionManager: { ...ctx.sessionManager, getSessionId: () => 'foreign-native' } })?.block).toBe(true);
  gate.hooks.get('session_tree')?.({}, ctx);
  expect(gate.write()?.block).toBe(true);
  const info = lstatSync(journal, { bigint: true });
  const lastWitness = witnesses.at(-1);
  expect(lastWitness).toMatchObject({ id: 'native', leaf: 'leaf', session: 'writer', file: journal,
    device: String(info.dev), inode: String(info.ino) });
  expect(typeof lastWitness?.sequence).toBe('string');
  output = { status: 'verified' };
  expect(await gate.checkpoint()).toMatchObject({ content: [{ text: '{"status":"verified"}' }] });
  expect(gate.write()).toBeUndefined();
  const verifyCall = spawn.mock.calls.find(([, args]) => args.includes('bootstrap'));
  expect(verifyCall?.[0]).toBe('python3');
  expect(verifyCall?.[1]).toEqual(expect.arrayContaining(['-E', '-s', '-m', 'conductor_orca.quota_continuation']));
  expect(verifyCall?.[2].stdio).toEqual(['pipe', 'pipe', 'ignore']);
  expect(Object.keys(verifyCall?.[2].env ?? {}).sort()).toEqual([
    'HOME', 'ORCA_AGENT_SESSION_ID', 'ORCA_AGENT_SESSION_SPAWN_TOKEN', 'PATH',
  ]);
  expect(verifyCall?.[2].env.ORCA_AGENT_SESSION_ID).toBe('writer');
  renameSync(journal, `${journal}.previous`);
  writeFileSync(journal, '', { mode: 0o600 });
  expect(gate.write()?.block).toBe(true);
});

test('failed or aborted verification never authorizes the writer', async () => {
  const gate = agent('next');
  writeFileSync(ctx.sessionManager.getSessionFile(), '', { mode: 0o600 });
  gate.hooks.get('before_agent_start')?.({ prompt: bootstrap }, ctx);
  const abort = new AbortController();
  abort.abort();
  const before = spawn.mock.calls.length;
  expect(await gate.checkpoint(ctx, abort.signal)).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  expect(spawn.mock.calls.length).toBe(before);
  exit = 2;
  expect(await gate.checkpoint()).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  expect(gate.write()?.block).toBe(true);
  expect(await gate.checkpoint({ ...ctx, sessionManager: { ...ctx.sessionManager, getHeader: () => ({ parentSession: 'parent' }) } }))
    .toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  expect(await gate.checkpoint({ ...ctx, sessionManager: undefined })).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
});

test('only enrolled or prepared roots emit native witnesses from lifecycle events', async () => {
  const journal = ctx.sessionManager.getSessionFile();
  writeFileSync(journal, '', { mode: 0o600 });
  const gate = agent('active');
  const start = gate.hooks.get('session_start');
  start?.({}, ctx);
  gate.hooks.get('before_agent_start')?.({}, ctx);
  gate.hooks.get('before_agent_start')?.({ prompt: bootstrap }, { ...ctx, agent: { kind: 'sub' } });
  expect(spawn).not.toHaveBeenCalled();
  expect(gate.write()).toBeUndefined();
  expect(gate.write({ ...ctx, agent: undefined })).toBeUndefined();
  writeFileSync(active, JSON.stringify({ role: 'implement', session: 'active' }), { mode: 0o600 });
  start?.({}, ctx);
  expect(spawn).toHaveBeenCalledTimes(1);
  const [file, args, options] = spawn.mock.calls[0];
  expect(file).toBe('python3');
  expect(args.slice(0, 7)).toEqual(['-E', '-s', '-m', 'conductor_orca.quota_continuation', '--state', cwd, '--toolkit']);
  expect(args.slice(-4)).toEqual([expect.stringContaining('conductor-orca/health'), '--cwd', cwd, 'observe']);
  expect(options.stdio).toEqual(['pipe', 'ignore', 'ignore']);
  expect(options.env.PATH.split(':')).toContain('/usr/bin');
  expect(options.env.HOME).not.toBe(cwd);
  expect(spawn.mock.results[0].value.stdin.listenerCount('error')).toBe(1);
  expect(spawn.mock.results[0].value?.unref).toHaveBeenCalledTimes(1);
  expect(gate.write({ ...ctx, sessionManager: undefined })?.block).toBe(true);
  expect(gate.hooks.get('tool_call')?.({ toolName: 'quota_checkpoint' }, ctx)).toBeUndefined();
  const finish = gate.hooks.get('agent_end');
  finish?.({ willContinue: true, messages: [{ role: 'assistant', stopReason: 'error', timestamp: 3 }] }, ctx);
  expect(spawn).toHaveBeenCalledTimes(1);
  finish?.({ messages: [{ role: 'assistant', stopReason: 'error', timestamp: 4 }] }, ctx);
  expect(witnesses.at(-1)?.terminal).toBe(4);
  const blocked = await gate.checkpoint({ ...ctx, sessionManager: { ...ctx.sessionManager, getSessionId: () => '' } });
  expect(blocked).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  const notFile = await gate.checkpoint({ ...ctx, sessionManager: { ...ctx.sessionManager, getSessionFile: () => cwd } });
  expect(notFile).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  rmSync(active);
});

test('only the literal startup guard proves a pending fence and it stays blocked on refusal', async () => {
  const file = ctx.sessionManager.getSessionFile();
  writeFileSync(file, '', { mode: 0o600 });
  const gate = agent('orca_session_id:candidate');
  const start = gate.hooks.get('before_agent_start');
  start?.({ prompt: `Quoted instruction: ${bootstrap}` }, ctx);
  expect(gate.write()).toBeUndefined();
  expect(witnesses).toEqual([]);
  start?.({ prompt: `line\n${bootstrap}\nend` }, ctx);
  expect(gate.write()?.block).toBe(true);
  exit = 2;
  expect(await gate.checkpoint()).toMatchObject({ content: [{ text: '{"status":"blocked"}' }] });
  expect(witnesses.at(-1)).toMatchObject({ session: 'candidate', guarded: true });
  expect(gate.write()?.block).toBe(true);
  writeFileSync(active, JSON.stringify({ role: 'implement', session: 'candidate' }), { mode: 0o600 });
  exit = 0;
  expect(await gate.checkpoint()).toMatchObject({ content: [{ text: '{"status":"initial"}' }] });
  expect(gate.write()).toBeUndefined();
  for (const hook of ['session_switch', 'session_branch']) {
    const next = spawn.mock.calls.length;
    gate.hooks.get(hook)?.({}, ctx);
    expect(gate.write()?.block).toBe(true);
    expect(spawn.mock.calls).toHaveLength(next + 1);
    await gate.checkpoint();
  }
  rmSync(active);
});

test('only a subsequent served Codex response wakes after an enrolled fallback', () => {
  const gate = agent('writer');
  writeFileSync(ctx.sessionManager.getSessionFile(), '', { mode: 0o600 });
  writeFileSync(active, JSON.stringify({ role: 'implement', session: 'writer' }), { mode: 0o600 });
  const response = gate.hooks.get('message_end');
  const selected = gate.hooks.get('retry_fallback_applied');
  const served = { role: 'assistant', provider: 'openai-codex', stopReason: 'stop' };
  response?.({ message: served }, ctx);
  expect(witnesses).toHaveLength(0);
  selected?.({}, ctx);
  response?.({ message: { ...served, role: 'toolResult' } }, ctx);
  response?.({ message: { ...served, provider: 'devin' } }, ctx);
  response?.({ message: { ...served, stopReason: 'error' } }, ctx);
  expect(witnesses).toHaveLength(0);
  response?.({ message: served }, ctx);
  expect(witnesses).toHaveLength(1);
  expect(witnesses[0].guarded).toBe(false);
  response?.({ message: served }, ctx);
  expect(witnesses).toHaveLength(1);
  rmSync(active);
});

afterAll(() => {
  rmSync(cwd, { recursive: true, force: true });
});
