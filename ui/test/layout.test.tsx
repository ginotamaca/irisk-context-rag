import { act, fireEvent, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { BackToTop, SHOW_AFTER_PX } from '../src/layout/BackToTop';
import { ThemeToggle } from '../src/layout/ThemeToggle';
import code from '../public/assets/color-scheme.js?raw';
import { renderPage } from './helpers';

const STORAGE_KEY = 'mantine-color-scheme-value'; // Mantine's, which color-scheme.js reads too.
const scheme = () => document.documentElement.getAttribute('data-mantine-color-scheme');

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.removeAttribute('data-mantine-color-scheme');
});

describe('ThemeToggle', () => {
  it('switches to dark and back, and keeps the choice', async () => {
    renderPage(<ThemeToggle />);
    expect(scheme()).toBe('light');

    await userEvent.click(screen.getByRole('button', { name: 'Switch to dark mode' }));
    expect(scheme()).toBe('dark');
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe('dark');

    await userEvent.click(screen.getByRole('button', { name: 'Switch to light mode' }));
    expect(scheme()).toBe('light');
    expect(window.localStorage.getItem(STORAGE_KEY)).toBe('light');
  });
});

describe('color-scheme.js, which runs before the page is drawn', () => {
  const run = (systemDark: boolean) => {
    // A spy, so the setup's restoreAllMocks puts the usual stand-in back after each test.
    vi.spyOn(window, 'matchMedia').mockImplementation(
      (query: string) =>
        ({
          matches: systemDark && query.includes('dark'),
          addEventListener: () => {},
          removeEventListener: () => {},
        }) as unknown as MediaQueryList,
    );
    new Function(code)();
  };

  it.each([
    ['dark', false, 'dark'],
    ['light', true, 'light'],
    [null, true, 'dark'], // Nothing chosen yet: the computer's setting.
    [null, false, 'light'],
    ['auto', true, 'dark'],
    ['nonsense', false, 'light'],
  ])('with %s saved and a dark system %s, sets %s', (saved, systemDark, expected) => {
    if (saved !== null) window.localStorage.setItem(STORAGE_KEY, saved);
    run(systemDark);
    expect(scheme()).toBe(expected);
  });

  it('leaves the page alone when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError');
    });
    expect(() => run(true)).not.toThrow();
    expect(scheme()).toBeNull();
  });
});

describe('BackToTop', () => {
  function scrollTo(y: number) {
    Object.defineProperty(window, 'scrollY', { value: y, configurable: true });
    act(() => {
      fireEvent.scroll(window);
    });
  }

  it('appears once the page has scrolled down, and goes back to the top', async () => {
    const scrolled = vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    renderPage(<BackToTop />);
    expect(screen.queryByRole('button', { name: 'Back to top' })).toBeNull();

    scrollTo(SHOW_AFTER_PX - 1);
    expect(screen.queryByRole('button', { name: 'Back to top' })).toBeNull();

    scrollTo(SHOW_AFTER_PX + 400);
    await userEvent.click(await screen.findByRole('button', { name: 'Back to top' }));
    expect(scrolled).toHaveBeenCalledWith({ top: 0, behavior: 'smooth' });

    scrollTo(0);
    expect(screen.queryByRole('button', { name: 'Back to top' })).toBeNull();
  });
});
