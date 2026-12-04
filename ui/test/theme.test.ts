import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { theme } from '../src/theme';

// Read from disk: Vitest doesn't load CSS as text. A path, not a URL object, as jsdom replaces URL.
const CSS_FILE = join(dirname(fileURLToPath(import.meta.url)), '..', 'src', 'theme.css');

describe('the dark colours', () => {
  it('are the same in theme.ts and in the stylesheet that draws the page before the app runs', () => {
    const css = readFileSync(CSS_FILE, 'utf-8');
    const inCss = [...css.matchAll(/--mantine-color-dark-(\d): (#[0-9a-f]{6});/g)].map(
      (match) => [Number(match[1]), match[2]] as const,
    );
    expect(inCss.map(([shade]) => shade)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
    expect(inCss.map(([, colour]) => colour)).toEqual(theme.colors?.dark);
  });
});
