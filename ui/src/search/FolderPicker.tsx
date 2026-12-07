import { Anchor, type ComboboxItem, type ComboboxItemGroup, Select, Stack } from '@mantine/core';
import { useQuery } from '@tanstack/react-query';
import { api, type FolderInfo, type FolderList } from '../api/client';
import { folderLabel, sharePointLink, sharePointPlace } from './format';

// The value of "All folders". A folder's path never starts with '/', so it can't be one's.
const ALL_FOLDERS = '/';
const NOT_FROM_SHAREPOINT = 'Not from SharePoint';
const IN_SEVERAL = 'In more than one approved folder';

function documents(count: number): string {
  return count === 1 ? '1 document' : `${count} documents`;
}

/** Each approved folder's name in the list: where it is in SharePoint, or that it isn't. */
function locationNames(list: FolderList): string[] {
  const used = new Set<string>();
  return list.locations.map((location) => {
    const base = location.url ? (sharePointPlace(location.url) ?? 'SharePoint') : NOT_FROM_SHAREPOINT;
    let name = base;
    for (let copy = 2; used.has(name); copy += 1) name = `${base} (${copy})`;
    used.add(name);
    return name;
  });
}

function options(list: FolderList | undefined, folder: string | null) {
  const groups: ComboboxItemGroup<ComboboxItem, string>[] = [];
  const item = (path: string): ComboboxItem => ({ value: path, label: folderLabel(path) });
  if (list) {
    const names = locationNames(list);
    names.forEach((name, location) => {
      const items = list.folders.filter((each) => each.location === location).map((each) => item(each.path));
      if (items.length > 0) groups.push({ group: name, items });
    });
    const several = list.folders.filter((each) => each.location === null).map((each) => item(each.path));
    if (several.length > 0) groups.push({ group: IN_SEVERAL, items: several });
  }
  // A folder from the address that the list doesn't hold, so the search shows what it covers.
  if (folder && !list?.folders.some((each) => each.path === folder)) {
    groups.push({ group: 'Other', items: [item(folder)] });
  }
  return [{ value: ALL_FOLDERS, label: 'All folders' }, ...groups];
}

/** Where the chosen folder is, and the address that opens it in SharePoint, if there's one. */
function whereItIs(list: FolderList, folder: string | null): { note: string; url: string | null } {
  if (folder === null) {
    const names = locationNames(list);
    const sharePoint = list.locations.flatMap((location, index) =>
      location.url ? [{ name: names[index] ?? '', url: location.url }] : [],
    );
    const other = list.locations.find((location) => !location.url);
    const otherNote = other && `${documents(other.documents)} not from SharePoint`;
    const places = sharePoint.map((each) => each.name).join('; ');
    const note = places && otherNote ? `${places}, plus ${otherNote}` : places || otherNote || '';
    return { note, url: sharePoint.length === 1 ? (sharePoint[0]?.url ?? null) : null };
  }
  const chosen: FolderInfo | undefined = list.folders.find((each) => each.path === folder);
  if (!chosen) return { note: 'Not among the folders of the indexed documents', url: null };
  const count = documents(chosen.documents);
  const location = chosen.location === null ? undefined : list.locations[chosen.location];
  if (!location) return { note: `${IN_SEVERAL} · ${count}`, url: null };
  if (!location.url) return { note: `${NOT_FROM_SHAREPOINT} · ${count}`, url: null };
  const place = sharePointPlace(location.url) ?? 'SharePoint';
  return { note: `${place} › ${chosen.path.split('/').join(' › ')} · ${count}`, url: chosen.url };
}

interface Props {
  project: string | null;
  folder: string | null; // null for all folders.
  onChange: (folder: string | null) => void;
}

/** The SharePoint folder to search: one of the project's folders, and its subfolders with it. */
export function FolderPicker({ project, folder, onChange }: Props) {
  const folders = useQuery({
    queryKey: ['folders', project],
    queryFn: () => api.folders(project ?? ''),
    enabled: Boolean(project),
    staleTime: 60_000,
  });
  const where = folders.data ? whereItIs(folders.data, folder) : null;
  const link = sharePointLink(where?.url ?? null);
  const description = folders.isError
    ? `The folder list couldn't be loaded: ${folders.error.message}`
    : where?.note || undefined;

  return (
    <Stack gap={4}>
      <Select
        label="SharePoint folder"
        data={options(folders.data, folder)}
        value={folder ?? ALL_FOLDERS}
        onChange={(value) => onChange(value === null || value === ALL_FOLDERS ? null : value)}
        allowDeselect={false}
        searchable
        nothingFoundMessage="No folder matches"
        description={description}
      />
      {link && (
        <Anchor href={link} target="_blank" rel="noopener noreferrer" size="sm" fw={500}>
          Open folder in SharePoint
        </Anchor>
      )}
    </Stack>
  );
}
