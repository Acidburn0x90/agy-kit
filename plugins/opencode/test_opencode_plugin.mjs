import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import {
  extractPatchPaths,
  handleSessionCompaction,
  handleSessionIdle,
  handleSessionStep,
  handleToolAfter,
  handleToolBefore,
  isHandoffMarkdownPath,
  normalizeToolCall,
  trimStaleReasoning,
} from "./bridge.mjs";
import { loadSkill, loadSkills, resolvePluginPaths } from "./config.mjs";
import plugin from "./index.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CLI_PATH = path.join(__dirname, "cli.mjs");

let tmpRoot;
let fakeHome;
let workDir;
let baseEnv;

function makeEnv(extra = {}) {
  return {
    ...baseEnv,
    ...extra,
  };
}

function makeValidHandoff() {
  return [
    "# Sample Handoff",
    "",
    "## constraints_inherited",
    "- Zero PII in repository files",
    "",
    "## known_obstacles",
    "- None (verified cleanly in isolated HOME)",
    "",
    "## commands_exit_codes",
    "- `node --test` -> exit 0",
    "",
    "## files_touched",
    "- `plugins/opencode/SPEC.md`",
    "",
    "## unverified_assumptions",
    "- None (all tested gates executed locally)",
    "",
    "## unrequested_changes_or_skips",
    "- None",
    "",
  ].join("\n");
}

function makeFakePythonDir(label, scriptBody) {
  const dir = path.join(tmpRoot, `fake-py-${label}`);
  fs.mkdirSync(dir, { recursive: true });
  const bin = path.join(dir, "python3");
  fs.writeFileSync(bin, `#!/bin/sh\n${scriptBody}\n`, { mode: 0o755 });
  return dir;
}

function registerPluginHooks(cwd = workDir) {
  const toolHooks = new Map();
  const sessionHooks = new Map();
  const ctx = {
    location: { directory: () => cwd },
    tool: {
      hook: async (name, fn) => {
        toolHooks.set(name, fn);
      },
    },
    session: {
      hook: async (name, fn) => {
        sessionHooks.set(name, fn);
      },
    },
  };
  return plugin.setup(ctx).then(() => ({ toolHooks, sessionHooks }));
}

before(() => {
  tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), "agy-kit-opencode-test-"));
  fakeHome = path.join(tmpRoot, "home");
  workDir = path.join(fakeHome, "project");
  fs.mkdirSync(workDir, { recursive: true });
  fs.mkdirSync(path.join(fakeHome, ".config"), { recursive: true });
  fs.mkdirSync(path.join(fakeHome, ".local", "share"), { recursive: true });
  fs.mkdirSync(path.join(fakeHome, ".local", "state"), { recursive: true });
  fs.mkdirSync(path.join(fakeHome, ".cache"), { recursive: true });
  fs.mkdirSync(path.join(fakeHome, ".run"), { recursive: true, mode: 0o700 });

  baseEnv = {
    HOME: fakeHome,
    XDG_CONFIG_HOME: path.join(fakeHome, ".config"),
    XDG_DATA_HOME: path.join(fakeHome, ".local", "share"),
    XDG_STATE_HOME: path.join(fakeHome, ".local", "state"),
    XDG_CACHE_HOME: path.join(fakeHome, ".cache"),
    XDG_BIN_HOME: path.join(fakeHome, ".local", "bin"),
    XDG_RUNTIME_DIR: path.join(fakeHome, ".run"),
    PATH: process.env.PATH || "/usr/bin:/bin",
    PYTHONDONTWRITEBYTECODE: "1",
  };
});

after(() => {
  if (tmpRoot && fs.existsSync(tmpRoot)) {
    fs.rmSync(tmpRoot, { recursive: true, force: true });
  }
});

