import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { ResultCard } from '../src/search/ResultCard';
import { evidence, fakeApi, LINK, renderPage, result } from './helpers';

function card() {
  return screen.getByRole('article', { name: 'Result E1' });
}

describe('ResultCard', () => {
  it('shows text that contains HTML as text, and never runs it', () => {
    const hostile =
      '<img src=x onerror="window.hacked=1"><script>window.hacked=2</script><b>bold</b> & more';
    renderPage(<ResultCard result={result({ text: hostile })} project="demo" />);

    expect(screen.getByTestId('passage').textContent).toBe(hostile);
    for (const tag of ['img', 'script', 'b']) {
      expect(card().querySelector(tag)).toBeNull();
    }
    expect((window as unknown as { hacked?: number }).hacked).toBeUndefined();
  });

  it('shows the file name, the place in it and the modified date', () => {
    renderPage(<ResultCard result={result()} project="demo" />);
    expect(within(card()).getByText('payments.md')).toBeInTheDocument();
    expect(within(card()).queryByText(/CloudStorage/)).toBeNull(); // The Mac's folder stays out.
    const details = within(card()).getByText(/Payments > Retries/);
    expect(details.textContent).toMatch(/^Payments > Retries · lines 3–9 · modified .*2026/);
    expect(within(card()).getByText('E1')).toBeInTheDocument();
  });

  it('links to the file in SharePoint, in a new tab that gets no access to this one', () => {
    renderPage(<ResultCard result={result()} project="demo" />);
    const link = screen.getByRole('link', { name: 'Open in SharePoint' });
    expect(link).toHaveAttribute('href', LINK);
    expect(link).toHaveAttribute('target', '_blank');
    expect(link.getAttribute('rel')?.split(' ')).toEqual(
      expect.arrayContaining(['noopener', 'noreferrer']),
    );
  });

  it.each([
    ['no link', null],
    ['a javascript: address', 'javascript:alert(1)'],
    ['a plain http address', 'http://example.sharepoint.com/file.md'],
    ['something that is not an address', 'not a link'],
  ])('offers nothing to click for %s', (_name, url) => {
    const base = result();
    renderPage(<ResultCard result={result({ source: { ...base.source, url } })} project="demo" />);
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.getByText('No SharePoint link')).toBeInTheDocument();
  });

  it('fetches the whole passage when its text was cut', async () => {
    const calls = fakeApi({
      '/api/chunks/': { json: evidence([result({ text: 'The whole passage, to the end.' })]) },
    });
    renderPage(
      <ResultCard result={result({ text: 'The whole', text_truncated: true })} project="other" />,
    );
    expect(screen.getByTestId('passage').textContent).toBe('The whole');

    await userEvent.click(screen.getByRole('button', { name: 'Show the full passage' }));

    expect(await screen.findByText('The whole passage, to the end.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Show the full passage' })).toBeNull();
    expect(calls.map((call) => call.path)).toEqual([
      '/api/chunks/11111111-1111-4111-8111-111111111111?project=other',
    ]);
  });

  it('says why the whole passage could not be fetched', async () => {
    fakeApi({ '/api/chunks/': { status: 404, json: { detail: "No chunk with that ID in project 'demo'" } } });
    renderPage(<ResultCard result={result({ text_truncated: true })} project="demo" />);
    await userEvent.click(screen.getByRole('button', { name: 'Show the full passage' }));
    expect(await screen.findByText("No chunk with that ID in project 'demo'")).toBeInTheDocument();
  });

  it('names the other documents that hold the same text', () => {
    const base = result();
    const copy = (path: string, url: string | null) => ({
      chunk_id: path,
      document_id: path,
      source: { ...base.source, path, url },
    });
    renderPage(
      <ResultCard
        result={result({
          also_in: [
            copy('/old/payments v1.md', 'https://example.sharepoint.com/old/payments%20v1.md'),
            copy('C:\\docs\\payments copy.md', null),
          ],
        })}
        project="demo"
      />,
    );
    const note = screen.getByText(/Near-identical text is also in:/);
    expect(note.textContent).toBe('Near-identical text is also in: payments v1.md, payments copy.md');
    expect(within(note).getByRole('link', { name: 'payments v1.md' })).toHaveAttribute(
      'href',
      'https://example.sharepoint.com/old/payments%20v1.md',
    );
  });
});
