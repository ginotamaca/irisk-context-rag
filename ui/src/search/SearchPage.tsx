import { Alert, Container, Group, Loader, Stack, Text, Title } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';
import { api, type Evidence } from '../api/client';
import { BackToTop } from '../layout/BackToTop';
import { ThemeToggle } from '../layout/ThemeToggle';
import { ResultCard } from './ResultCard';
import { type Asked, SearchForm } from './SearchForm';
import { LastSyncNote, ServiceProblems } from './ServiceStatus';

// The search lives in the address (?project=…&folder=…&q=…&type=…&after=…), so Back, Forward
// and bookmarks return to it.
function readAsked(params: URLSearchParams): Asked {
  return {
    project: params.get('project'),
    folder: params.get('folder') || null,
    question: params.get('q') ?? '',
    fileTypes: params.getAll('type'),
    modifiedAfter: params.get('after') ?? '',
  };
}

function writeAsked(asked: Asked): URLSearchParams {
  const params = new URLSearchParams();
  if (asked.project) params.set('project', asked.project);
  if (asked.folder) params.set('folder', asked.folder);
  params.set('q', asked.question);
  for (const type of asked.fileTypes) params.append('type', type);
  if (asked.modifiedAfter) params.set('after', asked.modifiedAfter);
  return params;
}

function Results({ evidence }: { evidence: Evidence }) {
  const count = evidence.results.length;
  if (count === 0) {
    return <Text c="dimmed">No passages matched. Try other words, or fewer filters.</Text>;
  }
  return (
    <Stack gap="md">
      <Text size="sm" c="dimmed">
        {count === 1 ? '1 passage' : `${count} passages`}, best match first.
        {evidence.truncated && ' Some text was shortened to fit: open a passage in full below it.'}
      </Text>
      {evidence.results.map((result) => (
        <ResultCard key={result.chunk_id} result={result} project={evidence.project} />
      ))}
    </Stack>
  );
}

export function SearchPage() {
  const [params, setParams] = useSearchParams();
  const asked = readAsked(params);
  const projects = useQuery({ queryKey: ['projects'], queryFn: api.projects, staleTime: Infinity });
  const known = projects.data?.projects.map((item) => item.id) ?? [];
  const project =
    asked.project && known.includes(asked.project)
      ? asked.project
      : (projects.data?.default_project ?? known[0] ?? null);
  const question = asked.question.trim();

  const search = useQuery({
    queryKey: ['search', project, asked.folder, question, asked.fileTypes, asked.modifiedAfter],
    queryFn: () =>
      api.search({
        query: question,
        project,
        path_prefixes: asked.folder ? [asked.folder] : [],
        file_types: asked.fileTypes,
        modified_after: asked.modifiedAfter || null,
      }),
    enabled: Boolean(project && question),
    staleTime: 5 * 60_000,
  });

  function onSearch(next: Asked) {
    const nextParams = writeAsked(next);
    if (nextParams.toString() === params.toString()) void search.refetch();
    else setParams(nextParams);
  }

  return (
    <Container size="md" py="xl">
      <Stack gap="lg">
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <div>
            <Title order={2}>Document search</Title>
            <Text c="dimmed">
              Find passages in a project's approved documents. Each one links to its file in
              SharePoint.
            </Text>
          </div>
          <ThemeToggle />
        </Group>
        <ServiceProblems />
        {projects.isError && (
          <Alert color="red" title="The projects couldn't be loaded">
            {projects.error.message}
          </Alert>
        )}
        {projects.data && (
          <SearchForm
            key={params.toString()}
            projects={projects.data}
            initial={{ ...asked, project }}
            onSearch={onSearch}
          />
        )}
        {question && search.isFetching && !search.data && (
          <Group gap="xs">
            <Loader size="sm" />
            <Text c="dimmed">Searching…</Text>
          </Group>
        )}
        {question && search.isError && (
          <Alert color="red" title="The search didn't work">
            {search.error.message}
          </Alert>
        )}
        {question && search.data && <Results evidence={search.data} />}
        <LastSyncNote />
      </Stack>
      <BackToTop />
    </Container>
  );
}
