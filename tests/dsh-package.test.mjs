import assert from 'node:assert/strict';
import { readFile, access } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { test } from 'node:test';
import { buildConnection } from '../dsh/connection.js';
import * as preset from '../dsh/preset.js';

const root = fileURLToPath(new URL('../', import.meta.url));
const python = resolve('prepared-python.exe');
const manifest = JSON.parse(await readFile(join(root, 'package.json'), 'utf8'));

test('package declares independent bundle and preset exports', () => {
  assert.equal(manifest.name, '@suranxl/dsh-wechat-mcp-plus');
  assert.equal(manifest.dsh.bundle.patch, './cordis.patch.yml');
  assert.equal(manifest.exports['./preset'], './dsh/preset.js');
  assert.equal(manifest.engines.dsh, '^0.4.0-rc.2');
  assert.equal(manifest.scripts.postinstall, undefined);
});

test('declared runtime resources exist', async () => {
  for (const name of ['dsh/index.js', 'dsh/preset.js', 'dsh/icon.svg', 'locale/zh.json', 'locale/en.json', 'cordis.patch.yml', 'run_server.py', 'src/wechat_mcp/server.py']) await access(join(root, name));
  for (const lang of ['zh', 'en']) {
    const locale = JSON.parse(await readFile(join(root, `locale/${lang}.json`), 'utf8'));
    assert.ok(locale.meta.title);
    assert.ok(locale.meta.description);
  }
});

test('bundle patch only registers the controller', async () => {
  const patch = await readFile(join(root, 'cordis.patch.yml'), 'utf8');
  assert.match(patch, /id: wechat-mcp-plus/);
  assert.doesNotMatch(patch, /dsh-mcp-client|preset-kb|run_server/);
});

test('connection resolves server relative to installed package', () => {
  const result = buildConnection({ pythonPath: ` ${python} ` });
  assert.equal(result.command, python);
  assert.equal(result.env.WECHAT_MCP_PYTHON, python);
  assert.equal(result.args[2], join(root, 'run_server.py'));
  assert.equal(result.cwd, root);
  assert.equal(result.serverName, 'wechat_plus');
  assert.equal(result.toolCallTimeoutMs, 360000);
  assert.equal(result.startupTimeoutMs, 30000);
});

test('empty python path uses existing local environment convention', () => {
  const result = buildConnection({}, new URL('../dsh/connection.js', import.meta.url).href, { LOCALAPPDATA: resolve('local-data') });
  assert.equal(result.command, join(resolve('local-data'), 'dsh-wechat314', 'venv', 'Scripts', 'python.exe'));
});

test('missing or relative python path is rejected', () => {
  assert.throws(() => buildConnection({}, import.meta.url, {}), /absolute Python/);
  assert.throws(() => buildConnection({ pythonPath: 'python' }), /absolute Python/);
});

test('preset component refuses Host mounting', async () => {
  await assert.rejects(preset.apply({ loader: { import: async () => ({ scopeOf: () => undefined }) } }), /never on the Host/);
});

test('preset component mounts through an owned injected callback', async () => {
  const calls = [];
  let callback;
  const client = { apply() {} };
  await preset.apply({ loader: { import: async () => ({ scopeOf: () => ({}) }) }, inject(names, fn) { assert.deepEqual(names, ['wechatMcpPlus']); callback = fn; } });
  assert.equal(calls.length, 0);
  await callback({ loader: { import: async (name) => { assert.equal(name, '@deepseek-ai/dsh-mcp-client'); return client; } }, wechatMcpPlus: { connection: { serverName: 'wechat_plus' } }, async plugin(mod, config) { calls.push({ mod, config }); return { then: undefined }; } });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].mod, client);
  assert.equal(calls[0].config.serverName, 'wechat_plus');
});

const installed = process.env.DSH_TEST_MODULES;
test('real Cordis dependency withdrawal stops only preset MCP and can restart', { skip: !installed }, async () => {
  const { Context } = await import(pathToFileURL(join(installed, '@deepseek-ai/cordis/lib/index.js')).href);
  const scope = await import(pathToFileURL(join(installed, '@deepseek-ai/dsh-scope/lib/index.js')).href);
  const ctx = new Context();
  const tools = new Map();
  let starts = 0;
  let stops = 0;
  const client = { inject: ['tools'], apply(child) { const key = scope.scopeOf(child); starts++; child.effect(() => { tools.set(key, ['wechat_list_chats']); return () => { tools.delete(key); stops++; }; }); } };
  ctx.provide('tools', {});
  ctx.provide('loader', { async import(name) { if (name === '@deepseek-ai/dsh-scope') return scope; if (name === '@deepseek-ai/dsh-mcp-client') return client; throw new Error(name); } });
  const kb = scope.createScope(ctx, {});
  const other = scope.createScope(ctx, {});
  const component = kb.ctx.plugin(preset);
  const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(setImmediate); };
  try {
    await component;
    await settle();
    const initialState = component.state;
    assert.equal(starts, 0);
    const control = ctx.plugin({ apply(host) { host.provide('wechatMcpPlus', { connection: buildConnection({ pythonPath: python }) }); } });
    await control;
    await settle();
    assert.equal(starts, 1);
    assert.equal(tools.has(scope.scopeOf(kb.ctx)), true);
    assert.equal(tools.has(scope.scopeOf(other.ctx)), false);
    assert.equal(tools.has(undefined), false);
    await control.dispose();
    await settle();
    assert.equal(stops, 1);
    assert.equal(tools.size, 0);
    assert.equal(component.state, initialState);
    const again = ctx.plugin({ apply(host) { host.provide('wechatMcpPlus', { connection: buildConnection({ pythonPath: python }) }); } });
    await again;
    await settle();
    assert.equal(starts, 2);
    await again.dispose();
    await settle();
    assert.equal(stops, 2);
  } finally {
    await kb.dispose();
    await other.dispose();
  }
});
