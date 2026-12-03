// Search, result, then the file in SharePoint, in a real browser against the real Python app.
// The documents are synthetic: tests/ui_server.py holds them.
import { expect, type Page, test } from '@playwright/test';

const LINK =
  'https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved/Retries/payments.md';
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
