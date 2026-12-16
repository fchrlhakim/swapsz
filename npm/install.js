#!/usr/bin/env node
"use strict";

// Explicit setup command for npm and bun.
const { ensureVenv, venvDir } = require("./lib/bootstrap");

try {
  process.stderr.write("swapsz: preparing a private Python environment (one-time setup)...\n");
  ensureVenv();
  process.stderr.write(`swapsz: ready (venv: ${venvDir()}).\n`);
} catch (err) {
  console.error(`swapsz: setup failed: ${err.message}`);
  process.exitCode = 1;
}
