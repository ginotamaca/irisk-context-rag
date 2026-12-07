// Search, result, then the file in SharePoint, in a real browser against the real Python app.
// The documents are synthetic: tests/ui_server.py holds them.
import { expect, type Page, test } from '@playwright/test';

const FOLDER = 'https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved';
const LINK = `${FOLDER}/Retries/payments.md?web=1`;
const HOSTILE =
  "<img src=x onerror=\"document.title='hacked'\"><script>document.title='hacked'</script>";

/** Every console error or warning, such as a style or script the security policy refused. */
function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error' || message.type() === 'warning') problems.push(message.text());
  });
  page.on('pageerror', (error) => problems.push(error.message));
  return problems;
}

test.beforeEach(async ({ context }) => {
  // SharePoint is never contacted: a tab opened on it gets this stand-in page.
  await context.route('https://example.sharepoint.com/**', (route) =>
    route.fulfill({ contentType: 'text/html', body: '<title>SharePoint stand-in</title>' }),
  );
});

test('a search leads to its passage and to the file in SharePoint', async ({ page, context }) => {
  const problems = watchConsole(page);
  await page.goto('/');

  await expect(page.getByRole('heading', { name: 'Document search' })).toBeVisible();
  await expect(page.getByRole('combobox', { name: 'Project' })).toHaveValue('demo');
  await expect(page.getByText(/^Last sync: .*, completed \(2 indexed, 0 removed, 0 failed\)\.$/)).toBeVisible();

  await page.getByLabel('Question').fill('When is RetryJob called?');
  await page.getByRole('button', { name: 'Search' }).click();

  const first = page.getByRole('article', { name: 'Result E1' });
  await expect(first).toContainText('RetryJob is called when a card payment fails.');
  await expect(first).toContainText('payments.md');
  await expect(first).toContainText('Payments > Retries');
  await expect(page).toHaveURL(/\/\?project=demo&q=When\+is\+RetryJob\+called%3F$/);

  const link = first.getByRole('link', { name: 'Open in SharePoint' });
  await expect(link).toHaveAttribute('href', LINK);
  const [tab] = await Promise.all([context.waitForEvent('page'), link.click()]);
  await tab.waitForLoadState();
  expect(tab.url()).toBe(LINK);
  await expect(tab).toHaveTitle('SharePoint stand-in');
  expect(await tab.evaluate(() => window.opener)).toBeNull(); // The new tab can't reach this one.

  // Mantine's styles applied under the Content-Security-Policy, and nothing was refused.
  const button = page.getByRole('button', { name: 'Search' });
  const background = await button.evaluate((element) => getComputedStyle(element).backgroundColor);
  expect(background).not.toBe('rgba(0, 0, 0, 0)');
  expect(problems).toEqual([]);
});

test('passage text that holds HTML shows as text, and never runs', async ({ page }) => {
  const problems = watchConsole(page);
  await page.goto('/?q=welcome+template');

  const card = page.getByRole('article').filter({ hasText: 'markup.txt' });
  await expect(card).toContainText(`${HOSTILE} as plain words.`);
  await expect(card.locator('img, script')).toHaveCount(0);
  await expect(page).toHaveTitle('Document search');
  expect(problems).toEqual([]);
});

test('a SharePoint folder narrows the search, and opens in SharePoint', async ({ page, context }) => {
  const problems = watchConsole(page);
  await page.goto('/?q=template');
  await expect(page.getByRole('article')).toHaveCount(2); // Every folder: both documents.

  const picker = page.getByRole('combobox', { name: 'SharePoint folder' });
  const folderLink = page.getByRole('link', { name: 'Open folder in SharePoint' });
  await expect(picker).toHaveValue('All folders');
  await expect(folderLink).toHaveAttribute('href', FOLDER);

  await picker.click();
  await page.getByRole('option', { name: 'Retries' }).click();
  await expect(picker).toHaveValue('Retries');
  await expect(page.getByText('Demo › Shared Documents › Approved › Retries · 1 document')).toBeVisible();
  await expect(folderLink).toHaveAttribute('href', `${FOLDER}/Retries`);
  await page.getByRole('button', { name: 'Search' }).click();

  await expect(page).toHaveURL(/\/\?project=demo&folder=Retries&q=template$/);
  await expect(page.getByRole('article')).toHaveCount(1);
  await expect(page.getByRole('article')).toContainText('payments.md');

  const [tab] = await Promise.all([context.waitForEvent('page'), folderLink.click()]);
  await tab.waitForLoadState();
  expect(tab.url()).toBe(`${FOLDER}/Retries`);
  expect(await tab.evaluate(() => window.opener)).toBeNull();
  expect(problems).toEqual([]);
});

test.describe('light and dark', () => {
  const scheme = (page: Page) =>
    page.evaluate(() => document.documentElement.getAttribute('data-mantine-color-scheme'));
  const background = (page: Page) =>
    page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  const GITHUB_DARK = 'rgb(13, 17, 23)'; // #0d1117

  test('switches to dark, and keeps it after a reload', async ({ page }) => {
    const problems = watchConsole(page);
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Document search' })).toBeVisible();
    expect(await scheme(page)).toBe('light'); // The browser here reports a light system.

    await page.getByRole('button', { name: 'Switch to dark mode' }).click();
    expect(await scheme(page)).toBe('dark');
    expect(await background(page)).toBe(GITHUB_DARK);

    await page.reload();
    await expect(page.getByRole('button', { name: 'Switch to light mode' })).toBeVisible();
    expect(await scheme(page)).toBe('dark');
    expect(problems).toEqual([]);
  });

  test('the early script alone draws the page dark, before the app runs', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: 'Switch to dark mode' }).click();
    await page.route('**/assets/index.js', (route) => route.abort()); // No app this time.
    await page.reload();
    expect(await scheme(page)).toBe('dark');
    expect(await background(page)).toBe(GITHUB_DARK);
  });

  test.describe('on a computer set to dark', () => {
    test.use({ colorScheme: 'dark' });

    test('starts dark without being asked', async ({ page }) => {
      await page.goto('/');
      await expect(page.getByRole('button', { name: 'Switch to light mode' })).toBeVisible();
      expect(await scheme(page)).toBe('dark');
    });
  });
});

test('Back to top appears on a long page and returns to the top', async ({ page }) => {
  await page.setViewportSize({ width: 420, height: 500 });
  await page.goto('/?q=RetryJob');
  await expect(page.getByRole('article', { name: 'Result E1' })).toBeVisible();
  const toTop = page.getByRole('button', { name: 'Back to top' });
  await expect(toTop).toBeHidden();

  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await expect(toTop).toBeVisible();
  await toTop.click();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0);
  await expect(toTop).toBeHidden();
});
