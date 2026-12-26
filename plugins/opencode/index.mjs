import {
  handleSessionCompaction,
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
        const res = handleToolAfter(event, { cwd });
        const hasSurface =
          Array.isArray(event?.messages) ||
          (event?.output && typeof event.output === "object" && typeof event.output.output === "string");
        if (!hasSurface && Array.isArray(res?.warnings)) {
          for (const w of res.warnings) {
            process.stderr.write(`${w}\n`);
          }
        }
        return res;
      });
    }

    if (typeof ctx?.session?.hook === "function") {
      await ctx.session.hook("experimental.step", async (event) => {
        return handleSessionStep(event, { cwd });
      });

      try {
        await ctx.session.hook("compaction", async (event) => {
          return handleSessionCompaction(event);
        });
      } catch {
        // Optional hook if unsupported in current OpenCode build
      }

      await ctx.session.hook("experimental.idle", async (event) => {
        return handleSessionIdle(event, { cwd });
      });
    }
  },
};
