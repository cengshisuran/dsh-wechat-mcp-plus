import z from '@deepseek-ai/schemastery';
import { buildConnection, validateConnection } from './connection.js';

export const name = 'wechat-mcp-plus';
export const Config = z.object({
  pythonPath: z.string().default('').description('Absolute path to the prepared Windows Python executable. Empty uses LOCALAPPDATA/dsh-wechat314/venv/Scripts/python.exe. Dependencies are not installed automatically.'),
});

export function apply(ctx, config) {
  const connection = buildConnection(config);
  validateConnection(connection);
  ctx.provide('wechatMcpPlus', Object.freeze({ connection }));
}
