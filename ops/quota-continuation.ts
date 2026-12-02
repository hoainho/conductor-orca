// Opt-in OMP extension. No routing changes, timers, or owner-facing sends.
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, realpathSync, type BigIntStats } from 'node:fs';
import { userInfo } from 'node:os';
import { dirname, join } from 'node:path';

const toolkit = dirname(dirname(realpathSync(import.meta.path)));
const home = userInfo().homedir;
const health = join(home, 'orca/workspaces/conductor-orca/health');
const bootstrapLine = 'Before any other tool, call quota_checkpoint. If unavailable or blocked, do not write.';

type Context = {
  cwd: string;
  agent: { kind: 'main' | 'sub' };
  sessionManager?: {
    getSessionFile(): string | undefined;
    getSessionId(): string;
    getLeafId(): string | null;
    getHeader(): { parentSession?: string };
  };
};

type Message = { role?: string; provider?: string; model?: string; stopReason?: string; timestamp?: number };

export default function quotaContinuation(pi, state = join(home, '.conductor/quota-continuation')) {
  const session = process.env.ORCA_AGENT_SESSION_ID?.replace(/^orca_session_id:/, '');
  if (!process.env.ORCA_STRUCTURED_SESSION || !session) return;
  let unlocked: string | undefined;
  let fallback = false;
  let prepared = false;

  function context(ctx: Context) {
    if (ctx.agent?.kind !== 'main' || ctx.sessionManager?.getHeader()?.parentSession) return;
    const cwd = realpathSync(ctx.cwd);
    const key = createHash('sha256').update(cwd).digest('hex');
    const pointer = join(state, `${key}.active`);
    let enrolled = false;
    try {
      const info = lstatSync(pointer);
      if (info.isFile() && info.uid === process.getuid?.() && !(info.mode & 0o077)) {
        const active = JSON.parse(readFileSync(pointer, 'utf8'));
        enrolled = active.role === 'implement' && active.session === session;
      }
    } catch (error) {
      if (!(error instanceof Error && 'code' in error && error.code === 'ENOENT')) throw error;
    }
    return { cwd, enrolled };
  }

  function nativeJournal(manager: NonNullable<Context['sessionManager']>) {
    const journal = manager.getSessionFile();
    if (!journal) return;
    let file: string, info: BigIntStats;
    try {
      file = realpathSync(journal);
      info = lstatSync(file, { bigint: true });
    } catch (error) {
      if (error instanceof Error && 'code' in error && error.code === 'ENOENT') return;
      throw error;
    }
    const id = manager.getSessionId();
    if (!id || !info.isFile()) return;
    return { id, file, device: String(info.dev), inode: String(info.ino) };
  }

  function invoke(operation: 'observe' | 'bootstrap', ctx: Context, terminal?: number) {
    const c = context(ctx);
    const manager = ctx.sessionManager;
    if (!c || !manager || (!c.enrolled && !prepared)) return;
    const native = nativeJournal(manager);
    if (!native) return;
    const args = ['-E', '-s', '-m', 'conductor_orca.quota_continuation', '--state', state,
      '--toolkit', toolkit, '--health', health, '--cwd', c.cwd, operation];
    const env = {
      HOME: home,
      PATH: '/opt/homebrew/bin:/Library/Frameworks/Python.framework/Versions/3.12/bin:/usr/bin:/bin',
      ORCA_AGENT_SESSION_ID: process.env.ORCA_AGENT_SESSION_ID,
      ORCA_AGENT_SESSION_SPAWN_TOKEN: process.env.ORCA_AGENT_SESSION_SPAWN_TOKEN,
    };
    const child = spawn('python3', args, { cwd: toolkit, env,
      stdio: ['pipe', operation === 'observe' ? 'ignore' : 'pipe', 'ignore'] });
    child.stdin?.on('error', () => {}); // Rejection in the child must not interrupt the OMP turn.
    child.stdin?.end(JSON.stringify({ session, ...native, leaf: manager.getLeafId(),
      sequence: String(process.hrtime.bigint()), terminal, guarded: prepared }));
    return { child, native: JSON.stringify(native) };
  }

  function observe(ctx: Context, terminal?: number) {
    const job = invoke('observe', ctx, terminal);
    job?.child.on('error', () => {}); // OMP continues; the next lifecycle event replays the journal.
    job?.child.unref();
  }

  pi.on('before_agent_start', (event: { prompt?: string }, ctx: Context) => {
    if (ctx.agent?.kind !== 'main') return;
    prepared ||= event.prompt?.split(/\r?\n/).includes(bootstrapLine) === true;
    observe(ctx);
  });
  pi.on('session_start', (_event, ctx: Context) => observe(ctx));
  for (const name of ['session_tree', 'session_switch', 'session_branch']) {
    pi.on(name, (_event, ctx: Context) => {
      if (ctx.agent?.kind !== 'main') return;
      unlocked = undefined;
      observe(ctx);
    });
  }
  pi.on('retry_fallback_applied', (_event, ctx: Context) => {
    if (context(ctx)?.enrolled) fallback = true;
  });
  pi.on('message_end', (event: { message?: Message }, ctx: Context) => {
    const m = event.message;
    if (fallback && m?.role === 'assistant' && m.provider === 'openai-codex' && m.stopReason !== 'error') {
      fallback = false;
      observe(ctx);
    }
  });
  pi.on('agent_end', (event: { willContinue?: boolean; messages?: Message[] }, ctx: Context) => {
    if (event.willContinue === true) return;
    const last = event.messages?.findLast(m => m.role === 'assistant');
    observe(ctx, last?.stopReason === 'error' ? last.timestamp : undefined);
  });

  pi.on('tool_call', (event: { toolName: string }, ctx: Context) => {
    const c = context(ctx);
    if (!c || (!c.enrolled && !prepared) || event.toolName === 'quota_checkpoint') return;
    const current = ctx.sessionManager && nativeJournal(ctx.sessionManager);
    if (!current || unlocked !== JSON.stringify(current)) {
      return { block: true, reason: 'Run quota_checkpoint before any other tool in this enrolled task.' };
    }
  });
  pi.registerTool({
    name: 'quota_checkpoint', label: 'Verify quota checkpoint', approval: 'read', loadMode: 'essential',
    description: 'Verify the local Orca writer and recovery checkpoint before using other tools. No files are changed.',
    parameters: pi.zod.object({}),
    async execute(_id, _params, signal, _update, ctx: Context) {
      const job = !signal?.aborted && invoke('bootstrap', ctx);
      const child = job && job.child;
      const { promise, resolve } = Promise.withResolvers<string>();
      if (!child) {
        resolve('');
      } else {
        const abort = () => { child.kill(); };
        signal?.addEventListener('abort', abort, { once: true });
        let output = '';
        child.stdout?.on('data', chunk => { output += String(chunk); });
        child.on('error', () => resolve(''));
        child.on('close', code => {
          signal?.removeEventListener('abort', abort);
          resolve(code === 0 ? output : '');
        });
      }
      const text = await promise;
      const result = text ? JSON.parse(text) : { status: 'blocked' };
      if (job && (result.status === 'initial' || result.status === 'verified')) {
        unlocked = job.native;
        if (result.status === 'verified') observe(ctx);
      }
      return { content: [{ type: 'text', text: JSON.stringify(result) }], details: {} };
    },
  });
}
