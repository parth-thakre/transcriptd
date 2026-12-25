import { afterEach, describe, expect, test } from 'bun:test';
import { createServer } from 'node:http';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import { join } from 'node:path';
import { AgentSupervisor } from '../src/main/agent-supervisor.ts';
import { findCorrections } from '../src/main/corrections.ts';
import { HttpServerApi } from '../src/main/server-api.ts';
import type { AgentConfig, AgentEvent, AgentStatus } from '../src/shared/types.ts';

const appRoot = fileURLToPath(new URL('..', import.meta.url));
const config: AgentConfig = {
  server_url: 'http://127.0.0.1:7411', token: 'test-token', profile: null, language: null,
  hotkey: 'ctrl+alt+f24', correction_hotkey: null, hotkey_mode: 'hold', auto_inject: false,
  inject: { method: 'clipboard', paste_chord: null, restore_clipboard: true, restore_delay_ms: 400, trailing_space: false },
  mic_device: null, loopback_device: null, partials: false,
};
const cleanup: Array<() => Promise<void>> = [];
afterEach(async () => { while (cleanup.length) await cleanup.pop()!(); });

async function httpFixture(reply: (url: string) => { status?: number; body?: unknown; headers?: Record<string, string> }) {
  const requests: Array<{ method: string; url: string; token: string | undefined; body: unknown }> = [];
  const server = createServer(async (request, response) => {
    let body = '';
    for await (const chunk of request) body += chunk;
    requests.push({ method: request.method!, url: request.url!, token: request.headers.authorization, body: body ? JSON.parse(body) : undefined });
    const result = reply(request.url!);
    response.writeHead(result.status ?? 200, result.headers);
    response.end(typeof result.body === 'string' ? result.body : result.body === undefined ? undefined : JSON.stringify(result.body));
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  cleanup.push(() => new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve())));
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('No test server address');
  return { serverUrl: `http://127.0.0.1:${address.port}`, requests };
}

describe('HttpServerApi', () => {
  test('maps API endpoints, query encoding, auth override, text and 204 responses', async () => {
    const fixture = await httpFixture(url => url.endsWith('/export')
      ? { body: 'plain text\n' } : url.endsWith('/99') ? { status: 204 } : { body: { ok: true } });
    let token = 'secret';
    const api = new HttpServerApi(() => ({ serverUrl: fixture.serverUrl + '/', token }));
    const correction = { heard: 'cube', meant: 'kube', dictation_id: 4, source: 'test' };
    expect(await api.dictations('a & b/é')).toEqual({ ok: true });
    expect(fixture.requests.at(-1)).toEqual({ method: 'GET', url: '/v1/dictations?q=a+%26+b%2F%C3%A9', body: undefined, token: 'Bearer secret' });
    expect(await api.correction(correction)).toEqual({ ok: true });
    expect(fixture.requests.at(-1)).toEqual({ method: 'POST', url: '/v1/corrections', body: correction, token: 'Bearer secret' });
    expect(await api.patchMeeting(3, { notes: 'notes' })).toEqual({ ok: true });
    expect(fixture.requests.at(-1)?.method).toBe('PATCH');
    expect(await api.deleteVocab(99)).toBeUndefined();
    expect(await api.exportVocab()).toBe('plain text\n');
    token = 'rotated';
    await api.health();
    await api.health({ serverUrl: fixture.serverUrl, token: 'override' });
    expect(fixture.requests.slice(-2).map(r => r.token)).toEqual(['Bearer rotated', 'Bearer override']);
  });

  test('surfaces HTTP errors, validates URLs, and refuses redirects', async () => {
    const fixture = await httpFixture(url => url.includes('vocab')
      ? { status: 302, headers: { Location: '/v1/health' } }
      : { status: 401, body: { detail: 'invalid or missing token' } });
    const api = new HttpServerApi(() => ({ serverUrl: fixture.serverUrl, token: '' }));
    await expect(api.health()).rejects.toThrow('401: invalid or missing token');
    await expect(api.vocab()).rejects.toThrow('could not connect');
    expect(fixture.requests).toHaveLength(2);
    for (const serverUrl of ['file:///tmp/server', 'http://user:pass@localhost', 'http://localhost/?token=foo']) {
      await expect(api.health({ serverUrl, token: '' })).rejects.toThrow('Server URL must');
    }
  });
});

describe('findCorrections', () => {
  const recent = [{ id: 42, text: 'Please use cube cuddle for the deployment today.' }];
  test('learns phrase and Indic substitutions against the closest dictation', () => {
    expect(findCorrections('Please use kubectl for the deployment today.', [
      { id: 50, text: 'Please use the meeting room today' }, ...recent,
    ])).toEqual([{ heard: 'cube cuddle', meant: 'kubectl', dictation_id: 42, source: 'correction_hotkey' }]);
    expect(findCorrections('आज मला पुण्याला जावे लागेल', [{ id: 8, text: 'आज मला मुंबईला जावे लागेल' }])).toEqual([
      { heard: 'मुंबईला', meant: 'पुण्याला', dictation_id: 8, source: 'correction_hotkey' },
    ]);
  });
  test('ignores punctuation, insertions, deletions, exact matches, and invalid selections', () => {
    for (const text of [
      'PLEASE use cube cuddle, for the deployment today!',
      'Please use cube cuddle for the big deployment today.',
      'Please use cube cuddle for deployment today.',
      '', 'kubectl', 'A completely unrelated sentence about lunch', 'word '.repeat(401),
    ]) {
      expect(findCorrections(text, recent)).toEqual([]);
    }
  });
});

