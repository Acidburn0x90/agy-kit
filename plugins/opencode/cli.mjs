#!/usr/bin/env node
import { spawnSync } from "node:child_process";
import path from "node:path";

import { loadSkill, loadSkills, resolvePluginPaths } from "./config.mjs";

function runPythonScript(scriptPath, args, { env = process.env } = {}) {
  const res = spawnSync("python3", ["-B", scriptPath, ...args], {
    stdio: "inherit",
    env: { ...env, PYTHONDONTWRITEBYTECODE: "1" },
  });
  if (res.error) {
    process.stderr.write(`agy-kit-opencode: failed to run ${path.basename(scriptPath)}: ${res.error.message}\n`);
    return 1;
  }
  return typeof res.status === "number" ? res.status : 1;
}

function main(argv = process.argv.slice(2)) {
  const paths = resolvePluginPaths();
  const cmd = argv[0];
  const rest = argv.slice(1);

  if (!cmd || cmd === "-h" || cmd === "--help" || cmd === "help") {
    process.stdout.write(
      [
        "Usage: agy-kit-opencode <command> [args...]",
        "",
        "Commands:",
        "  skills [--json]               List portable skills from modules/skills (read-only)",
        "  skill <name>                  Print SKILL.md for a named skill (read-only)",
        "  prove-it [args...]            Run modules/hooks/prove_it.py",
        "  handoff-check <file> [--json] Validate 6-section handoff contract",
        "  init-atlas [dest] [--force]   Scaffold Atlas L0-L3 starter vault",
        "  config [--cwd <dir>] [--json] Show effective merged TOML guard config",
        "  doctor [--cwd <dir>] [--json] Verify Python >=3.11, guards, skills, and Atlas starter",
        "",
      ].join("\n"),
    );
    return 0;
  }

  if (cmd === "skills") {
    const skills = loadSkills({ skillsDir: paths.skillsDir });
    if (rest.includes("--json")) {
      process.stdout.write(`${JSON.stringify(skills, null, 2)}\n`);
    } else {
      for (const s of skills) {
        process.stdout.write(`${s.name}\t${s.description}\n`);
      }
    }
    return 0;
  }

  if (cmd === "skill") {
    const name = rest[0];
    if (!name) {
      process.stderr.write("agy-kit-opencode: skill requires <name>\n");
      return 2;
    }
    try {
      process.stdout.write(loadSkill(name, { skillsDir: paths.skillsDir }));
      return 0;
    } catch (err) {
      process.stderr.write(`${err.message}\n`);
      return 1;
    }
  }

  if (cmd === "prove-it") {
    return runPythonScript(path.join(paths.hooksDir, "prove_it.py"), rest);
  }

  if (cmd === "handoff-check") {
    return runPythonScript(path.join(paths.engineDir, "handoff_lint.py"), rest);
  }

  if (cmd === "init-atlas") {
    return runPythonScript(
      path.join(paths.engineDir, "init_atlas.py"),
      ["--starter-dir", paths.atlasStarterDir, ...rest],
    );
  }

  if (cmd === "config") {
    return runPythonScript(
      path.join(paths.engineDir, "hook_runner.py"),
      ["--dump-config", "--hooks-dir", paths.hooksDir, "--plugin-root", paths.pluginRoot, ...rest],
    );
  }

  if (cmd === "doctor") {
    return runPythonScript(
      path.join(paths.engineDir, "hook_runner.py"),
      ["--doctor", "--hooks-dir", paths.hooksDir, "--plugin-root", paths.pluginRoot, ...rest],
    );
  }

  process.stderr.write(`agy-kit-opencode: unknown command '${cmd}'\n`);
  return 2;
}

process.exitCode = main();
