import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

import { resolvePluginPaths } from "./config.mjs";

const DEFAULT_TIMEOUT_MS = 10_000;
const READ_TOOLS = new Set(["read", "read_file", "view_file"]);
const WRITE_TOOLS = new Set(["write", "write_file", "write_to_file", "edit", "edit_file", "replace_file_content"]);
const SHELL_TOOLS = new Set(["shell", "bash", "run_command"]);

function getStringPath(input) {
  if (!input || typeof input !== "object") return "";
  for (const key of ["path", "filePath", "file_path", "Path", "TargetFile"]) {
    if (typeof input[key] === "string" && input[key].trim()) {
      return input[key].trim();
    }
  }
  return "";
}

function getPositiveInt(val) {
  if (typeof val === "number" && Number.isInteger(val) && val > 0) return val;
  if (typeof val === "string" && /^\d+$/.test(val.trim())) {
    const n = Number(val.trim());
    if (Number.isInteger(n) && n > 0) return n;
  }
  return undefined;
}

export function extractPatchPaths(patchText) {
  if (typeof patchText !== "string" || !patchText) return [];
  const seen = new Set();
  const out = [];
  const add = (raw) => {
    const cleaned = String(raw || "").trim().replace(/^["']|["']$/g, "");
    if (!cleaned || cleaned === "/dev/null" || seen.has(cleaned)) return;
    seen.add(cleaned);
    out.push(cleaned);
  };

  for (const m of patchText.matchAll(/^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+([^\r\n]+)$/gm)) {
    add(m[1]);
  }
  for (const m of patchText.matchAll(/^\*\*\*\s+Move\s+to:\s+([^\r\n]+)$/gm)) {
    add(m[1]);
  }
  for (const m of patchText.matchAll(/^\+\+\+\s+(?:b\/)?([^\t\r\n]+)$/gm)) {
    add(m[1]);
  }
  return out;
}

function resolveMaybeRelative(rawPath, cwd) {
  if (!rawPath) return "";
  if (path.isAbsolute(rawPath)) return rawPath;
  return path.resolve(cwd || process.cwd(), rawPath);
}

export function normalizeToolCall(toolName, input = {}, cwd = "") {
  const tool = String(toolName || "").trim().toLowerCase();
  const inp = input && typeof input === "object" ? input : {};
  const effectiveCwd =
    (typeof inp.workdir === "string" && inp.workdir.trim()) ||
    (typeof cwd === "string" && cwd.trim()) ||
    process.cwd();

  if (READ_TOOLS.has(tool)) {
    const p = resolveMaybeRelative(getStringPath(inp), effectiveCwd);
    const args = { Path: p };
    const offset = getPositiveInt(inp.offset ?? inp.StartLine);
    const limit = getPositiveInt(inp.limit);
    const explicitEnd = getPositiveInt(inp.EndLine);
    if (offset !== undefined) {
      args.StartLine = offset;
      if (explicitEnd !== undefined) {
        args.EndLine = explicitEnd;
      } else if (limit !== undefined) {
        args.EndLine = offset + limit - 1;
      }
    } else if (explicitEnd !== undefined) {
      args.StartLine = 1;
      args.EndLine = explicitEnd;
    } else if (limit !== undefined) {
      args.StartLine = 1;
      args.EndLine = limit;
    }
    return [{ category: "read", name: "read_file", args, cwd: effectiveCwd, rawPath: p }];
  }

  if (WRITE_TOOLS.has(tool)) {
    const p = resolveMaybeRelative(getStringPath(inp), effectiveCwd);
    const isWrite = tool === "write" || tool === "write_file" || tool === "write_to_file";
    const args = { Path: p };
    if (isWrite && typeof inp.content === "string") {
      args.Content = inp.content;
      args.Overwrite = true;
    }
    return [
      {
        category: "write",
        name: isWrite ? "write_file" : "edit_file",
        args,
        cwd: effectiveCwd,
        rawPath: p,
      },
    ];
  }

  if (tool === "patch") {
    const patchText = typeof inp.patchText === "string" ? inp.patchText : "";
    const paths = extractPatchPaths(patchText);
    if (paths.length === 0) return [];
    return paths.map((rp) => {
      const p = resolveMaybeRelative(rp, effectiveCwd);
      return {
        category: "write",
        name: "edit_file",
        args: { Path: p },
        cwd: effectiveCwd,
        rawPath: p,
      };
    });
  }

  if (SHELL_TOOLS.has(tool)) {
    const command =
      typeof inp.command === "string"
        ? inp.command
        : typeof inp.CommandLine === "string"
          ? inp.CommandLine
          : "";
    return [
      {
        category: "shell",
        name: "run_command",
        args: { CommandLine: command },
        cwd: effectiveCwd,
      },
    ];
  }

  return [];
}

function makeConvId(sessionID) {
  const sid = String(sessionID || "").trim();
  if (!sid) return "opencode:unknown";
  return sid.startsWith("opencode:") ? sid : `opencode:${sid}`;
}

function failClosed(hookLabel, detail) {
  throw new Error(`agy-kit[opencode]: ${hookLabel} failed closed: ${detail}`);
}

export function runHookRunner(
  payload,
  {
    hookLabel = payload?.hookEventName || "hook",
    env = process.env,
    engineDir,
    hooksDir,
    pluginRoot,
    timeoutMs = DEFAULT_TIMEOUT_MS,
  } = {},
) {
  const defaults = resolvePluginPaths(pluginRoot ? { pluginRoot } : undefined);
  const resolvedEngineDir = engineDir || defaults.engineDir;
  const resolvedHooksDir = hooksDir || defaults.hooksDir;
  const resolvedPluginRoot = pluginRoot || defaults.pluginRoot;
  const runnerPath = path.join(resolvedEngineDir, "hook_runner.py");

  try {
    fs.accessSync(runnerPath, fs.constants.R_OK);
    if (!fs.statSync(runnerPath).isFile()) {
      failClosed(hookLabel, `hook_runner.py is not a regular file at ${runnerPath}`);
    }
  } catch (err) {
    if (String(err?.message || "").includes("failed closed")) throw err;
    failClosed(hookLabel, `missing or unreadable hook_runner.py at ${runnerPath}`);
  }

  let stdout;
  try {
    stdout = execFileSync(
      "python3",
      [
        "-B",
        runnerPath,
        "--hooks-dir",
        resolvedHooksDir,
        "--plugin-root",
        resolvedPluginRoot,
      ],
      {
        input: JSON.stringify(payload),
        encoding: "utf8",
        timeout: timeoutMs,
        maxBuffer: 4 * 1024 * 1024,
        env: { ...env, PYTHONDONTWRITEBYTECODE: "1" },
        stdio: ["pipe", "pipe", "pipe"],
      },
    );
  } catch (err) {
    const stderrText = err?.stderr ? String(err.stderr).trim().split("\n")[0] : "";
    const stdoutText = err?.stdout ? String(err.stdout).trim() : "";
    if (stdoutText) {
      try {
        const parsedErr = JSON.parse(stdoutText);
        if (parsedErr && typeof parsedErr.reason === "string" && parsedErr.reason.trim()) {
          failClosed(hookLabel, parsedErr.reason.trim());
        }
      } catch {
        // Fall through to generic diagnostic.
      }
    }
    const detail = stderrText || err?.code || (err?.message ? String(err.message).split("\n")[0] : String(err));
    failClosed(hookLabel, detail);
  }

  const trimmed = String(stdout || "").trim();
  if (!trimmed) {
    failClosed(hookLabel, "empty JSON response from python3 hook_runner.py");
  }
  let parsed;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    failClosed(hookLabel, "invalid JSON response from python3 hook_runner.py");
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    failClosed(hookLabel, "hook_runner.py returned non-object JSON");
  }
  return parsed;
}

function applyOverwrite(toolName, input, overwrite) {
  if (!input || typeof input !== "object" || !overwrite || typeof overwrite !== "object") return;
  const tool = String(toolName || "").trim().toLowerCase();
  if (SHELL_TOOLS.has(tool) && typeof overwrite.CommandLine === "string") {
    input.command = overwrite.CommandLine;
    return;
  }
  if (READ_TOOLS.has(tool)) {
    const start = getPositiveInt(overwrite.StartLine);
    const end = getPositiveInt(overwrite.EndLine);
    if (start !== undefined && end !== undefined && end >= start) {
      input.offset = start;
      input.limit = end - start + 1;
    } else if (start !== undefined) {
      input.offset = start;
    } else if (end !== undefined) {
      input.offset = 1;
      input.limit = end;
    }
  }
}

function attachPostResultFields(payload, event) {
  if (!event || typeof event !== "object") return;
  for (const key of ["output", "stdout", "stderr", "error", "result", "exitCode", "exit_code", "returncode"]) {
    if (event[key] !== undefined) {
      payload[key] = event[key];
    }
  }
  if (event.metadata && typeof event.metadata === "object") {
    for (const ek of ["exitCode", "exit_code", "returncode"]) {
      if (event.metadata[ek] !== undefined && payload[ek] === undefined) {
        payload[ek] = event.metadata[ek];
      }
    }
  }
}

export function handleToolBefore(event, opts = {}) {
  const cwd = opts.cwd || "";
  const tool = event?.tool;
  const input = event?.input && typeof event.input === "object" ? event.input : {};
  const calls = normalizeToolCall(tool, input, cwd);
  if (calls.length === 0) return { decision: "allow" };

  const convId = makeConvId(event?.sessionID);
  let lastRes = { decision: "allow" };

  for (const call of calls) {
    if (call.category === "shell" && typeof input.command === "string") {
      call.args.CommandLine = input.command;
    }
    const payload = {
      hookEventName: "PreToolUse",
      conversationId: convId,
      cwd: call.cwd,
      workspacePaths: [call.cwd],
      toolCall: { name: call.name, args: call.args },
    };
    const res = runHookRunner(payload, { ...opts, hookLabel: "execute.before" });
    if (res.decision === "deny") {
      throw new Error(res.reason || `agy-kit[opencode]: execute.before blocked tool '${tool}'`);
    }
    if (res.overwrite) {
      applyOverwrite(tool, input, res.overwrite);
    }
    lastRes = res;
  }
  return lastRes;
}

export function handleToolAfter(event, opts = {}) {
  const cwd = opts.cwd || "";
  const tool = event?.tool;
  const input = event?.input && typeof event.input === "object" ? event.input : {};
  const calls = normalizeToolCall(tool, input, cwd);
  if (calls.length === 0) return { decision: "allow" };

  const convId = makeConvId(event?.sessionID);
  let lastRes = { decision: "allow" };

  for (const call of calls) {
    const payload = {
      hookEventName: "PostToolUse",
      conversationId: convId,
      cwd: call.cwd,
      workspacePaths: [call.cwd],
      toolCall: { name: call.name, args: call.args },
    };
    attachPostResultFields(payload, event);
    const res = runHookRunner(payload, { ...opts, hookLabel: "execute.after" });
    if (res.decision === "deny") {
      throw new Error(res.reason || `agy-kit[opencode]: execute.after failed for tool '${tool}'`);
    }
    lastRes = res;
  }
  return lastRes;
}

function extractInjectedTexts(res) {
  const texts = [];
  if (!res || typeof res !== "object") return texts;
  if (Array.isArray(res.injectSteps)) {
    for (const step of res.injectSteps) {
      const msg = step?.systemMessage?.systemMessage;
      if (typeof msg === "string" && msg.trim()) texts.push(msg.trim());
    }
  }
  if (typeof res.systemMessage === "string" && res.systemMessage.trim()) {
    texts.push(res.systemMessage.trim());
  } else if (typeof res.systemMessage?.systemMessage === "string" && res.systemMessage.systemMessage.trim()) {
    texts.push(res.systemMessage.systemMessage.trim());
  }
  if (typeof res.additionalContext === "string" && res.additionalContext.trim()) {
    texts.push(res.additionalContext.trim());
  }
  return texts;
}

export function handleSessionStep(event, opts = {}) {
  const cwd = opts.cwd || process.cwd();
  const payload = {
    hookEventName: "PreInvocation",
    conversationId: makeConvId(event?.sessionID),
    invocationNum: 0,
    cwd,
    workspacePaths: [cwd],
  };
  const res = runHookRunner(payload, { ...opts, hookLabel: "experimental.step" });
  if (res.decision === "deny") {
    throw new Error(res.reason || "agy-kit[opencode]: experimental.step denied");
  }
  const injected = extractInjectedTexts(res);
  if (injected.length > 0 && Array.isArray(event?.messages)) {
    for (const text of injected) {
      event.messages.push({ text, metadata: { source: "agy-kit-opencode" } });
    }
  }
  return injected;
}

export function handleSessionIdle(event, opts = {}) {
  const cwd = opts.cwd || process.cwd();
  const payload = {
    hookEventName: "Stop",
    conversationId: makeConvId(event?.sessionID),
    cwd,
    workspacePaths: [cwd],
    fullyIdle: true,
    terminationReason: "NO_TOOL_CALL",
  };
  if (typeof event?.lastUserInput === "string") {
    payload.lastUserInput = event.lastUserInput;
  }
  const res = runHookRunner(payload, { ...opts, hookLabel: "experimental.idle" });
  if (res.decision === "deny") {
    throw new Error(res.reason || "agy-kit[opencode]: experimental.idle denied");
  }
  if (res.decision === "continue" && typeof res.reason === "string" && Array.isArray(event?.messages)) {
    event.messages.push({ text: res.reason, metadata: { source: "agy-kit-opencode" } });
  }
  return res;
}
