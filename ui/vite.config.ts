/// <reference types="vitest/config" />
// Builds the search page into the Python package, where `irisk-rag serve` serves it (FD8). The
// built files are committed, so the Mac and the server need no Node.js.
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import react from '@vitejs/plugin-react';
import { defineConfig, type Plugin } from 'vite';

const UI_DIR = fileURLToPath(new URL('.', import.meta.url));
const OUT_DIR = join(UI_DIR, '..', 'src', 'irisk_context_rag', 'web', 'static');

// The files the build is made from. tests/test_ui_build.py computes the same fingerprint in
// Python and fails when the committed build is older than these files: keep the two in step.
const ROOT_FILES = [
  'index.html',
  'package-lock.json',
  'package.json',
  'postcss.config.cjs',
  'tsconfig.json',
  'vite.config.ts',
];
const SOURCE_DIRS = ['public', 'src'];

function filesUnder(dir: string): string[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    if (entry.name.startsWith('.')) return []; // Such as the .DS_Store that Finder leaves.
    const path = join(dir, entry.name);
    return entry.isDirectory() ? filesUnder(path) : [path];
  });
}

export function sourceFingerprint(uiDir: string = UI_DIR): string {
  const paths = [
    ...ROOT_FILES.map((name) => join(uiDir, name)),
    ...SOURCE_DIRS.flatMap((name) => filesUnder(join(uiDir, name))),
  ];
  const lines = paths
    .map((path) => relative(uiDir, path).split(sep).join('/'))
    .sort()
    .map((name) => {
      // Line endings don't count, so a Windows checkout gives the same fingerprint.
      const text = readFileSync(join(uiDir, name)).toString('latin1').replaceAll('\r\n', '\n');
      const digest = createHash('sha256').update(Buffer.from(text, 'latin1')).digest('hex');
      return `${name}\n${digest}\n`;
    });
  return createHash('sha256').update(lines.join('')).digest('hex');
}

function buildInfo(): Plugin {
  return {
    name: 'irisk-build-info',
    apply: 'build',
    closeBundle() {
      const info = {
        source_sha256: sourceFingerprint(),
        note: 'Written by npm run build in ui/. tests/test_ui_build.py checks it against ui/.',
      };
      writeFileSync(join(OUT_DIR, 'build-info.json'), `${JSON.stringify(info, null, 2)}\n`);
    },
  };
}

export default defineConfig({
  plugins: [react(), buildInfo()],
  build: {
    outDir: OUT_DIR,
    emptyOutDir: true,
    // Fixed names, so a new build changes the same committed files instead of adding new ones.
    // The server asks the browser to check for a newer copy on each load (Cache-Control).
    rolldownOptions: {
      output: {
        entryFileNames: 'assets/index.js',
        chunkFileNames: 'assets/[name].js',
        assetFileNames: 'assets/[name][extname]',
      },
    },
  },
  server: {
    // npm run dev serves the page with live reload, and sends /api to a running irisk-rag serve.
    proxy: { '/api': { target: 'http://127.0.0.1:8080', changeOrigin: true } },
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./test/setup.ts'],
    include: ['test/**/*.test.{ts,tsx}'],
  },
});
