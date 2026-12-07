// Calls to the read-only API that `irisk-rag serve` runs on the same address as this page. The
// types come from the API's own description (src/api/openapi.json), so a change in the API that
// the page doesn't follow fails the build.
import type { components } from './schema';

type Schemas = components['schemas'];
export type Evidence = Schemas['Evidence'];
export type Result = Schemas['Result'];
export type Source = Schemas['Source'];
export type Location = Schemas['Location'];
export type SearchRequest = Schemas['SearchRequest'];
export type ProjectList = Schemas['ProjectList'];
export type FolderList = Schemas['FolderList'];
export type FolderInfo = Schemas['FolderInfo'];
export type Status = Schemas['Status'];
export type LastSync = Schemas['LastSync'];

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

const UNREACHABLE =
  "The search service can't be reached. Check that irisk-rag serve is still running.";

async function errorMessage(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === 'object' && 'detail' in body && typeof body.detail === 'string') {
      return body.detail; // The API's own explanation, such as Qdrant not running.
    }
  } catch {
    // Not JSON: fall through to the general message.
  }
  return `The search service answered with an error (${response.status}).`;
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: { Accept: 'application/json', ...init.headers },
    });
  } catch {
    throw new ApiError(UNREACHABLE, 0);
  }
  if (!response.ok) {
    throw new ApiError(await errorMessage(response), response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  projects: () => call<ProjectList>('/api/projects'),
  folders: (project: string) =>
    call<FolderList>(`/api/folders?project=${encodeURIComponent(project)}`),
  status: () => call<Status>('/api/status'),
  search: (request: SearchRequest) =>
    call<Evidence>('/api/search', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(request),
    }),
  chunk: (chunkId: string, project: string) =>
    call<Evidence>(
      `/api/chunks/${encodeURIComponent(chunkId)}?project=${encodeURIComponent(project)}`,
    ),
};
