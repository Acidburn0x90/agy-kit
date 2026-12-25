import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const DEFAULT_PLUGIN_ROOT = path.dirname(fileURLToPath(import.meta.url));
const SAFE_SKILL_NAME_RE = /^[a-z0-9][a-z0-9._-]*$/;

export function resolvePluginPaths({ pluginRoot = DEFAULT_PLUGIN_ROOT } = {}) {
  const resolvedPlugin = path.resolve(pluginRoot);
  const repoRoot = path.resolve(resolvedPlugin, "..", "..");
  return {
    pluginRoot: resolvedPlugin,
    repoRoot,
    engineDir: path.join(resolvedPlugin, "engine"),
    hooksDir: path.join(repoRoot, "modules", "hooks"),
    skillsDir: path.join(repoRoot, "modules", "skills"),
    atlasStarterDir: path.join(repoRoot, "modules", "atlas-starter"),
  };
}

export function resolveXdgDirs(env = process.env) {
  const homeRaw = typeof env.HOME === "string" ? env.HOME.trim() : "";
  const home = homeRaw && path.isAbsolute(homeRaw) ? homeRaw : os.homedir();

  const pick = (key, fallbackRel) => {
    const raw = typeof env[key] === "string" ? env[key].trim() : "";
    return raw && path.isAbsolute(raw) ? raw : path.join(home, fallbackRel);
  };

  const runtimeRaw = typeof env.XDG_RUNTIME_DIR === "string" ? env.XDG_RUNTIME_DIR.trim() : "";
  const runtimeDir =
    runtimeRaw && path.isAbsolute(runtimeRaw)
      ? runtimeRaw
      : path.join(os.tmpdir(), `agy-runtime-${typeof process.getuid === "function" ? process.getuid() : "user"}`);

  return {
    home,
    configHome: pick("XDG_CONFIG_HOME", ".config"),
    dataHome: pick("XDG_DATA_HOME", path.join(".local", "share")),
    stateHome: pick("XDG_STATE_HOME", path.join(".local", "state")),
    cacheHome: pick("XDG_CACHE_HOME", ".cache"),
    binHome: pick("XDG_BIN_HOME", path.join(".local", "bin")),
    runtimeDir,
  };
}

function parseSkillFrontmatter(raw, fallbackName) {
  const lines = raw.split(/\r?\n/);
  const meta = { name: fallbackName, description: "" };
  if (lines[0]?.trim() !== "---") return meta;
  let end = -1;
  for (let i = 1; i < lines.length; i += 1) {
    if (lines[i].trim() === "---") {
      end = i;
      break;
    }
  }
  if (end === -1) return meta;
  for (let i = 1; i < end; i += 1) {
    const line = lines[i];
    const sep = line.indexOf(":");
    if (sep === -1) continue;
    const key = line.slice(0, sep).trim();
    const val = line.slice(sep + 1).trim().replace(/^["']|["']$/g, "");
    if (key === "name" && val) meta.name = val;
    if (key === "description") meta.description = val;
  }
  return meta;
}

export function loadSkills({ skillsDir = resolvePluginPaths().skillsDir } = {}) {
  if (!fs.existsSync(skillsDir)) {
    throw new Error(`agy-kit[opencode]: skills directory missing: ${skillsDir}`);
  }
  const entries = fs.readdirSync(skillsDir, { withFileTypes: true });
  const skills = [];
  for (const entry of entries) {
    if (!entry.isDirectory() || entry.isSymbolicLink() || entry.name.startsWith(".")) continue;
    if (!SAFE_SKILL_NAME_RE.test(entry.name)) continue;
    const skillDir = path.join(skillsDir, entry.name);
    const skillPath = path.join(skillDir, "SKILL.md");
    if (!fs.existsSync(skillPath)) continue;
    const stat = fs.lstatSync(skillPath);
    if (!stat.isFile() || stat.isSymbolicLink()) continue;
    const raw = fs.readFileSync(skillPath, "utf8");
    const meta = parseSkillFrontmatter(raw, entry.name);
    skills.push({
      name: meta.name,
      description: meta.description,
      dir: skillDir,
      path: skillPath,
    });
  }
  skills.sort((a, b) => a.name.localeCompare(b.name));
  return skills;
}

export function loadSkill(name, { skillsDir = resolvePluginPaths().skillsDir } = {}) {
  const clean = String(name || "").trim();
  if (!clean || clean.includes("/") || clean.includes("\\") || clean.includes("..") || !SAFE_SKILL_NAME_RE.test(clean)) {
    throw new Error(`agy-kit[opencode]: invalid skill name (path traversal rejected): '${clean}'`);
  }
  const baseReal = fs.realpathSync(skillsDir);
  const candidate = path.join(baseReal, clean, "SKILL.md");
  if (!fs.existsSync(candidate)) {
    throw new Error(`agy-kit[opencode]: skill not found: '${clean}'`);
  }
  const resolved = fs.realpathSync(candidate);
  if (!resolved.startsWith(baseReal + path.sep)) {
    throw new Error(`agy-kit[opencode]: skill path escapes skills directory: '${clean}'`);
  }
  return fs.readFileSync(resolved, "utf8");
}