describe("extractPatchPaths & normalizeToolCall", () => {
  it("extracts Update, Add, Delete, Move, and unified diff targets", () => {
    const patch = [
      "*** Begin Patch",
      "*** Update File: src/a.rs",
      "*** Move to: src/a_new.rs",
      "*** Add File: src/b.py",
      "*** Delete File: src/c.txt",
      "+++ b/src/d.ts",
      "*** End Patch",
    ].join("\n");
    assert.deepEqual(extractPatchPaths(patch), [
      "src/a.rs",
      "src/b.py",
      "src/c.txt",
      "src/a_new.rs",
      "src/d.ts",
    ]);
  });

  it("maps read offset+limit (1-based) to StartLine+EndLine and write content", () => {
    const readCalls = normalizeToolCall("read", { path: "demo.txt", offset: 10, limit: 20 }, workDir);
    assert.equal(readCalls.length, 1);
    assert.equal(readCalls[0].name, "read_file");
    assert.equal(readCalls[0].args.Path, path.join(workDir, "demo.txt"));
    assert.equal(readCalls[0].args.StartLine, 10);
    assert.equal(readCalls[0].args.EndLine, 29);

    const writeCalls = normalizeToolCall("write", { path: "out.md", content: "hi" }, workDir);
    assert.equal(writeCalls[0].name, "write_file");
    assert.equal(writeCalls[0].args.Content, "hi");
  });
});

