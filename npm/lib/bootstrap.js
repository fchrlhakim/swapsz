"use strict";

/**
 * Bootstrap a private Python virtualenv for the swapsz CLI.
 *
 * npm/bun users get the real Python program: the wrapper creates a venv under
 * `$SWAPSZ_HOME/swapsz-venv` (or `$SWAPSZ_VENV`), installs this package into it, and
 * reuses it on every later run.
 */

const { spawnSync } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const PKG_ROOT = path.resolve(__dirname, "..", "..");
const PKG_VERSION = require(path.join(PKG_ROOT, "package.json")).version;
const MIN_PYTHON = [3, 12];
const MARKER_NAME = ".swapsz-installed";
function run(cmd, args, options) {
  return spawnSync(cmd, args, { stdio: "inherit", ...options });
}

function step(cmd, args, options) {
  const result = run(cmd, args, options);
  if (result.error) throw result.error;
  if (result.status !== 0) {
    throw new Error(`'${cmd} ${args.join(" ")}' failed with exit code ${result.status}`);
  }
  return result;
}

function swapszHome() {
  const override = (process.env.SWAPSZ_HOME || "").trim();
  return override ? path.resolve(override) : path.join(os.homedir(), ".szswap");
}

function venvDir() {
  const override = (process.env.SWAPSZ_VENV || "").trim();
  return override ? path.resolve(override) : path.join(swapszHome(), "swapsz-venv");
}

function venvPython(dir) {
  const base = dir || venvDir();
  return process.platform === "win32"
    ? path.join(base, "Scripts", "python.exe")
    : path.join(base, "bin", "python");
}

function findPython() {
  const explicit = (process.env.SWAPSZ_PYTHON || "").trim();
  const cmd = explicit || (process.platform === "win32" ? "python" : "python3");
  const check = spawnSync(cmd, [
    "-I", "-c",
    "import sys; print(sys.executable); sys.exit(sys.version_info < (3, 12))",
  ], { encoding: "utf8" });
  if (check.error || check.status !== 0 || !check.stdout.trim()) {
    throw new Error(`Python >= ${MIN_PYTHON.join(".")} required at '${cmd}'. Set SWAPSZ_PYTHON to the interpreter path.`);
  }
  return check.stdout.trim();
}

function markerPath(dir) {
  return path.join(dir || venvDir(), MARKER_NAME);
}

function readMarker(dir) {
  try {
    return JSON.parse(fs.readFileSync(markerPath(dir), "utf8"));
  } catch {
    return null;
  }
}

/**
 * Hash the packaged Python sources so `npm install`-ing a new build of the same
 * version still refreshes the venv (git checkouts and local symlinks change).
 */
function sourceFingerprint() {
  const digest = crypto.createHash("sha256");
  digest.update(PKG_VERSION);
  const pyproject = path.join(PKG_ROOT, "pyproject.toml");
  if (fs.existsSync(pyproject)) digest.update(fs.readFileSync(pyproject));
  const srcDir = path.join(PKG_ROOT, "src", "swapsz");
  function hashDirectory(directory, prefix) {
    const entries = fs.readdirSync(directory, { withFileTypes: true });
    entries.sort((a, b) => a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
    for (const entry of entries) {
      const file = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        hashDirectory(file, prefix + entry.name + "/");
      } else if (entry.isFile() && entry.name.endsWith(".py")) {
        digest.update(prefix + entry.name);
        digest.update(fs.readFileSync(file));
      }
    }
  }
  hashDirectory(srcDir, "");
  return digest.digest("hex");
}

function venvUsable(dir) {
  const python = venvPython(dir);
  if (!fs.existsSync(python)) return false;
  const marker = readMarker(dir);
  if (!marker || marker.version !== PKG_VERSION) return false;
  if (marker.sourceHash !== sourceFingerprint()) return false;
  if (marker.python !== findPython()) return false;
  const probe = spawnSync(python, ["-I", "-c", "import pip, swapsz.cli"], { stdio: "ignore" });
  return probe.status === 0;
}

function createVenv(dir, python) {
  step(python, ["-I", "-m", "venv", dir]);
  step(venvPython(dir), [
    "-I",
    "-m",
    "pip",
    "install",
    "--quiet",
    "--upgrade",
    "--disable-pip-version-check",
    PKG_ROOT,
  ]);
}

/**
 * Ensure the venv exists, is up to date, and can import swapsz.
 * @returns {string} absolute path to the venv python interpreter
 */
function ensureVenv({ force = false } = {}) {
  const dir = venvDir();
  if (!force && venvUsable(dir)) return venvPython(dir);

  const python = findPython();
  // Venv launchers contain absolute paths. Build at the final location, never
  // over a previous interpreter's symlinks, and restore the old venv on failure.
  fs.mkdirSync(path.dirname(dir), { recursive: true });
  let backup;
  if (fs.existsSync(dir)) {
    if (!fs.lstatSync(dir).isDirectory() || !fs.existsSync(path.join(dir, "pyvenv.cfg")) ||
        !fs.existsSync(markerPath(dir))) {
      throw new Error(`Refusing to replace an unmanaged directory: ${dir}. Set SWAPSZ_VENV to a new path.`);
    }
    backup = dir + ".backup-" + crypto.randomUUID();
    fs.renameSync(dir, backup);
  }
  let created = false;
  try {
    fs.mkdirSync(dir, { mode: 0o700 });
    created = true;
    createVenv(dir, python);
    step(venvPython(dir), ["-I", "-c", "import pip, swapsz.cli"]);
    const marker = {
      version: PKG_VERSION,
      sourceHash: sourceFingerprint(),
      python,
      installedAt: new Date().toISOString(),
    };
    fs.writeFileSync(markerPath(dir), JSON.stringify(marker, null, 2) + "\n", { mode: 0o600 });
  } catch (err) {
    if (created) fs.rmSync(dir, { recursive: true, force: true });
    if (backup && !fs.existsSync(dir)) fs.renameSync(backup, dir);
    throw err;
  }
  if (backup) fs.rmSync(backup, { recursive: true, force: true });
  return venvPython(dir);
}

module.exports = {
  PKG_ROOT,
  PKG_VERSION,
  ensureVenv,
  findPython,
  sourceFingerprint,
  swapszHome,
  venvDir,
  venvPython,
};
