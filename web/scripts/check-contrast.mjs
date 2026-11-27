/**
 * Verifies WCAG 2.1 AA contrast ratios for all color token pairings declared in src/styles/tokens.css.
 * Exits non-zero if any text pair falls below 4.5:1.
 */
import fs from 'node:fs';
import path from 'node:path';
import process from 'node:process';

const tokensPath = path.resolve(process.cwd(), 'src/styles/tokens.css');
const css = fs.readFileSync(tokensPath, 'utf8');

const palette = {};
for (const match of css.matchAll(/(--color-[a-z-]+)\s*:\s*(#[0-9A-Fa-f]{6})\s*;/g)) {
  palette[match[1]] = match[2];
}

function hexToRgb(hex) {
  const raw = hex.replace('#', '');
  return [
    parseInt(raw.slice(0, 2), 16),
    parseInt(raw.slice(2, 4), 16),
    parseInt(raw.slice(4, 6), 16),
  ];
}

function relLuminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((v) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a, b) {
  const l1 = relLuminance(a);
  const l2 = relLuminance(b);
  return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
}

const pairs = [
  ['navy ink on surface', '--color-ink', '--color-surface', 4.5],
  ['navy ink on mint ground', '--color-ink', '--color-ground', 4.5],
  ['navy ink on sky mist', '--color-ink', '--color-sky', 4.5],
  ['navy ink on calm aqua', '--color-ink', '--color-aqua', 4.5],
  ['muted steel on surface', '--color-muted', '--color-surface', 4.5],
  ['muted steel on mint ground', '--color-muted', '--color-ground', 4.5],
  ['steel cerulean on surface', '--color-signal', '--color-surface', 4.5],
  ['surface on steel cerulean (primary btn)', '--color-surface', '--color-signal', 4.5],
  ['sky mist on navy header', '--color-sky', '--color-ink', 4.5],
  ['surface on navy (redaction bar)', '--color-surface', '--color-ink', 4.5],
  ['crimson on surface', '--color-crimson', '--color-surface', 4.5],
  ['crimson on mint ground', '--color-crimson', '--color-ground', 4.5],
];

let failed = 0;
for (const [label, fgKey, bgKey, minRatio] of pairs) {
  const fg = palette[fgKey];
  const bg = palette[bgKey];
  if (!fg || !bg) {
    console.error(`MISSING TOKEN for ${label}: ${fgKey}=${fg} ${bgKey}=${bg}`);
    failed += 1;
    continue;
  }
  const ratio = contrast(fg, bg);
  const pass = ratio >= minRatio;
  console.log(`${pass ? 'PASS' : 'FAIL'} ${label.padEnd(40)} ${ratio.toFixed(2)}:1 (min ${minRatio}:1)`);
  if (!pass) failed += 1;
}

if (failed > 0) {
  console.error(`Contrast check failed on ${failed} pair(s).`);
  process.exit(1);
}
console.log(`All ${pairs.length} WCAG AA contrast checks passed.`);