describe("strict default-ON guard enforcement", () => {
  it("token_guard denies lockfiles and graph.json, auto-windows large text, allows small read", () => {
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "read", sessionID: "tg-1", input: { path: path.join(workDir, "package-lock.json") } },
          { cwd: workDir, env: makeEnv() },
        ),
      /token_guard|lock|context/i,
    );

    const graphFile = path.join(workDir, "graphify-out", "graph.json");
    fs.mkdirSync(path.dirname(graphFile), { recursive: true });
    fs.writeFileSync(graphFile, "{}");
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "read", sessionID: "tg-2", input: { path: graphFile } },
          { cwd: workDir, env: makeEnv() },
        ),
      /token_guard|graph|context/i,
    );

    const bigFile = path.join(workDir, "big.txt");
    fs.writeFileSync(bigFile, Array.from({ length: 240 }, (_, i) => `line ${i + 1} ${"x".repeat(40)}`).join("\n"));
    const bigEv = { tool: "read", sessionID: "tg-3", input: { path: bigFile } };
    handleToolBefore(bigEv, { cwd: workDir, env: makeEnv() });
    assert.equal(bigEv.input.offset, 1);
    assert.ok(bigEv.input.limit > 0 && bigEv.input.limit <= 100);

    const smallFile = path.join(workDir, "small.txt");
    fs.writeFileSync(smallFile, "one\ntwo\n");
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "read", sessionID: "tg-4", input: { path: smallFile, offset: 1, limit: 5 } },
        { cwd: workDir, env: makeEnv() },
      ),
    );
  });

  it("cmd_token_guard caps noisy commands and falls back cleanly when stream-cap is absent", () => {
    const emptyBin = path.join(tmpRoot, "py-only-bin");
    fs.mkdirSync(emptyBin, { recursive: true });
    const pyPath = execFileSync("which", ["python3"], { encoding: "utf8" }).trim();
    fs.symlinkSync(pyPath, path.join(emptyBin, "python3"));

    const ev = { tool: "shell", sessionID: "ctg-1", input: { command: "git log" } };
    handleToolBefore(ev, { cwd: workDir, env: makeEnv({ PATH: emptyBin }) });
    assert.match(ev.input.command, /stream_cap\.py|stream-cap/);
  });

  it("polkit_guard denies sudo -S and rewrites simple sudo to pkexec on Linux", { skip: process.platform !== "linux" }, () => {
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "shell", sessionID: "pk-1", input: { command: "sudo -S apt update" } },
          { cwd: workDir, env: makeEnv() },
        ),
      /polkit_guard|sudo -S|denied/i,
    );

    const rwEv = { tool: "shell", sessionID: "pk-2", input: { command: "sudo systemctl restart demo" } };
    handleToolBefore(rwEv, { cwd: workDir, env: makeEnv() });
    assert.match(rwEv.input.command, /pkexec/i);
  });

  it("vault_guard blocks published academic notes and configured locked_dirs while allowing drafts", () => {
    const atlasDir = path.join(fakeHome, ".local", "share", "atlas");
    const pubNote = path.join(atlasDir, "40-academics", "cs101", "published", "final.md");
    const draftNote = path.join(atlasDir, "40-academics", "cs101", "drafts", "final.md");
    const extraLocked = path.join(fakeHome, "locked-vault");
    fs.mkdirSync(path.dirname(pubNote), { recursive: true });
    fs.mkdirSync(path.dirname(draftNote), { recursive: true });
    fs.mkdirSync(extraLocked, { recursive: true });

    const cfgDir = path.join(workDir, "vault-cfg");
    fs.mkdirSync(cfgDir, { recursive: true });
    fs.writeFileSync(
      path.join(cfgDir, ".agy-kit.toml"),
      `[guards.vault_guard]\nlocked_dirs = [${JSON.stringify(extraLocked)}]\n`,
    );

    assert.throws(
      () =>
        handleToolBefore(
          { tool: "write", sessionID: "vg-1", input: { path: pubNote, content: "no" } },
          { cwd: cfgDir, env: makeEnv({ AGY_ATLAS_DIR: atlasDir }) },
        ),
      /vault_guard|locked|published/i,
    );
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "write", sessionID: "vg-2", input: { path: path.join(extraLocked, "x.md"), content: "no" } },
          { cwd: cfgDir, env: makeEnv({ AGY_ATLAS_DIR: atlasDir }) },
        ),
      /vault_guard|locked/i,
    );
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "vg-3", input: { path: draftNote, content: "ok" } },
        { cwd: cfgDir, env: makeEnv({ AGY_ATLAS_DIR: atlasDir }) },
      ),
    );
  });

  it("monitor_integrity_guard locks hooks, plugin files, symlinked ~/.gemini/config, and extra_protected_paths", () => {
    const paths = resolvePluginPaths();
    const realTarget = path.join(fakeHome, "real-hooks.json");
    fs.writeFileSync(realTarget, "{}");
    const geminiDir = path.join(fakeHome, ".gemini", "config");
    fs.mkdirSync(geminiDir, { recursive: true });
    fs.symlinkSync(realTarget, path.join(geminiDir, "hooks.json"));

    assert.throws(
      () =>
        handleToolBefore(
          { tool: "edit", sessionID: "mig-1", input: { path: path.join(paths.hooksDir, "token_guard.py") } },
          { cwd: workDir, env: makeEnv() },
        ),
      /monitor_integrity_guard|immutable/i,
    );
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "edit", sessionID: "mig-2", input: { path: path.join(paths.pluginRoot, "index.mjs") } },
          { cwd: workDir, env: makeEnv() },
        ),
      /monitor_integrity_guard|immutable/i,
    );
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "edit", sessionID: "mig-3", input: { path: realTarget } },
          { cwd: workDir, env: makeEnv() },
        ),
      /monitor_integrity_guard|immutable/i,
    );
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "edit", sessionID: "mig-4", input: { path: realTarget } },
        { cwd: workDir, env: makeEnv({ AGY_ALLOW_GUARD_EDIT: "1" }) },
      ),
    );
    assert.throws(
      () =>
        handleToolBefore(
          {
            tool: "patch",
            sessionID: "mig-patch",
            input: { patchText: `*** Begin Patch\n*** Update File: ${path.join(paths.pluginRoot, "bridge.mjs")}\n*** End Patch` },
          },
          { cwd: workDir, env: makeEnv() },
        ),
      /monitor_integrity_guard|immutable/i,
    );
    assert.throws(
      () =>
        handleToolBefore(
          {
            tool: "shell",
            sessionID: "mig-shell",
            input: { command: `echo nope > ${realTarget}` },
          },
          { cwd: workDir, env: makeEnv() },
        ),
      /monitor_integrity_guard|immutable/i,
    );
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "mig-5", input: { path: path.join(workDir, "README.md"), content: "# ok" } },
        { cwd: workDir, env: makeEnv() },
      ),
    );
  });

  it("coord_guard enforces SQLite WAL stale-read conflict and allows after re-read", () => {
    const coordDir = path.join(workDir, "coord-case");
    fs.mkdirSync(coordDir, { recursive: true });
    const target = path.join(coordDir, "notes.md");
    fs.writeFileSync(target, "v1\n");

    const readEv = { tool: "read", sessionID: "cg-1", input: { path: target, offset: 1, limit: 10 } };
    handleToolBefore(readEv, { cwd: coordDir, env: makeEnv() });
    handleToolAfter(readEv, { cwd: coordDir, env: makeEnv() });

    fs.writeFileSync(target, "v2 external\n");
    assert.throws(
      () =>
        handleToolBefore(
          { tool: "edit", sessionID: "cg-1", input: { path: target } },
          { cwd: coordDir, env: makeEnv() },
        ),
      /STALE_READ_CONFLICT|coord|re-read/i,
    );

    handleToolAfter(readEv, { cwd: coordDir, env: makeEnv() });
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "edit", sessionID: "cg-1", input: { path: target } },
        { cwd: coordDir, env: makeEnv() },
      ),
    );
    assert.ok(fs.existsSync(path.join(fakeHome, ".local", "state", "agy-coord", "coord.db")));
  });

  it("handoff_lint warns strictly on *-handoff*.md writes and never blocks drafts", () => {
    assert.equal(isHandoffMarkdownPath("/tmp/worker-handoff-2026-12-25.md"), true);
    assert.equal(isHandoffMarkdownPath("/tmp/WORKER-HANDOFF.md"), true);
    assert.equal(isHandoffMarkdownPath("/tmp/handoff.md"), false);
    assert.equal(isHandoffMarkdownPath("/tmp/my_handoff.md"), false);
    assert.equal(isHandoffMarkdownPath("/tmp/worker-handoff.txt"), false);
    assert.equal(isHandoffMarkdownPath("/tmp/notes.md"), false);

    const hDir = path.join(workDir, "handoff-case");
    fs.mkdirSync(hDir, { recursive: true });
    const badPath = path.join(hDir, "demo-handoff-2026-12-24.md");

    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "hl-1", input: { path: badPath, content: "# Recap\nDone.\n" } },
        { cwd: hDir, env: makeEnv() },
      ),
    );

    fs.writeFileSync(badPath, "# Recap\nStill broken.\n");
    const messages = [];
    const resMsg = handleToolAfter(
      { tool: "edit", sessionID: "hl-2", input: { path: badPath }, messages },
      { cwd: hDir, env: makeEnv() },
    );
    assert.equal(resMsg.decision, "allow");
    assert.equal(resMsg.warnings.length, 1);
    assert.match(resMsg.warnings[0], /handoff_lint WARN/);
    assert.equal(messages.length, 1);

    const output = { output: "ok" };
    const resOut = handleToolAfter(
      { tool: "edit", sessionID: "hl-2b", input: { path: badPath }, output },
      { cwd: hDir, env: makeEnv() },
    );
    assert.equal(resOut.warnings.length, 1);
    assert.match(output.output, /handoff_lint WARN/);

    const ignoredPath = path.join(hDir, "handoff.md");
    fs.writeFileSync(ignoredPath, "# Ignored filename\n");
    const resSkip = handleToolAfter(
      { tool: "write", sessionID: "hl-skip", input: { path: ignoredPath, content: "# Ignored\n" } },
      { cwd: hDir, env: makeEnv() },
    );
    assert.deepEqual(resSkip.warnings, []);

    const goodPath = path.join(hDir, "valid-handoff-2026-12-24.md");
    const valid = makeValidHandoff();
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "hl-3", input: { path: goodPath, content: valid } },
        { cwd: hDir, env: makeEnv() },
      ),
    );
    fs.writeFileSync(goodPath, valid);
    const resGood = handleToolAfter(
      { tool: "write", sessionID: "hl-3", input: { path: goodPath, content: valid } },
      { cwd: hDir, env: makeEnv() },
    );
    assert.deepEqual(resGood.warnings, []);
  });

  it("trims stale reasoning traces during OpenCode compaction while preserving latest turn", () => {
    const messages = [
      { role: "user", parts: [{ type: "text", text: "Fix bug" }] },
      {
        role: "assistant",
        reasoning_content: "old deep thought",
        parts: [
          { type: "reasoning", text: "step 1 reasoning" },
          { type: "text", text: "Checking file" },
          { type: "tool", name: "read", state: { output: "ok" } },
        ],
      },
      {
        info: { role: "assistant", reasoning: "older info reasoning" },
        content: [
          { type: "thinking", thinking: "inner thinking" },
          { type: "text", text: "Applying fix" },
        ],
      },
      {
        role: "assistant",
        reasoning_content: "latest active thought",
        parts: [
          { type: "reasoning", text: "keep latest reasoning" },
          { type: "text", text: "Done" },
        ],
      },
    ];
    const stats = handleSessionCompaction({ messages }, { env: makeEnv() });
    assert.equal(stats.trimmedMessages, 2);
    assert.equal(stats.trimmedParts, 4);
    assert.ok(stats.trimmedChars > 0);
    assert.equal(messages[0].parts[0].text, "Fix bug");
    assert.equal("reasoning_content" in messages[1], false);
    assert.deepEqual(messages[1].parts.map((p) => p.type), ["text", "tool"]);
    assert.equal("reasoning" in messages[2].info, false);
    assert.deepEqual(messages[2].content.map((p) => p.type), ["text"]);
    assert.equal(messages[3].reasoning_content, "latest active thought");
    assert.deepEqual(messages[3].parts.map((p) => p.type), ["reasoning", "text"]);

    const envZero = handleSessionCompaction(
      { messages: [{ role: "assistant", reasoning_content: "drop me" }] },
      { env: makeEnv({ AGY_OC_KEEP_REASONING_TURNS: "0" }) },
    );
    assert.equal(envZero.trimmedMessages, 1);

    const emptyStats = trimStaleReasoning(null);
    assert.deepEqual(emptyStats, { trimmedMessages: 0, trimmedParts: 0, trimmedChars: 0 });
  });
});

