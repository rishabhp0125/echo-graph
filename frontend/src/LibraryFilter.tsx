import { useState } from 'react';
import type { Recording } from './api';

type Props = {
  workspaceId: string;
  records: readonly Recording[];
  onRequestErasure?: (recording: Recording) => void;
  erasureDisabled?: boolean;
};
type Channels = 'all' | '1' | '2';
const MAX_QUERY_LENGTH = 160;

function normalize(value: string): string {
  return value.normalize('NFC').toLowerCase();
}

function CurrentLibrary({ workspaceId, records, onRequestErasure, erasureDisabled }: Props) {
  const [query, setQuery] = useState('');
  const [channels, setChannels] = useState<Channels>('all');
  // Restrict even a stale/malformed caller-supplied list to the active workspace.
  // The server's authorized listing, not this filter, is the access boundary.
  const library = records.filter(recording => recording.workspace_id === workspaceId);
  const terms = normalize(query).trim().split(/\s+/u).filter(Boolean);
  const visible = library.filter(recording => {
    if (channels !== 'all' && recording.channels !== Number(channels)) return false;
    const title = normalize(recording.title);
    const filename = normalize(recording.filename);
    return terms.every(term => title.includes(term) || filename.includes(term));
  });

  return <section aria-labelledby="library-filter-heading">
    <h3 id="library-filter-heading">Filter recordings</h3>
    <p>Search titles and filenames in the currently loaded private library. This is not musical similarity search.</p>
    <label>Search recording metadata
      <input type="search" value={query} maxLength={MAX_QUERY_LENGTH}
        autoComplete="off" onChange={event => setQuery(event.target.value.slice(0, MAX_QUERY_LENGTH))} />
    </label>
    <label>Audio channels
      <select value={channels} onChange={event => {
        const value = event.target.value;
        if (value === 'all' || value === '1' || value === '2') setChannels(value);
      }}>
        <option value="all">All channels</option>
        <option value="1">Mono</option>
        <option value="2">Stereo</option>
      </select>
    </label>
    <button type="button" className="secondary" disabled={!query && channels === 'all'}
      onClick={() => { setQuery(''); setChannels('all'); }}>Clear filters</button>
    <p role="status">{visible.length} of {library.length} loaded recordings</p>
    {visible.length ? <ul className="recording-list">{visible.map(item =>
      <li key={item.id}><strong>{item.title}</strong><span>{item.filename}</span>
        <span>{item.duration_seconds.toFixed(2)} s · {item.sample_rate.toLocaleString()} Hz · {item.channels === 1 ? 'Mono' : 'Stereo'}</span>
        {onRequestErasure && <button type="button" className="secondary" disabled={erasureDisabled}
          aria-label={'Request deletion of ' + item.title + ' (' + item.filename + ')'}
          onClick={() => onRequestErasure(item)}>Request deletion</button>}
      </li>)}</ul> : <p>{library.length ? 'No recordings match these filters.' : 'No recordings yet.'}</p>}
  </section>;
}

export default function LibraryFilter(props: Props) {
  // Clear text/channel selection on workspace change, even independently of
  // the parent's refresh/sign-out unmount policy.
  return <CurrentLibrary key={props.workspaceId} {...props} />;
}
