import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { SearchPage } from '../src/search/SearchPage';
import { evidence, fakeApi, FOLDERS, LOCATION, PROJECTS, renderPage, result, STATUS } from './helpers';

const BASE = {
  '/api/projects': { json: PROJECTS },
  '/api/folders': { json: FOLDERS },
  '/api/status': { json: STATUS },
};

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
      {
        query: 'When is RetryJob called?',
        project: 'demo',
        path_prefixes: [],
        file_types: [],
        modified_after: null,
      },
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
      {
        query: 'retries',
        project: 'demo',
        path_prefixes: [],
        file_types: ['pdf', 'docx'],
        modified_after: '2026-01-31',
      },
    ]);
  });

  it('runs the search in the address, so Back and bookmarks return to it', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([result()], { project: 'other' }) } });
    renderPage(<SearchPage />, '/?project=other&q=office+hours&type=txt&after=2025-06-01');

    expect(await screen.findByText('RetryJob is called when a payment fails.')).toBeInTheDocument();
    expect(searches(calls)).toEqual([
      {
        query: 'office hours',
        project: 'other',
        path_prefixes: [],
        file_types: ['txt'],
        modified_after: '2025-06-01',
      },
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

describe('The SharePoint folder', () => {
  const picker = () => screen.findByRole('combobox', { name: 'SharePoint folder' });
  const folderLink = () => screen.queryByRole('link', { name: 'Open folder in SharePoint' });

  async function choose(label: string) {
    await userEvent.click(await picker());
    await userEvent.click(await screen.findByRole('option', { name: label }));
  }

  it('starts with all folders, and says where they are in SharePoint', async () => {
    const calls = fakeApi(BASE);
    renderPage(<SearchPage />);

    expect(await picker()).toHaveValue('All folders');
    expect(
      await screen.findByText('Demo › Shared Documents › Approved, plus 2 documents not from SharePoint'),
    ).toBeInTheDocument();
    expect(folderLink()).toHaveAttribute('href', LOCATION);
    expect(folderLink()).toHaveAttribute('target', '_blank');
    expect(folderLink()).toHaveAttribute('rel', 'noopener noreferrer');
    expect(calls.some((call) => call.path === '/api/folders?project=demo')).toBe(true);
  });

  it('names every SharePoint folder, and links to none, when there are several', async () => {
    const second = 'https://example.sharepoint.com/sites/Demo/Shared%20Documents/Archive';
    const two = {
      ...FOLDERS,
      locations: [
        { url: LOCATION, documents: 3 },
        { url: second, documents: 1 },
      ],
    };
    fakeApi({ ...BASE, '/api/folders': { json: two } });
    renderPage(<SearchPage />);

    expect(
      await screen.findByText('Demo › Shared Documents › Approved; Demo › Shared Documents › Archive'),
    ).toBeInTheDocument();
    expect(folderLink()).toBeNull();
  });

  it('lists the folders under the place each is in', async () => {
    fakeApi(BASE);
    renderPage(<SearchPage />);
    await userEvent.click(await picker());

    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).getByText('Demo › Shared Documents › Approved')).toBeInTheDocument();
    expect(within(listbox).getByText('Not from SharePoint')).toBeInTheDocument();
    expect(within(listbox).getByText('In more than one approved folder')).toBeInTheDocument();
    const options = within(listbox).getAllByRole('option').map((option) => option.textContent);
    expect(options).toEqual(['All folders', 'Retries', 'Retries / Cards', 'specs', 'Shared']);
  });

  it('searches the folder chosen, and links to it in SharePoint', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([result()]) } });
    renderPage(<SearchPage />);

    await choose('Retries / Cards');
    expect(await picker()).toHaveValue('Retries / Cards');
    expect(
      screen.getByText('Demo › Shared Documents › Approved › Retries › Cards · 1 document'),
    ).toBeInTheDocument();
    expect(folderLink()).toHaveAttribute('href', `${LOCATION}/Retries/Cards`);
    await ask('retries');

    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ path_prefixes: ['Retries/Cards'] });
    expect(await picker()).toHaveValue('Retries / Cards'); // Still chosen with the results.
  });

  it('says when a folder is not in SharePoint, or in more than one approved folder', async () => {
    fakeApi(BASE);
    renderPage(<SearchPage />);

    await choose('specs');
    expect(screen.getByText('Not from SharePoint · 1 document')).toBeInTheDocument();
    expect(folderLink()).toBeNull();
    await choose('Shared');
    expect(screen.getByText('In more than one approved folder · 2 documents')).toBeInTheDocument();
    expect(folderLink()).toBeNull();
  });

  it('comes from the address, so Back and bookmarks keep it', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([result()]) } });
    renderPage(<SearchPage />, '/?project=demo&folder=Retries&q=retries');

    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ path_prefixes: ['Retries'] });
    expect(await picker()).toHaveValue('Retries');
    expect(await screen.findByText(/› Retries · 2 documents$/)).toBeInTheDocument();
  });

  it('shows a folder from the address that the list lacks, and searches it', async () => {
    const calls = fakeApi({ ...BASE, '/api/search': { json: evidence([]) } });
    renderPage(<SearchPage />, '/?folder=Gone%2FOld&q=retries');

    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ path_prefixes: ['Gone/Old'] });
    expect(await picker()).toHaveValue('Gone / Old');
    expect(
      await screen.findByText('Not among the folders of the indexed documents'),
    ).toBeInTheDocument();
  });

  it('goes back to all folders for another project, and lists that project\'s', async () => {
    const calls = fakeApi(BASE);
    renderPage(<SearchPage />);

    await choose('Retries');
    await userEvent.click(screen.getByRole('combobox', { name: 'Project' }));
    await userEvent.click(await screen.findByRole('option', { name: 'other' }));

    expect(await picker()).toHaveValue('All folders');
    await waitFor(() =>
      expect(calls.some((call) => call.path === '/api/folders?project=other')).toBe(true),
    );
  });

  it('still searches every folder when the list cannot be loaded', async () => {
    const calls = fakeApi({
      ...BASE,
      '/api/folders': { status: 503, json: { detail: "The index's manifest can't be read." } },
      '/api/search': { json: evidence([]) },
    });
    renderPage(<SearchPage />);

    expect(
      await screen.findByText("The folder list couldn't be loaded: The index's manifest can't be read."),
    ).toBeInTheDocument();
    expect(await picker()).toHaveValue('All folders');
    await ask('retries');
    await waitFor(() => expect(searches(calls)).toHaveLength(1));
    expect(searches(calls)[0]).toMatchObject({ path_prefixes: [] });
  });

  it('links only to https addresses', async () => {
    const hostile = { ...FOLDERS, locations: [{ url: 'javascript:alert(1)', documents: 3 }] };
    fakeApi({ ...BASE, '/api/folders': { json: hostile } });
    renderPage(<SearchPage />);

    const input = await picker();
    const description = () => document.getElementById(input.getAttribute('aria-describedby') ?? '');
    await waitFor(() => expect(description()).toHaveTextContent('alert(1)')); // Text, never a link.
    expect(folderLink()).toBeNull();
  });
});
