#!/usr/bin/env node
"use strict";

// Explicit setup command for npm and bun.
const { ensureVenv, venvDir } = require("./lib/bootstrap");

try {
  process.stderr.write("szswap: preparing a private Python environment (one-time setup)...\n");
  ensureVenv();
  process.stderr.write(`szswap: ready (venv: ${venvDir()}).\n`);
} catch (err) {
  console.error(`szswap: setup failed: ${err.message}`);
  process.exitCode = 1;
}