describe("smart-strict tdd_gate", () => {
  it("blocks all required code extensions before Red test and allows docs/configs", () => {
    const tddDir = path.join(workDir, "tdd-strict");
    fs.mkdirSync(tddDir, { recursive: true });
    const env = makeEnv();

    const codeFiles = [
      "a.py", "a.rs", "a.js", "a.mjs", "a.ts", "a.tsx",
      "a.go", "a.java", "a.c", "a.h", "a.cpp", "a.cs", "a.sh",
    ];
    for (const fname of codeFiles) {
      assert.throws(
        () =>
          handleToolBefore(
            { tool: "write", sessionID: "tdd-code", input: { path: path.join(tddDir, fname), content: "x" } },
            { cwd: tddDir, env },
          ),
        /TDD Gate|Red/i,
        `expected code file ${fname} to be blocked before Red test`,
      );
    }

    const docFiles = [
      "README.md", "Cargo.toml", "config.json", "ci.yml", "app.yaml",
      "notes.txt", ".gitignore", ".env.example", "LICENSE",
    ];
    for (const fname of docFiles) {
      assert.doesNotThrow(
        () =>
          handleToolBefore(
            { tool: "write", sessionID: "tdd-docs", input: { path: path.join(tddDir, fname), content: "ok" } },
            { cwd: tddDir, env },
          ),
        `expected doc/config file ${fname} to pass`,
      );
    }
  });

  it("supports full Red -> edit -> needs_retest -> Green lifecycle with node --test", () => {
    const tddDir = path.join(workDir, "tdd-cycle");
    fs.mkdirSync(tddDir, { recursive: true });
    const env = makeEnv();
    const sid = "tdd-cycle-1";
    const testFile = path.join(tddDir, "mod.test.mjs");
    const prodFile = path.join(tddDir, "mod.mjs");

    // Test file write allowed in idle
    assert.doesNotThrow(() =>
      handleToolBefore({ tool: "write", sessionID: sid, input: { path: testFile, content: "// test" } }, { cwd: tddDir, env }),
    );
    // Failing node --test transitions to red_verified
    handleToolAfter(
      {
        tool: "shell",
        sessionID: sid,
        input: { command: "node --test mod.test.mjs" },
        output: "not ok 1 - fails\nℹ fail 1\n",
        exitCode: 1,
      },
      { cwd: tddDir, env },
    );
    // Production edit now allowed
    assert.doesNotThrow(() =>
      handleToolBefore({ tool: "write", sessionID: sid, input: { path: prodFile, content: "export const x = 1;" } }, { cwd: tddDir, env }),
    );
    handleToolAfter(
      { tool: "write", sessionID: sid, input: { path: prodFile, content: "export const x = 1;" } },
      { cwd: tddDir, env },
    );
    // Idle requests continuation while needs_retest
    const idleNeed = handleSessionIdle({ sessionID: sid }, { cwd: tddDir, env });
    assert.equal(idleNeed.decision, "continue");

    // Passing node --test transitions to green_verified
    handleToolAfter(
      {
        tool: "shell",
        sessionID: sid,
        input: { command: "node --test mod.test.mjs" },
        output: "ok 1 - passes\nℹ pass 1\nℹ fail 0\n",
        exitCode: 0,
      },
      { cwd: tddDir, env },
    );
    const idleDone = handleSessionIdle({ sessionID: sid }, { cwd: tddDir, env });
    assert.notEqual(idleDone.decision, "continue");
  });

  it("honors .agy-kit.toml [guards] tdd_gate = false and AGY_TDD_GATE=0 opt-outs while keeping characterization locked", () => {
    const optDir = path.join(workDir, "tdd-optout");
    fs.mkdirSync(optDir, { recursive: true });
    fs.writeFileSync(path.join(optDir, ".agy-kit.toml"), "[guards]\ntdd_gate = false\n");
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "tdd-opt-1", input: { path: path.join(optDir, "app.py"), content: "print(1)" } },
        { cwd: optDir, env: makeEnv() },
      ),
    );
    assert.throws(
      () =>
        handleToolBefore(
          {
            tool: "write",
            sessionID: "tdd-opt-char",
            input: { path: path.join(optDir, "tests", "characterization", "base.py"), content: "x" },
          },
          { cwd: optDir, env: makeEnv() },
        ),
      /characterization/i,
    );

    const envOptDir = path.join(workDir, "tdd-env-optout");
    fs.mkdirSync(envOptDir, { recursive: true });
    fs.writeFileSync(path.join(envOptDir, ".tdd-gate"), "");
    assert.doesNotThrow(() =>
      handleToolBefore(
        { tool: "write", sessionID: "tdd-opt-2", input: { path: path.join(envOptDir, "app.rs"), content: "fn main(){}" } },
        { cwd: envOptDir, env: makeEnv({ AGY_TDD_GATE: "0" }) },
      ),
    );
  });
});

