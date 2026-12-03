import { describe, expect, it } from 'vitest';
import { documentName, place, sharePointLink } from '../src/search/format';
import { result } from './helpers';

const NOWHERE = { section: null, page: null, end_page: null, start_line: null, end_line: null };

describe('place', () => {
  it.each([
    [{ ...NOWHERE }, ''],
    [{ ...NOWHERE, section: 'A > B' }, 'A > B'],
    [{ ...NOWHERE, page: 3, end_page: 3 }, 'page 3'],
    [{ ...NOWHERE, section: 'Intro', page: 3, end_page: 5 }, 'Intro · pages 3–5'],
    [{ ...NOWHERE, start_line: 7, end_line: 7 }, 'line 7'],
    [{ ...NOWHERE, page: 2, end_page: null, start_line: 7, end_line: 9 }, 'page 2'],
  ])('describes %o as %s', (location, expected) => {
    expect(place(location)).toBe(expected);
  });
});

describe('documentName', () => {
  it.each([
    ['/Users/a/Approved/Ünïcode name.pdf', 'Ünïcode name.pdf'],
    ['C:\\docs\\plan.docx', 'plan.docx'],
    ['plain.txt', 'plain.txt'],
  ])('names %s as %s', (path, expected) => {
    expect(documentName({ ...result().source, path })).toBe(expected);
  });
});

describe('sharePointLink', () => {
  it('keeps an https link exactly as the index has it', () => {
    const link = 'https://example.sharepoint.com/sites/A/Shared%20Documents/%C3%9C.pdf';
    expect(sharePointLink(link)).toBe(link);
  });

  it.each([null, '', 'javascript:alert(1)', 'JAVASCRIPT:alert(1)', 'data:text/html,x', 'http://x.y/', '//x.y/a'])(
    'refuses %s',
    (url) => {
      expect(sharePointLink(url)).toBeNull();
    },
  );
});
