// How a result's details read on the page.
import type { Location, Source } from '../api/client';

/** The file's name, without its folder: a synced file's path is a folder on the Mac. */
export function documentName(source: Source): string {
  const name = source.path.split(/[\\/]/).pop();
  return name || source.path;
}

/** The link to open, or null. Only https links: anything else in the index, such as a
 * javascript: address, never becomes something to click. */
export function sharePointLink(url: string | null): string | null {
  if (!url) return null;
  try {
    return new URL(url).protocol === 'https:' ? url : null;
  } catch {
    return null;
  }
}

export function place(location: Location): string {
  const parts: string[] = [];
  if (location.section) parts.push(location.section);
  if (location.page !== null) {
    const end = location.end_page;
    parts.push(end !== null && end !== location.page ? `pages ${location.page}–${end}` : `page ${location.page}`);
  } else if (location.start_line !== null) {
    const end = location.end_line;
    parts.push(end !== null && end !== location.start_line ? `lines ${location.start_line}–${end}` : `line ${location.start_line}`);
  }
  return parts.join(' · ');
}

function parsed(iso: string | null): Date | null {
  if (!iso) return null;
  const moment = new Date(iso);
  return Number.isNaN(moment.getTime()) ? null : moment;
}

export function day(iso: string | null): string | null {
  const moment = parsed(iso);
  return moment && new Intl.DateTimeFormat(undefined, { dateStyle: 'medium' }).format(moment);
}

export function dayAndTime(iso: string | null): string | null {
  const moment = parsed(iso);
  return (
    moment &&
    new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(moment)
  );
}
