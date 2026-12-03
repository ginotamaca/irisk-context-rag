import { Alert, List, Text } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { api, type LastSync } from '../api/client';
import { dayAndTime } from './format';

const REFRESH_MS = 60_000;

function useStatus() {
  return useQuery({ queryKey: ['status'], queryFn: api.status, refetchInterval: REFRESH_MS });
}

/** Shown above the search when something would stop it from working, such as Qdrant stopped. */
export function ServiceProblems() {
  const status = useStatus();
  if (status.isError) {
    return (
      <Alert color="red" title="The search service isn't answering">
        {status.error.message}
      </Alert>
    );
  }
  if (!status.data || status.data.healthy) return null;
  return (
    <Alert color="orange" title="Search may not work right now">
      <List size="sm">
        {status.data.problems.map((problem) => (
          <List.Item key={problem}>{problem}</List.Item>
        ))}
      </List>
    </Alert>
  );
}

function describe(sync: LastSync): string {
  const when = dayAndTime(sync.finished_at ?? sync.started_at) ?? 'an unknown time';
  const { indexed, removed, failed } = sync.counts;
  const changes = `${indexed} indexed, ${removed} removed, ${failed} failed`;
  if (sync.outcome === null) return `Last sync: started ${when}, and didn't finish.`;
  return `Last sync: ${when}, ${sync.outcome} (${changes}).`;
}

export function LastSyncNote() {
  const status = useStatus();
  let text: string;
  if (status.isPending) text = 'Last sync: checking…';
  else if (status.isError) text = "Last sync: unknown, because the search service isn't answering.";
  else if (status.data.last_sync === null) text = 'Last sync: none yet.';
  else text = describe(status.data.last_sync);
  return (
    <Text size="xs" c="dimmed" component="footer">
      {text}
    </Text>
  );
}
