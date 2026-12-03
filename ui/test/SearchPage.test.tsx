import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { SearchPage } from '../src/search/SearchPage';
import { evidence, fakeApi, PROJECTS, renderPage, result, STATUS } from './helpers';

const BASE = { '/api/projects': { json: PROJECTS }, '/api/status': { json: STATUS } };

function searches(calls: { path: string; method: string; body: unknown }[]) {
  return calls.filter((call) => call.path === '/api/search').map((call) => call.body);
}

async function ask(question: string) {
  const box = await screen.findByLabelText('Question');
  await userEvent.type(box, question);
  await userEvent.click(screen.getByRole('button', { name: 'Search' }));
}

describe('SearchPage', () => {
  it('searches the default project and shows the passages', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([result()]) } });
    renderPage(<SearchPage />);

    expect(await screen.findByRole('combobox', { name: 'Project' })).toHaveValue('demo');
    expect(screen.getByText('Synthetic project')).toBeInTheDocument();
    await ask('When is RetryJob called?');

    expect(await screen.findByText('RetryJob is called when a payment fails.')).toBeInTheDocument();
    expect(screen.getByText(/^1 passage, best match first/)).toBeInTheDocument();
    expect(searches(calls)).toEqual([
      { query: 'When is RetryJob called?', project: 'demo', file_types: [], modified_after: null },
    ]);
    expect(calls.every((call) => call.path.startsWith('/api/'))).toBe(true);
  });

  it('sends the file types and the date it is given', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([]) } });
    renderPage(<SearchPage />);

    await userEvent.click(await screen.findByRole('checkbox', { name: 'PDF' }));
    await userEvent.click(screen.getByRole('checkbox', { name: 'Word' }));
    fireEvent.change(screen.getByLabelText('Modified on or after'), {
      target: { value: '2026-01-31' },
    });
    await ask('retries');

    expect(await screen.findByText(/No passages matched/)).toBeInTheDocument();
    expect(searches(calls)).toEqual([
      { query: 'retries', project: 'demo', file_types: ['pdf', 'docx'], modified_after: '2026-01-31' },
    ]);
  });

  it('runs the search in the address, so Back and bookmarks return to it', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([result()], { project: 'other' }) } });
    renderPage(<SearchPage />, '/?project=other&q=office+hours&type=txt&after=2025-06-01');

    expect(await screen.findByText('RetryJob is called when a payment fails.')).toBeInTheDocument();
    expect(searches(calls)).toEqual([
      { query: 'office hours', project: 'other', file_types: ['txt'], modified_after: '2025-06-01' },
    ]);
    expect(screen.getByRole('combobox', { name: 'Project' })).toHaveValue('other');
    expect(screen.getByLabelText('Question')).toHaveValue('office hours');
    expect(screen.getByRole('checkbox', { name: 'Text' })).toBeChecked();
    expect(screen.getByLabelText('Modified on or after')).toHaveValue('2025-06-01');
  });

  it('falls back to the default project when the address names an unknown one', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([]) } });
    renderPage(<SearchPage />, '/?project=gone&q=x');
    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ project: 'demo' });
  });

  it('searches on Enter, and Shift+Enter starts a new line', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([]) } });
    renderPage(<SearchPage />);
    const box = await screen.findByLabelText('Question');

    await userEvent.type(box, 'first line{Shift>}{Enter}{/Shift}second');
    expect(searches(calls)).toEqual([]);
    await userEvent.type(box, '{Enter}');

    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ query: 'first line\nsecond' });
  });

  it('shows the reason the API gives when a search fails', async () => {
    const detail = "The Qdrant service isn't running. Start it with: irisk-rag serve, or with start";
    fakeApi({ ...BASE, '/api/search': { status: 503, json: { detail } } });
    renderPage(<SearchPage />);
    await ask('anything');
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText("The search didn't work")).toBeInTheDocument();
    expect(within(alert).getByText(detail)).toBeInTheDocument();
  });

  it('says so when the service is gone', async () => {
    fakeApi({ ...BASE, '/api/search': 'unreachable' });
    renderPage(<SearchPage />);
    await ask('anything');
    expect(await screen.findByText(/can't be reached/)).toBeInTheDocument();
  });

  it('warns about problems the status reports', async () => {
    const problems = ["The embedding models aren't set up. Set them up with: irisk-rag setup models"];
    fakeApi({ ...BASE, '/api/status': { json: { ...STATUS, healthy: false, problems } } });
    renderPage(<SearchPage />);
    expect(await screen.findByText('Search may not work right now')).toBeInTheDocument();
    expect(screen.getByText(problems[0]!)).toBeInTheDocument();
  });

  it('shows when the last sync ran, in the footer', async () => {
    fakeApi(BASE);
    renderPage(<SearchPage />);
    const footer = await screen.findByText(/^Last sync: .*2026/);
    expect(footer.textContent).toMatch(/, completed \(2 indexed, 1 removed, 0 failed\)\.$/);
  });

  it('says when no sync has run', async () => {
    fakeApi({ ...BASE, '/api/status': { json: { ...STATUS, last_sync: null } } });
    renderPage(<SearchPage />);
    expect(await screen.findByText('Last sync: none yet.')).toBeInTheDocument();
  });
});
