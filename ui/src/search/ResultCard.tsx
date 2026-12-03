import { Anchor, Badge, Button, Card, Group, Stack, Text } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { api, type Result, type Source } from '../api/client';
import { day, documentName, place, sharePointLink } from './format';

function OpenInSharePoint({ source }: { source: Source }) {
  const link = sharePointLink(source.url);
  if (!link) {
    return (
      <Text size="sm" c="dimmed">
        No SharePoint link
      </Text>
    );
  }
  return (
    <Anchor
      href={link}
      target="_blank"
      rel="noopener noreferrer"
      size="sm"
      fw={500}
      style={{ whiteSpace: 'nowrap' }}
    >
      Open in SharePoint
    </Anchor>
  );
}

function OtherCopies({ result }: { result: Result }) {
  if (result.also_in.length === 0) return null;
  return (
    <Text size="sm" c="dimmed">
      Near-identical text is also in:{' '}
      {result.also_in.map((copy, index) => {
        const link = sharePointLink(copy.source.url);
        const name = documentName(copy.source);
        return (
          <span key={copy.chunk_id}>
            {index > 0 && ', '}
            {link ? (
              <Anchor href={link} target="_blank" rel="noopener noreferrer" inherit>
                {name}
              </Anchor>
            ) : (
              name
            )}
          </span>
        );
      })}
    </Text>
  );
}

export function ResultCard({ result, project }: { result: Result; project: string }) {
  const [wantFull, setWantFull] = useState(false);
  const full = useQuery({
    queryKey: ['chunk', project, result.chunk_id],
    queryFn: () => api.chunk(result.chunk_id, project),
    enabled: wantFull,
    staleTime: Infinity,
  });
  const fullText = full.data?.results[0]?.text;
  const details = [place(result.location), day(result.source.modified_at) && `modified ${day(result.source.modified_at)}`]
    .filter(Boolean)
    .join(' · ');

  return (
    <Card withBorder radius="md" padding="md" component="article" aria-label={`Result ${result.citation}`}>
      <Stack gap="xs">
        <Group justify="space-between" align="flex-start" wrap="nowrap">
          <div>
            <Group gap="xs" wrap="nowrap">
              <Badge variant="light" radius="sm">
                {result.citation}
              </Badge>
              <Text fw={600}>{documentName(result.source)}</Text>
            </Group>
            {details && (
              <Text size="sm" c="dimmed" mt={4}>
                {details}
              </Text>
            )}
          </div>
          <OpenInSharePoint source={result.source} />
        </Group>
        {/* Plain text: React escapes it, so a document's text never becomes HTML or script. */}
        <Text style={{ whiteSpace: 'pre-wrap' }} data-testid="passage">
          {fullText ?? result.text}
        </Text>
        {result.text_truncated && fullText === undefined && (
          <Group gap="xs">
            <Button
              variant="subtle"
              size="compact-sm"
              loading={full.isFetching}
              onClick={() => setWantFull(true)}
            >
              Show the full passage
            </Button>
            {full.isError && (
              <Text size="sm" c="red">
                {full.error.message}
              </Text>
            )}
          </Group>
        )}
        <OtherCopies result={result} />
      </Stack>
    </Card>
  );
}