function waitEvent(supervisor: AgentSupervisor, type: AgentEvent['type'], timeout = 4_000): Promise<AgentEvent> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { supervisor.off('event', listener); reject(new Error(`Timed out waiting for ${type}`)); }, timeout);
    const listener = (event: AgentEvent) => {
      if (event.type !== type) return;
      clearTimeout(timer); supervisor.off('event', listener); resolve(event);
    };
    supervisor.on('event', listener);
  });
}

async function agentFixture() {
  const dir = await mkdtemp(join(appRoot, 'tests', '.backend-'));
  const binary = join(dir, 'agent.cjs');
  await writeFile(binary, `#!/usr/bin/env node
const fs = require('node:fs');
const send = event => process.stdout.write(JSON.stringify(event) + '\\n');
const rl = require('node:readline').createInterface({input: process.stdin});
process.stdout.write('{"type":"hello","version":"0.1","platform":"test",');
setTimeout(() => process.stdout.write('"hotkey_backend":"none","inject_backend":"none"}\\n'), 10);
rl.on('line', line => {
  const command = JSON.parse(line);
  fs.appendFileSync(require('node:path').join(__dirname, 'commands.jsonl'), line + '\\n');
  if (command.type === 'configure') {
    setTimeout(() => {
      process.stderr.write('fixture stderr\\n');
      process.stdout.write('not json\\n{"type":"level","db":"bad"}\\n');
      send({type:'configured', warnings:[command.config.token]});
    }, 20);
  }
  if (command.type === 'ping') {
    send({type:'corrections',dictation_id:7,app:'editor',corrections:[{heard:'mark',meant:'Marc'}]});
    send({type:'pong'});
  }
  if (command.type === 'quit') process.exit(0);
});
`, { mode: 0o700 });
  const prior = process.env.TRANSCRIPTD_AGENT;
  process.env.TRANSCRIPTD_AGENT = binary;
  cleanup.push(async () => {
    if (prior === undefined) delete process.env.TRANSCRIPTD_AGENT; else process.env.TRANSCRIPTD_AGENT = prior;
    await rm(dir, { recursive: true, force: true });
  });
  return dir;
}

function supervisor(getConfig = () => config) {
  const agent = new AgentSupervisor({ getConfig, appRoot, resourcesPath: appRoot, packaged: false });
  cleanup.push(() => agent.stop());
  return agent;
}

describe('AgentSupervisor', () => {
  test('configures, parses chunked events, logs stderr, and stops cleanly', async () => {
    await agentFixture();
    const agent = supervisor();
    const statuses: AgentStatus[] = [], logs: string[] = [], events: AgentEvent[] = [];
    agent.on('status', status => statuses.push(status)); agent.on('log', line => logs.push(line)); agent.on('event', event => events.push(event));
    const configured = waitEvent(agent, 'configured'); agent.start(); await configured;
    const pong = waitEvent(agent, 'pong'); agent.send({ type: 'ping' }); await pong;
    expect(events.some(event => event.type === 'hello')).toBe(true);
    expect(events.filter(event => event.type === 'corrections')).toEqual([
      { type: 'corrections', dictation_id: 7, app: 'editor', corrections: [{ heard: 'mark', meant: 'Marc' }] }]);
    expect(logs).toContain('fixture stderr');
    expect(logs).toContain('Ignored malformed agent JSON.');
    await agent.stop();
    expect(statuses).toEqual(['starting', 'online', 'offline']);
    expect(() => agent.send({ type: 'ping' })).toThrow('not running');
  });

  test('restart reconfigures with fresh settings and missing binary fails gracefully', async () => {
    const dir = await agentFixture();
    let token = 'one';
    const agent = supervisor(() => ({ ...config, token }));
    let configured = waitEvent(agent, 'configured'); agent.start(); agent.start();
    expect(await configured).toMatchObject({ warnings: ['one'] });
    token = 'two'; configured = waitEvent(agent, 'configured'); await agent.restart();
    expect(await configured).toMatchObject({ warnings: ['two'] });
    const commands = (await readFile(join(dir, 'commands.jsonl'), 'utf8')).trim().split('\n').map(line => JSON.parse(line));
    expect(commands.map(command => [command.type, command.config?.token])).toEqual([
      ['configure', 'one'], ['configure', 'two'], ['quit', undefined], ['configure', 'two'],
    ]);
    await agent.stop();

    process.env.TRANSCRIPTD_AGENT = join(dir, 'missing');
    const missing = supervisor();
    const failure = new Promise<void>(resolve => missing.on('log', line => { if (line.startsWith('Restarting agent in')) resolve(); }));
    missing.start(); await failure; await missing.stop();
  });
});
