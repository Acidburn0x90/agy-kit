import {
  handleSessionIdle,
  handleSessionStep,
  handleToolAfter,
  handleToolBefore,
} from "./bridge.mjs";

function resolveCtxCwd(ctx) {
  if (typeof ctx?.location?.directory === "function") {
    const d = ctx.location.directory();
    if (typeof d === "string" && d) return d;
  }
  if (typeof ctx?.location?.directory === "string" && ctx.location.directory) {
    return ctx.location.directory;
  }
  if (typeof ctx?.directory === "string" && ctx.directory) {
    return ctx.directory;
  }
  return process.cwd();
}

export default {
  id: "agy-kit-opencode",
  async setup(ctx) {
    const cwd = resolveCtxCwd(ctx);

    if (typeof ctx?.tool?.hook === "function") {
      await ctx.tool.hook("execute.before", async (event) => {
        return handleToolBefore(event, { cwd });
      });

      await ctx.tool.hook("execute.after", async (event) => {
        return handleToolAfter(event, { cwd });
      });
    }

    if (typeof ctx?.session?.hook === "function") {
      await ctx.session.hook("experimental.step", async (event) => {
        return handleSessionStep(event, { cwd });
      });

      await ctx.session.hook("experimental.idle", async (event) => {
        return handleSessionIdle(event, { cwd });
      });
    }
  },
};
