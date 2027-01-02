import { existsSync } from 'node:fs';
import { isAbsolute, join } from 'node:path';
import { fileURLToPath } from 'node:url';

export function buildConnection(config = {}, moduleUrl = import.meta.url, env = process.env) {
  const root = fileURLToPath(new URL('../', moduleUrl));
  const python = config.pythonPath?.trim() || (env.LOCALAPPDATA ? join(env.LOCALAPPDATA, 'dsh-wechat314', 'venv', 'Scripts', 'python.exe') : '');
  if (!python || !isAbsolute(python)) throw new Error('Configure an absolute Python executable path in WeChat MCP Plus settings.');
  return {
    serverName: 'wechat_plus',
    transport: 'stdio',
    command: python,
    args: ['-X', 'utf8', join(root, 'run_server.py')],
    cwd: root,
    env: { WECHAT_MCP_PYTHON: python, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
    toolCallTimeoutMs: 360000,
    startupTimeoutMs: 30000,
    failOnStartupError: true,
  };
}

export function validateConnection(connection) {
  if (process.platform !== 'win32') throw new Error('WeChat MCP Plus requires Windows and a logged-in desktop WeChat client.');
  if (!existsSync(connection.command)) throw new Error('Python executable not found. Configure pythonPath; this plugin does not download Python.');
  if (!existsSync(connection.args[2])) throw new Error('Packaged run_server.py is missing.');
}