describe("fail-closed across all 4 lifecycle hooks", () => {
  const hookCalls = [
    ["execute.before", (cwd, env) => handleToolBefore({ tool: "read", sessionID: "fc", input: { path: path.join(cwd, "a.txt") } }, { cwd, env })],
    ["execute.after", (cwd, env) => handleToolAfter({ tool: "read", sessionID: "fc", input: { path: path.join(cwd, "a.txt") } }, { cwd, env })],
    ["experimental.step", (cwd, env) => handleSessionStep({ sessionID: "fc", messages: [] }, { cwd, env })],
    ["experimental.idle", (cwd, env) => handleSessionIdle({ sessionID: "fc" }, { cwd, env })],
  ];

  it("fails closed when python3 is missing", () => {
    const emptyBin = path.join(tmpRoot, "no-python-bin");
    fs.mkdirSync(emptyBin, { recursive: true });
    const env = makeEnv({ PATH: emptyBin });
    for (const [name, fn] of hookCalls) {
      assert.throws(() => fn(workDir, env), /failed closed|python/i, `${name} must fail closed when python3 missing`);
    }
  });

  it("fails closed when python3 < 3.11", () => {
    const pyDir = makeFakePythonDir("old", "echo 'Python 3.10.12' >&2; exit 0");
    const env = makeEnv({ PATH: pyDir });
    for (const [name, fn] of hookCalls) {
      assert.throws(() => fn(workDir, env), /failed closed|3\.11|python/i, `${name} must fail closed on Python <3.11`);
    }
  });

  it("fails closed when guard script is missing", () => {
    const emptyEngine = path.join(tmpRoot, "missing-engine");
    fs.mkdirSync(emptyEngine, { recursive: true });
    const opts = { cwd: workDir, env: makeEnv(), engineDir: emptyEngine };
    assert.throws(() => handleToolBefore({ tool: "read", sessionID: "fc", input: { path: "a.txt" } }, opts), /failed closed|missing|hook_runner/i);
    assert.throws(() => handleToolAfter({ tool: "read", sessionID: "fc", input: { path: "a.txt" } }, opts), /failed closed|missing|hook_runner/i);
    assert.throws(() => handleSessionStep({ sessionID: "fc", messages: [] }, opts), /failed closed|missing|hook_runner/i);
    assert.throws(() => handleSessionIdle({ sessionID: "fc" }, opts), /failed closed|missing|hook_runner/i);
  });

  it("fails closed when guard subprocess crashes or returns invalid JSON", () => {
    const crashDir = makeFakePythonDir("crash", "echo 'boom' >&2; exit 1");
    for (const [name, fn] of hookCalls) {
      assert.throws(() => fn(workDir, makeEnv({ PATH: crashDir })), /failed closed|boom|exit/i, `${name} must fail closed on crash`);
    }

    const badJsonDir = makeFakePythonDir("badjson", "echo 'not-json'");
    for (const [name, fn] of hookCalls) {
      assert.throws(() => fn(workDir, makeEnv({ PATH: badJsonDir })), /failed closed|json/i, `${name} must fail closed on bad JSON`);
    }
  });

  it("fails closed when guard subprocess times out", () => {
    const slowDir = makeFakePythonDir("slow", "sleep 2");
    const env = makeEnv({ PATH: slowDir });
    const opts = { cwd: workDir, env, timeoutMs: 120 };
    assert.throws(() => handleToolBefore({ tool: "read", sessionID: "fc", input: { path: "a.txt" } }, opts), /failed closed|timeout|ETIMEDOUT/i);
    assert.throws(() => handleToolAfter({ tool: "read", sessionID: "fc", input: { path: "a.txt" } }, opts), /failed closed|timeout|ETIMEDOUT/i);
    assert.throws(() => handleSessionStep({ sessionID: "fc", messages: [] }, opts), /failed closed|timeout|ETIMEDOUT/i);
    assert.throws(() => handleSessionIdle({ sessionID: "fc" }, opts), /failed closed|timeout|ETIMEDOUT/i);
  });

  it("index.mjs setup registers all 4 hooks and propagates errors without swallowing", async () => {
    const prevPath = process.env.PATH;
    const emptyBin = path.join(tmpRoot, "idx-empty-bin");
    fs.mkdirSync(emptyBin, { recursive: true });
    try {
      const { toolHooks, sessionHooks } = await registerPluginHooks(workDir);
      assert.ok(toolHooks.has("execute.before"));
      assert.ok(toolHooks.has("execute.after"));
      assert.ok(sessionHooks.has("experimental.step"));
      assert.ok(sessionHooks.has("compaction"));
      assert.ok(sessionHooks.has("experimental.idle"));

      const compactMsgs = [
        { role: "assistant", reasoning_content: "stale" },
        { role: "assistant", reasoning_content: "latest" },
      ];
      const compactRes = await sessionHooks.get("compaction")({ messages: compactMsgs });
      assert.equal(compactRes.trimmedMessages, 1);
      assert.equal("reasoning_content" in compactMsgs[0], false);
      assert.equal(compactMsgs[1].reasoning_content, "latest");

      process.env.PATH = emptyBin;
      await assert.rejects(() => toolHooks.get("execute.before")({ tool: "read", sessionID: "s", input: { path: "a.txt" } }), /failed closed/i);
      await assert.rejects(() => toolHooks.get("execute.after")({ tool: "read", sessionID: "s", input: { path: "a.txt" } }), /failed closed/i);
      await assert.rejects(() => sessionHooks.get("experimental.step")({ sessionID: "s", messages: [] }), /failed closed/i);
      await assert.rejects(() => sessionHooks.get("experimental.idle")({ sessionID: "s" }), /failed closed/i);
    } finally {
      process.env.PATH = prevPath;
    }
  });
});

