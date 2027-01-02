export const name = 'wechat-mcp-plus-preset';
export const inject = ['loader', 'tools'];

export async function apply(ctx) {
  const { scopeOf } = await ctx.loader.import('@deepseek-ai/dsh-scope');
  if (scopeOf(ctx) === undefined) throw new Error('Mount the WeChat MCP Plus preset component inside an agent preset, never on the Host.');
  ctx.inject(['wechatMcpPlus'], async (gatedCtx) => {
    const client = await gatedCtx.loader.import('@deepseek-ai/dsh-mcp-client');
    await gatedCtx.plugin(client, gatedCtx.wechatMcpPlus.connection);
  });
}
