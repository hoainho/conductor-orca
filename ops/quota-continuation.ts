// Opt-in OMP extension. No routing changes, timers, or owner-facing sends.
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';

const toolkit = dirname(dirname(realpathSync(import.meta.path)));
const state = process.env.CONDUCTOR_QUOTA_STATE ?? join(homedir(), '.conductor/quota-continuation');
const health = process.env.CONDUCTOR_QUOTA_HEALTH ?? join(homedir(), 'orca/workspaces/conductor-orca/health');

type Context = {
  cwd: string;
  agentKind?: string;
  sessionManager?: { getSessionFile(): string | undefined; getHeader(): { parentSession?: string } };
};

type Message = { role?: string; provider?: string; model?: string; stopReason?: string; timestamp?: number };

export default function quotaContinuation(pi) {
  const session = process.env.ORCA_AGENT_SESSION_ID?.replace(/^orca_session_id:/, '');
  if (!process.env.ORCA_STRUCTURED_SESSION || !session) return;
  let unlocked: string | undefined;
  let fallback = false;
  let prepared = false;

  function context(ctx: Context) {
    if (ctx.agentKind === 'sub' || ctx.sessionManager?.getHeader()?.parentSession) return;
    const journal = ctx.sessionManager?.getSessionFile();
    if (!journal) return;
    const cwd = realpathSync(ctx.cwd);
    const key = createHash('sha256').update(cwd).digest('hex');
    return {
      journal,
      enrolled: existsSync(join(state, `${key}.json`)),
      argv: ['-m', 'conductor_orca.quota_continuation', '--state', state,
        '--toolkit', toolkit, '--health', health, '--cwd', cwd],
    };
  }

  function invoke(operation: string, ctx: Context, terminal?: number) {
    const c = context(ctx);
    if (!c || (!c.enrolled && operation === 'observe')) return;
    const args = [...c.argv, operation, '--session', session!, '--journal', c.journal];
    if (terminal !== undefined) args.push('--terminal', String(terminal));
    return spawn('python3', args, { cwd: toolkit, stdio: ['ignore', operation === 'observe' ? 'ignore' : 'pipe', 'ignore'] });
  }

  function observe(ctx: Context, terminal?: number) {
    const child = invoke('observe', ctx, terminal);
    child?.on('error', () => {}); // OMP continues; the next lifecycle event replays the journal.
    child?.unref();
  }

  pi.on('before_agent_start', (event: { prompt?: string }) => {
    prepared ||= event.prompt?.includes('Before any other tool, call quota_checkpoint. If unavailable or blocked, do not write.') === true;
  });
  pi.on('session_start', (_event, ctx: Context) => observe(ctx));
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
    if ((c?.enrolled || prepared) && (!c || unlocked !== c.journal) && event.toolName !== 'quota_checkpoint') {
      return { block: true, reason: 'Run quota_checkpoint before any other tool in this enrolled task.' };
    }
  });
  pi.registerTool({
    name: 'quota_checkpoint', label: 'Verify quota checkpoint', approval: 'read', loadMode: 'essential',
    description: 'Verify the local Orca writer and recovery checkpoint before using other tools. No files are changed.',
    parameters: pi.zod.object({}),
    async execute(_id, _params, signal, _update, ctx: Context) {
      const c = context(ctx);
      const child = !signal?.aborted && c && invoke('bootstrap', ctx);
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
      if (c && (result.status === 'initial' || result.status === 'verified')) {
        unlocked = c.journal;
        if (result.status === 'verified') observe(ctx);
      }
      return { content: [{ type: 'text', text: JSON.stringify(result) }], details: {} };
    },
  });
}