describe("skills loader, CLI helpers, and Zero-PII check", () => {
  it("loads all 15 read-only skills from ../../modules/skills and rejects traversal", () => {
    const skills = loadSkills();
    assert.equal(skills.length, 15);
    assert.ok(skills.some((s) => s.name === "audit"));
    assert.ok(skills.some((s) => s.name === "proof-ladder"));
    assert.throws(() => loadSkill("../hooks"), /invalid|traversal/i);
  });

  it("cli.mjs runs skills, prove-it, handoff-check, init-atlas, and doctor cleanly in isolated HOME", () => {
    const skillsOut = JSON.parse(execFileSync("node", [CLI_PATH, "skills", "--json"], { env: makeEnv(), encoding: "utf8" }));
    assert.equal(skillsOut.length, 15);

    const proveOut = JSON.parse(
      execFileSync(
        "node",
        [CLI_PATH, "prove-it", "--json", "--", "node", "-e", "console.log('1 test passed')"],
        { env: makeEnv(), encoding: "utf8" },
      ),
    );
    assert.equal(proveOut.verdict, "PASS");

    const handoffFile = path.join(workDir, "cli-handoff-2026-12-24.md");
    fs.writeFileSync(handoffFile, makeValidHandoff());
    const hoOut = JSON.parse(
      execFileSync("node", [CLI_PATH, "handoff-check", handoffFile, "--json"], { env: makeEnv(), encoding: "utf8" }),
    );
    assert.equal(hoOut.ok, true);

    const badHandoffFile = path.join(workDir, "bad-cli-handoff-2026-12-25.md");
    fs.writeFileSync(badHandoffFile, "# incomplete\n");
    assert.throws(() =>
      execFileSync("node", [CLI_PATH, "handoff-check", badHandoffFile, "--json"], { env: makeEnv(), encoding: "utf8" }),
    );

    const atlasDest = path.join(fakeHome, "my-atlas");
    const atlasOut = JSON.parse(
      execFileSync("node", [CLI_PATH, "init-atlas", atlasDest, "--json"], { env: makeEnv(), encoding: "utf8" }),
    );
    assert.equal(atlasOut.ok, true);
    assert.ok(fs.existsSync(path.join(atlasDest, "00-ATLAS.md")));
    assert.throws(() =>
      execFileSync("node", [CLI_PATH, "init-atlas", atlasDest, "--json"], { env: makeEnv(), encoding: "utf8" }),
    );
    const atlasForce = JSON.parse(
      execFileSync("node", [CLI_PATH, "init-atlas", atlasDest, "--force", "--json"], { env: makeEnv(), encoding: "utf8" }),
    );
    assert.equal(atlasForce.ok, true);

    const docOut = JSON.parse(execFileSync("node", [CLI_PATH, "doctor", "--json"], { env: makeEnv(), encoding: "utf8" }));
    assert.equal(docOut.ok, true);
  });

  it("experimental.step runs time_awareness + coord_guard using isolated XDG state", () => {
    const messages = [];
    const injected = handleSessionStep({ sessionID: "step-1", messages }, { cwd: workDir, env: makeEnv() });
    assert.ok(Array.isArray(injected));
    assert.ok(injected.length >= 1);
    assert.equal(messages.length, injected.length);
    assert.ok(fs.existsSync(path.join(fakeHome, ".local", "state", "agy-time", "sessions.db")));
  });
});
