import { Button, Checkbox, Group, Select, Stack, Textarea, TextInput } from '@mantine/core';
import { type FormEvent, type KeyboardEvent, useState } from 'react';
import type { ProjectList } from '../api/client';
import FILE_TYPES from './fileTypes.json';

export const MAX_QUESTION_CHARS = 2000; // The API's limit (D25).

export interface Asked {
  project: string | null;
  question: string;
  fileTypes: string[];
  modifiedAfter: string; // YYYY-MM-DD, or empty for any date.
}

interface Props {
  projects: ProjectList;
  initial: Asked;
  onSearch: (asked: Asked) => void;
}

export function SearchForm({ projects, initial, onSearch }: Props) {
  const [project, setProject] = useState(initial.project);
  const [question, setQuestion] = useState(initial.question);
  const [fileTypes, setFileTypes] = useState(initial.fileTypes);
  const [modifiedAfter, setModifiedAfter] = useState(initial.modifiedAfter);
  const chosen = projects.projects.find((item) => item.id === project);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!project || !question.trim()) return;
    onSearch({ project, question: question.trim(), fileTypes, modifiedAfter });
  }

  function enterSearches(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter searches, and Shift+Enter starts a new line.
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  return (
    <form onSubmit={submit} role="search" aria-label="Search the documents">
      <Stack gap="md">
        <Select
          label="Project"
          data={projects.projects.map((item) => item.id)}
          value={project}
          onChange={setProject}
          allowDeselect={false}
          description={chosen?.description || undefined}
        />
        <Textarea
          label="Question"
          placeholder="What do you want to find? For example: how are failed payments retried?"
          autosize
          minRows={2}
          maxRows={8}
          maxLength={MAX_QUESTION_CHARS}
          value={question}
          onChange={(event) => setQuestion(event.currentTarget.value)}
          onKeyDown={enterSearches}
        />
        <Group align="flex-end" gap="xl">
          <Checkbox.Group
            label="File types"
            description="None ticked searches every type"
            value={fileTypes}
            onChange={setFileTypes}
          >
            <Group mt="xs" gap="md">
              {FILE_TYPES.map((type) => (
                <Checkbox key={type.value} value={type.value} label={type.label} />
              ))}
            </Group>
          </Checkbox.Group>
          <TextInput
            type="date"
            label="Modified on or after"
            value={modifiedAfter}
            onChange={(event) => setModifiedAfter(event.currentTarget.value)}
          />
        </Group>
        <Group>
          <Button type="submit" disabled={!project || !question.trim()}>
            Search
          </Button>
        </Group>
      </Stack>
    </form>
  );
}
