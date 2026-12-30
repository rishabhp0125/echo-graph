// Browser-only network boundary. The backend remains authoritative for access.
import { parseComparisonResult, type ComparisonResult, type ComparisonSpan } from './comparisonContract';
export type NamedGraphResource = {id: string; name: string};
export type GraphVersion = {version_id: string; recording_id: string};
export type GraphLink = {parent_id: string; child_id: string; state: 'manual'};
export type GraphSnapshot = {versions: GraphVersion[]; links: GraphLink[]};
type PreferredTake = Readonly<{version_id: string | null}>;
export const MAX_VERSION_ANNOTATIONS = 64;
const MAX_ANNOTATION_MS = 300_000;
export type AnnotationDraft = Readonly<{
  previous_id: string | null; at_ms: number; kind: 'note' | 'milestone'; text: string;
}>;
export type VersionAnnotation = AnnotationDraft & Readonly<{id: string}>;
type WorkspaceRole = 'owner' | 'editor' | 'contributor' | 'viewer' | 'unknown';
export type Workspace = Readonly<{ id: string; name: string; role?: WorkspaceRole }>;
export type WorkspaceMember = Readonly<{
  user_id: string; role: Exclude<WorkspaceRole, 'unknown'>; active: boolean;
}>;
export type Recording = Readonly<{
  id: string; workspace_id: string; filename: string; title: string;
  content_type: string; size_bytes: number; duration_seconds: number;
  sample_rate: number; channels: number; codec: string; format: string; created_at: string;
}>;
export type AnalysisJob = Readonly<{
  id: string; workspace_id: string; recording_id: string;
  status: 'queued' | 'running' | 'succeeded' | 'failed';
  attempts: number; failure_code: 'decode_failed' | 'processing_failed' | 'lease_expired' | null;
  created_at: string; updated_at: string;
}>;
export type SearchComponent = 'acoustic' | 'pitch_class';
export type SearchOptions = Readonly<{
  component: SearchComponent; limit: number; transposition_invariant: boolean;
}>;
export type SearchMatch = Readonly<{
  recording_id: string; analysis_span_seconds: readonly [number, number]; selected_distance: number;
  evidence: Readonly<{ version: 'acoustic-pitch-class-v1'; acoustic_distance: number | null;
    pitch_class_distance: number | null; candidate_rotation: number | null }>;
}>;
export type SearchResult = Readonly<{
  status: 'ranked' | 'insufficient_query_evidence' | 'no_comparable_candidates';
  component: SearchComponent; transposition_invariant: boolean;
  source_span_seconds: readonly [number, number] | null;
  matches: readonly SearchMatch[]; limitations: readonly string[];
}>;
export type PassageMatch = Readonly<{
  recording_id: string;
  alignment: ComparisonResult & Readonly<{
    status: 'aligned'; source_span: ComparisonSpan; candidate_span: ComparisonSpan;
  }>;
}>;
export type PassageResult = Readonly<{
  status: 'ranked' | 'insufficient_query_evidence' | 'no_comparable_passages';
  matches: readonly PassageMatch[];
  limitations: readonly typeof PASSAGE_LIMITATIONS[number][];
}>;
const PASSAGE_LIMITATIONS = [
  'indexed_candidates_only',
  'bounded_sparse_absolute_pitch_alignment',
  'abstentions_excluded',
  'ranking_not_calibrated_match_confidence',
] as const;
const RETRIEVAL_LIMITATIONS = [
  'whole_analyzed_recording_not_matched_passage',
  'indexed_candidates_only',
  'acoustic_statistics_and_optional_unordered_pitch_classes',
  'distances_not_calibrated_match_confidence',
] as const;
export const MAX_RECORDING_BYTES = 20 * 1024 * 1024;
const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
export type Session = Readonly<{ accessToken: string; expiresAt: number }>;
export type Config = Readonly<{
  apiOrigin: string;
  supabaseOrigin: string;
  publishableKey: string;
}>;
export class RequestError extends Error {
  constructor(readonly code: 'invalid' | 'unauthorized' | 'rate_limited' | 'unavailable' | 'conflict' | 'forbidden' | 'too_large') {
    super({
      invalid: 'Check the information and try again.',
      unauthorized: 'Sign in again to continue.',
      rate_limited: 'Too many requests. Wait before trying again.',
      unavailable: 'The service is unavailable. Try again later.',
      conflict: 'The upload conflicts with an existing recording or workspace limit.',
      forbidden: 'This workspace or action is not available to you.',
      too_large: 'The recording exceeds the upload limit.',
    }[code]);
  }
}

export function isLoopbackHost(hostname: string): boolean {
  return ['localhost', '127.0.0.1', '[::1]'].includes(hostname);
}

function origin(value: unknown, localHttp: boolean): string {
  try {
    if (typeof value !== 'string') throw new Error();
    const url = new URL(value);
    const local = isLoopbackHost(url.hostname);
    if (
      (url.protocol !== 'https:' && !(localHttp && local && url.protocol === 'http:')) ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash
    ) throw new Error();
    return url.origin;
  } catch {
    throw new Error('Invalid service origin configuration.');
  }
}

function isPublicKey(key: unknown): key is string {
  if (typeof key !== 'string' || key.length > 4096) return false;
  if (/^sb_publishable_[A-Za-z0-9_-]+$/.test(key)) return true;
  // Legacy anon JWT: this checks key class to help prevent accidental exposure
  // of a service-role key. It is not JWT signature verification or authentication.
  try {
    const parts = key.split('.');
    if (parts.length !== 3 || !parts.every(part => /^[A-Za-z0-9_-]+$/.test(part))) return false;
    const payload = JSON.parse(atob(parts[1].replace(/-/g, '+').replace(/_/g, '/')));
    return payload.role === 'anon';
  } catch {
    return false;
  }
}

export function readConfig(env: Record<string, unknown>): Config {
  const key = env.VITE_SUPABASE_PUBLISHABLE_KEY;
  if (!isPublicKey(key)) throw new Error('A Supabase public/anon key is required.');
  return {
    apiOrigin: origin(env.VITE_API_URL, true),
    supabaseOrigin: origin(env.VITE_SUPABASE_URL, false),
    publishableKey: key,
  };
}

function statusError(status: number): RequestError {
  if (status === 401 || status === 403) return new RequestError('unauthorized');
  if (status === 400 || status === 422) return new RequestError('invalid');
  if (status === 429) return new RequestError('rate_limited');
  return new RequestError('unavailable');
}
function recordingStatusError(status: number): RequestError {
  if (status === 403 || status === 404) return new RequestError('forbidden');
  if (status === 409) return new RequestError('conflict');
  if (status === 413) return new RequestError('too_large');
  if (status === 415) return new RequestError('invalid');
  return statusError(status);
}
async function json(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    throw new RequestError('unavailable');
  }
}
function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}
function workspace(value: unknown): Workspace {
  if (!record(value) || typeof value.id !== 'string' ||
      !uuid.test(value.id) ||
      typeof value.name !== 'string' || value.name.length < 1) {
    throw new RequestError('unavailable');
  }
  const parsed: Workspace = { id: value.id, name: value.name };
  if (!Object.hasOwn(value, 'role')) return parsed;
  const role = value.role;
  return { ...parsed, role: role === 'owner' || role === 'editor' || role === 'contributor' || role === 'viewer'
    ? role : 'unknown' };
}
function workspaceMembers(value: unknown): WorkspaceMember[] {
  if (!Array.isArray(value) || value.length > 100) unavailable();
  const seen = new Set<string>();
  return value.map(row => {
    if (!record(row) || !exactKeys(row, ['user_id', 'role', 'active']) ||
        typeof row.user_id !== 'string' || !uuid.test(row.user_id) || typeof row.active !== 'boolean' ||
        (row.role !== 'owner' && row.role !== 'editor' && row.role !== 'contributor' && row.role !== 'viewer') ||
        seen.has(row.user_id.toLowerCase())) unavailable();
    seen.add(row.user_id.toLowerCase());
    return {user_id: row.user_id, role: row.role, active: row.active};
  });
}
function recording(value: unknown, workspaceId: string): Recording {
  if (!record(value) || typeof value.id !== 'string' || !uuid.test(value.id) ||
      value.workspace_id !== workspaceId ||
      typeof value.filename !== 'string' || !value.filename || value.filename.length > 320 ||
      typeof value.title !== 'string' || !value.title || value.title.length > 240 ||
      typeof value.content_type !== 'string' || !['audio/wav', 'audio/x-wav', 'audio/wave'].includes(value.content_type) ||
      typeof value.size_bytes !== 'number' || !Number.isSafeInteger(value.size_bytes) ||
      value.size_bytes < 1 || value.size_bytes > MAX_RECORDING_BYTES ||
      typeof value.duration_seconds !== 'number' || !Number.isFinite(value.duration_seconds) ||
      value.duration_seconds <= 0 || value.duration_seconds > 300 ||
      typeof value.sample_rate !== 'number' || !Number.isInteger(value.sample_rate) ||
      value.sample_rate < 8000 || value.sample_rate > 48000 ||
      typeof value.channels !== 'number' || ![1, 2].includes(value.channels) ||
      typeof value.codec !== 'string' || !['pcm_s16le', 'pcm_s24le', 'pcm_s32le', 'pcm_u8', 'pcm_f32le'].includes(value.codec) ||
      value.format !== 'wav' || typeof value.created_at !== 'string' || !Number.isFinite(Date.parse(value.created_at))) {
    throw new RequestError('unavailable');
  }
  return {
    id: value.id, workspace_id: workspaceId, filename: value.filename, title: value.title,
    content_type: value.content_type, size_bytes: value.size_bytes,
    duration_seconds: value.duration_seconds, sample_rate: value.sample_rate, channels: value.channels,
    codec: value.codec, format: value.format, created_at: value.created_at,
  };
}
function unavailable(): never { throw new RequestError('unavailable'); }
function exactKeys(row: Record<string, unknown>, keys: readonly string[]): boolean {
  return Object.keys(row).length === keys.length && keys.every(key => Object.hasOwn(row, key));
}
function namedGraphResource(value: unknown): NamedGraphResource {
  if (!record(value) || !exactKeys(value, ['id', 'name']) ||
      typeof value.id !== 'string' || !uuid.test(value.id) ||
      typeof value.name !== 'string' || !value.name.trim() || [...value.name].length > 120 ||
      value.name.includes('\0')) unavailable();
  return {id: value.id, name: value.name};
}
function graphList(value: unknown, cap: number): NamedGraphResource[] {
  if (!Array.isArray(value) || value.length > cap) unavailable();
  const rows = value.map(namedGraphResource);
  if (new Set(rows.map(row => row.id.toLowerCase())).size !== rows.length) unavailable();
  return rows;
}
function graphVersion(value: unknown): GraphVersion {
  if (!record(value) || !exactKeys(value, ['version_id', 'recording_id']) ||
      typeof value.version_id !== 'string' || !uuid.test(value.version_id) ||
      typeof value.recording_id !== 'string' || !uuid.test(value.recording_id)) unavailable();
  return {version_id: value.version_id, recording_id: value.recording_id};
}
function preferredTake(value: unknown): PreferredTake {
  if (!record(value) || !exactKeys(value, ['version_id']) ||
      (value.version_id !== null && (typeof value.version_id !== 'string' || !uuid.test(value.version_id)))) {
    unavailable();
  }
  return {version_id: value.version_id};
}
function graphSnapshot(value: unknown): GraphSnapshot {
  if (!record(value) || !exactKeys(value, ['versions', 'links']) ||
      !Array.isArray(value.versions) || value.versions.length > 256 ||
      !Array.isArray(value.links) || value.links.length > 1024) unavailable();
  const versions = value.versions.map(graphVersion);
  const ids = new Set(versions.map(v => v.version_id));
  if (ids.size !== versions.length ||
      new Set(versions.map(v => v.recording_id)).size !== versions.length) unavailable();
  const children = new Map(versions.map(v => [v.version_id, [] as string[]]));
  const degree = new Map(versions.map(v => [v.version_id, 0]));
  const edges = new Set<string>();
  const links: GraphLink[] = value.links.map(row => {
    if (!record(row) || !exactKeys(row, ['parent_id','child_id','state']) ||
        typeof row.parent_id !== 'string' || typeof row.child_id !== 'string' ||
        !ids.has(row.parent_id) || !ids.has(row.child_id) || row.parent_id === row.child_id ||
        row.state !== 'manual') unavailable();
    const k = row.parent_id + ':' + row.child_id;
    if (edges.has(k)) unavailable();
    edges.add(k);
    children.get(row.parent_id)!.push(row.child_id);
    degree.set(row.child_id, degree.get(row.child_id)! + 1);
    return {parent_id: row.parent_id, child_id: row.child_id, state: 'manual'};
  });
  const queue = versions.filter(v => degree.get(v.version_id) === 0).map(v => v.version_id);
  for (let i = 0; i < queue.length; i++) {
    for (const child of children.get(queue[i])!) {
      degree.set(child, degree.get(child)! - 1);
      if (degree.get(child) === 0) queue.push(child);
    }
  }
  if (queue.length !== versions.length) unavailable();
  return {versions,links};
}
function graphName(value: string): string {
  const trimmed = value.trim();
  if (!trimmed || [...trimmed].length > 120 || trimmed.includes('\0')) throw new RequestError('invalid');
  return trimmed;
}
export function validAnnotationText(text: string): boolean {
  const trimmed = text.trim();
  return trimmed.length > 0 && [...trimmed].length <= 500 && !/[\x00-\x1f\x7f-\x9f]/u.test(text);
}
function annotationFields(value: Record<string, unknown>, keys: string[]): value is AnnotationDraft {
  return exactKeys(value, keys) &&
    (value.previous_id === null || (typeof value.previous_id === 'string' && uuid.test(value.previous_id))) &&
    typeof value.at_ms === 'number' && Number.isSafeInteger(value.at_ms) &&
    value.at_ms >= 0 && value.at_ms <= MAX_ANNOTATION_MS &&
    (value.kind === 'note' || value.kind === 'milestone') &&
    typeof value.text === 'string' && validAnnotationText(value.text);
}
function versionAnnotation(value: unknown): VersionAnnotation {
  if (!record(value) || typeof value.id !== 'string' || !uuid.test(value.id)) unavailable();
  const id = value.id.toLowerCase();
  if (!annotationFields(value, ['id', 'previous_id', 'at_ms', 'kind', 'text']) ||
      value.text !== value.text.trim()) unavailable();
  const previous_id = value.previous_id?.toLowerCase() ?? null;
  if (id === previous_id) unavailable();
  return {id, previous_id, at_ms: value.at_ms, kind: value.kind, text: value.text};
}
function annotationList(value: unknown): VersionAnnotation[] {
  if (!Array.isArray(value) || value.length > MAX_VERSION_ANNOTATIONS) unavailable();
  const history = new Map<string, VersionAnnotation['kind']>();
  const superseded = new Set<string>();
  return value.map(item => {
    const annotation = versionAnnotation(item);
    const {id, previous_id, kind} = annotation;
    if (history.has(id)) unavailable();
    if (previous_id !== null) {
      if (history.get(previous_id) !== kind || superseded.has(previous_id)) unavailable();
      superseded.add(previous_id);
    }
    history.set(id, kind);
    return annotation;
  });
}
function analysisJob(value: unknown, workspaceId: string, recordingId: string): AnalysisJob {
  if (!record(value) || !exactKeys(value, ['id', 'workspace_id', 'recording_id', 'status',
      'attempts', 'failure_code', 'created_at', 'updated_at']) ||
      typeof value.id !== 'string' || !uuid.test(value.id) ||
      value.workspace_id !== workspaceId || value.recording_id !== recordingId ||
      (value.status !== 'queued' && value.status !== 'running' && value.status !== 'succeeded' && value.status !== 'failed') ||
      typeof value.attempts !== 'number' || !Number.isInteger(value.attempts) || value.attempts < 0 || value.attempts > 3 ||
      (value.failure_code !== null && value.failure_code !== 'decode_failed' &&
        value.failure_code !== 'processing_failed' && value.failure_code !== 'lease_expired') ||
      typeof value.created_at !== 'string' || typeof value.updated_at !== 'string' ||
      !Number.isFinite(Date.parse(value.created_at)) || !Number.isFinite(Date.parse(value.updated_at)) ||
      Date.parse(value.updated_at) < Date.parse(value.created_at)) unavailable();
  return {id: value.id, workspace_id: workspaceId, recording_id: recordingId,
    status: value.status, attempts: value.attempts, failure_code: value.failure_code,
    created_at: value.created_at, updated_at: value.updated_at};
}
function span(value: unknown): readonly [number, number] {
  if (!Array.isArray(value) || value.length !== 2 || value[0] !== 0 ||
      typeof value[1] !== 'number' || !Number.isFinite(value[1]) ||
      value[1] <= 0 || value[1] > 300) unavailable();
  return [0, value[1]];
}
function distance(value: unknown): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) unavailable();
  return value;
}
function nullableDistance(value: unknown): number | null {
  return value === null ? null : distance(value);
}
function searchResult(value: unknown, sourceId: string, expected: SearchOptions): SearchResult {
  if (!record(value) || !exactKeys(value, [
    'status', 'component', 'transposition_invariant', 'source_span_seconds', 'matches', 'limitations',
  ]) || (value.status !== 'ranked' && value.status !== 'insufficient_query_evidence' &&
    value.status !== 'no_comparable_candidates') || value.component !== expected.component ||
    value.transposition_invariant !== expected.transposition_invariant ||
    !Array.isArray(value.matches) || value.matches.length > expected.limit ||
    !Array.isArray(value.limitations) || value.limitations.length !== RETRIEVAL_LIMITATIONS.length ||
    !RETRIEVAL_LIMITATIONS.every((item, i) => (value.limitations as unknown[])[i] === item)) unavailable();
  const sourceSpan = value.source_span_seconds === null ? null : span(value.source_span_seconds);
  if ((value.status === 'ranked') !== (value.matches.length > 0) ||
      (value.status === 'insufficient_query_evidence') !== (sourceSpan === null)) unavailable();
  const seen = new Set([sourceId.toLowerCase()]);
  let previous = -1;
  const matches: SearchMatch[] = value.matches.map(item => {
    if (!record(item) || !exactKeys(item, ['recording_id', 'analysis_span_seconds', 'selected_distance', 'evidence']) ||
        typeof item.recording_id !== 'string' || !uuid.test(item.recording_id) ||
        seen.has(item.recording_id.toLowerCase()) || !record(item.evidence) ||
        !exactKeys(item.evidence, ['version', 'acoustic_distance', 'pitch_class_distance', 'candidate_rotation']) ||
        item.evidence.version !== 'acoustic-pitch-class-v1') unavailable();
    seen.add(item.recording_id.toLowerCase());
    const acoustic = nullableDistance(item.evidence.acoustic_distance);
    const pitch = nullableDistance(item.evidence.pitch_class_distance);
    const rotation = item.evidence.candidate_rotation;
    if (rotation !== null && (typeof rotation !== 'number' || !Number.isInteger(rotation) ||
        rotation < 0 || rotation > 11 || (!expected.transposition_invariant && rotation !== 0))) unavailable();
    if ((pitch === null) !== (rotation === null)) unavailable();
    const selected = distance(item.selected_distance);
    if (selected !== (expected.component === 'acoustic' ? acoustic : pitch) || selected < previous) unavailable();
    previous = selected;
    return { recording_id: item.recording_id, analysis_span_seconds: span(item.analysis_span_seconds),
      selected_distance: selected, evidence: {version: 'acoustic-pitch-class-v1',
      acoustic_distance: acoustic, pitch_class_distance: pitch, candidate_rotation: rotation} };
  });
  return {status: value.status, component: expected.component,
    transposition_invariant: expected.transposition_invariant, source_span_seconds: sourceSpan,
    matches, limitations: [...RETRIEVAL_LIMITATIONS]};
}
function passageResult(value: unknown, sourceId: string, limit: number): PassageResult {
  if (!record(value) || !exactKeys(value, ['status', 'matches', 'limitations']) ||
      (value.status !== 'ranked' && value.status !== 'insufficient_query_evidence' &&
        value.status !== 'no_comparable_passages') ||
      !Array.isArray(value.matches) || value.matches.length > limit ||
      (value.status === 'ranked') !== (value.matches.length > 0) ||
      !Array.isArray(value.limitations) || value.limitations.length !== PASSAGE_LIMITATIONS.length ||
      !PASSAGE_LIMITATIONS.every((item, index) => (value.limitations as unknown[])[index] === item)) unavailable();

  const seen = new Set([sourceId.toLowerCase()]);
  const matches: PassageMatch[] = value.matches.map(item => {
    if (!record(item) || !exactKeys(item, ['recording_id', 'alignment']) ||
        typeof item.recording_id !== 'string' || !uuid.test(item.recording_id) ||
        seen.has(item.recording_id.toLowerCase())) unavailable();
    seen.add(item.recording_id.toLowerCase());
    const alignment = parseComparisonResult(item.alignment);
    const {status, source_span, candidate_span} = alignment;
    if (status !== 'aligned' || source_span === null || candidate_span === null) unavailable();
    return {recording_id: item.recording_id, alignment: {...alignment, status, source_span, candidate_span}};
  });
  return {status: value.status, matches, limitations: [...PASSAGE_LIMITATIONS]};
}
function validWorkspaceId(value: string): string {
  if (typeof value !== 'string' || !uuid.test(value)) throw new RequestError('invalid');
  return value;
}
function token(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 8192 &&
    /^[\x21-\x7E]+$/.test(value);
}

export function makeClient(config: Config, send = fetch, now = Date.now) {
  const recordingErasureEnabled = isLoopbackHost(new URL(config.apiOrigin).hostname);
  async function request(url: string, init: RequestInit, signal?: AbortSignal, recordingRequest = false) {
    const timeout = AbortSignal.timeout(recordingRequest && init.method === 'POST' ? 60_000 : 15_000);
    try {
      const response = await send(url, {
        ...init,
        signal: signal ? AbortSignal.any([timeout, signal]) : timeout,
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        referrerPolicy: 'no-referrer',
      });
      if (!response.ok) throw (recordingRequest ? recordingStatusError(response.status) : statusError(response.status));
      return response;
    } catch (error) {
      if (error instanceof RequestError) throw error;
      throw new RequestError('unavailable');
    }
  }
  function authorization(session: Session): string {
    if (!token(session.accessToken) || !Number.isFinite(session.expiresAt) ||
        session.expiresAt <= now()) throw new RequestError('unauthorized');
    return 'Bearer ' + session.accessToken;
  }
  function projectPath(w: string, p?: string, i?: string): string {
    const path = '/api/workspaces/' + validWorkspaceId(w) + '/projects';
    return p === undefined ? path : path + '/' + validWorkspaceId(p) + '/ideas' +
      (i === undefined ? '' : '/' + validWorkspaceId(i));
  }
  function membersPath(workspaceId: string): string {
    return '/api/workspaces/' + validWorkspaceId(workspaceId) + '/members';
  }
  function annotationPath(workspace: string, project: string, idea: string, version: string): string {
    return projectPath(workspace, project, idea) + '/versions/' + validWorkspaceId(version) + '/annotations';
  }
  async function graphRequest(session: Session, path: string, signal?: AbortSignal, body?: object, code = 200): Promise<Response> {
    const response = await request(config.apiOrigin + path, {
      method: body === undefined ? 'GET' : 'POST',
      headers: {Authorization: authorization(session), Accept: 'application/json',
        ...(body === undefined ? {} : {'Content-Type': 'application/json'})},
      ...(body === undefined ? {} : {body: JSON.stringify(body)}),
    }, signal, true);
    if (response.status !== code) unavailable();
    return response;
  }
  return {
    recordingErasureEnabled,
    async listProjects(session: Session, workspaceId: string, signal?: AbortSignal) {
      return graphList(await json(await graphRequest(session, projectPath(workspaceId), signal)),32);
    },
    async createProject(session: Session, workspaceId: string, name: string, signal?: AbortSignal) {
      return namedGraphResource(await json(await graphRequest(session, projectPath(workspaceId), signal,{name:graphName(name)},201)));
    },
    async listIdeas(session: Session, workspaceId: string, projectId: string, signal?: AbortSignal) {
      return graphList(await json(await graphRequest(session,projectPath(workspaceId,projectId),signal)),128);
    },
    async createIdea(session: Session, workspaceId: string, projectId: string, name: string, signal?: AbortSignal) {
      return namedGraphResource(await json(await graphRequest(session,projectPath(workspaceId,projectId),signal,{name:graphName(name)},201)));
    },
    async getVersionGraph(session: Session, workspaceId: string, projectId: string, ideaId: string, signal?: AbortSignal) {
      return graphSnapshot(await json(await graphRequest(session,projectPath(workspaceId,projectId,ideaId)+'/versions',signal)));
    },
    async getPreferredTake(session: Session, workspaceId: string, projectId: string, ideaId: string,
                           signal?: AbortSignal): Promise<PreferredTake> {
      const path = projectPath(workspaceId, projectId, ideaId) + '/preferred-take';
      return preferredTake(await json(await graphRequest(session, path, signal)));
    },
    async setPreferredTake(session: Session, workspaceId: string, projectId: string, ideaId: string,
                           versionId: string | null, signal?: AbortSignal): Promise<PreferredTake> {
      const path = projectPath(workspaceId, projectId, ideaId) + '/preferred-take';
      const body = {version_id: versionId === null ? null : validWorkspaceId(versionId).toLowerCase()};
      const result = preferredTake(await json(await graphRequest(session, path, signal, body)));
      if ((result.version_id?.toLowerCase() ?? null) !== body.version_id) unavailable();
      return result;
    },
    async addVersion(session: Session, workspaceId: string, projectId: string, ideaId: string, recordingId: string, signal?: AbortSignal) {
      const version = graphVersion(await json(await graphRequest(session,projectPath(workspaceId,projectId,ideaId)+'/versions',signal,{recording_id:validWorkspaceId(recordingId)},201)));
      if (version.recording_id !== recordingId) unavailable();
      return version;
    },
    async linkVersions(session: Session, workspaceId: string, projectId: string, ideaId: string, parentId: string, childId: string, signal?: AbortSignal): Promise<void> {
      if (parentId.toLowerCase() === childId.toLowerCase()) throw new RequestError('invalid');
      await graphRequest(session,projectPath(workspaceId,projectId,ideaId)+'/links',signal,
        {parent_id:validWorkspaceId(parentId),child_id:validWorkspaceId(childId)},204);
    },
    async listAnnotations(session: Session, workspaceId: string, projectId: string, ideaId: string,
                          versionId: string, signal?: AbortSignal): Promise<VersionAnnotation[]> {
      const path = annotationPath(workspaceId, projectId, ideaId, versionId);
      return annotationList(await json(await graphRequest(session, path, signal)));
    },
    async appendAnnotation(session: Session, workspaceId: string, projectId: string, ideaId: string,
                           versionId: string, draft: AnnotationDraft, signal?: AbortSignal): Promise<VersionAnnotation> {
      const path = annotationPath(workspaceId, projectId, ideaId, versionId);
      if (!record(draft) || !annotationFields(draft, ['previous_id', 'at_ms', 'kind', 'text'])) {
        throw new RequestError('invalid');
      }
      const body = {previous_id: draft.previous_id?.toLowerCase() ?? null, at_ms: draft.at_ms,
        kind: draft.kind, text: draft.text.trim()};
      const result = versionAnnotation(await json(await graphRequest(session, path, signal, body, 201)));
      if (result.previous_id !== body.previous_id || result.at_ms !== body.at_ms ||
          result.kind !== body.kind || result.text !== body.text) unavailable();
      return result;
    },
    async compareRecordings(session: Session, workspaceId: string, sourceId: string, candidateId: string, signal?: AbortSignal): Promise<ComparisonResult> {
      if (sourceId.toLowerCase() === candidateId.toLowerCase()) throw new RequestError('invalid');
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(sourceId) + '/compare/' + validWorkspaceId(candidateId);
      const response = await graphRequest(session,path,signal);
      try { return parseComparisonResult(await json(response)); } catch { unavailable(); }
    },
    async signIn(email: string, password: string, signal?: AbortSignal): Promise<Session> {
      if (!email.trim() || !password || email.length > 254 || password.length > 4096) {
        throw new RequestError('invalid');
      }
      const response = await request(config.supabaseOrigin + '/auth/v1/token?grant_type=password', {
        method: 'POST',
        headers: { apikey: config.publishableKey, 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.trim(), password }),
      }, signal);
      const value = await json(response);
      if (
        !record(value) || !token(value.access_token) ||
        typeof value.expires_in !== 'number' || !Number.isFinite(value.expires_in) ||
        value.expires_in <= 0 || value.expires_in > 86_400
      ) throw new RequestError('unavailable');
      // Intentionally discard refresh token; do not persist any user session.
      return { accessToken: value.access_token, expiresAt: now() + value.expires_in * 1000 };
    },
    async signOut(session: Session, signal?: AbortSignal): Promise<void> {
      await request(config.supabaseOrigin + '/auth/v1/logout?scope=local', {
        method: 'POST',
        headers: { apikey: config.publishableKey, Authorization: authorization(session) },
      }, signal);
    },
    async listWorkspaces(session: Session, signal?: AbortSignal): Promise<Workspace[]> {
      const response = await request(config.apiOrigin + '/api/workspaces', {
        method: 'GET',
        headers: { Authorization: authorization(session), Accept: 'application/json' },
      }, signal);
      const value = await json(response);
      if (!Array.isArray(value)) throw new RequestError('unavailable');
      return value.map(workspace);
    },
    async listWorkspaceMembers(session: Session, workspaceId: string, signal?: AbortSignal): Promise<WorkspaceMember[]> {
      const response = await graphRequest(session, membersPath(workspaceId), signal);
      return workspaceMembers(await json(response));
    },
    async revokeWorkspaceMember(session: Session, workspaceId: string, userId: string, signal?: AbortSignal): Promise<void> {
      const path = membersPath(workspaceId) + '/' + validWorkspaceId(userId) + '/revoke';
      const response = await request(config.apiOrigin + path, {
        method: 'POST', headers: {Authorization: authorization(session), Accept: 'application/json'},
      }, signal, true);
      if (response.status !== 204) unavailable();
    },
    async createWorkspace(session: Session, name: string, signal?: AbortSignal): Promise<Workspace> {
      const trimmed = name.trim();
      if (!trimmed || [...trimmed].length > 120 || trimmed.includes('\0')) throw new RequestError('invalid');
      const response = await request(config.apiOrigin + '/api/workspaces', {
        method: 'POST',
        headers: { Authorization: authorization(session), 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: trimmed }),
      }, signal);
      return workspace(await json(response));
    },
    async listRecordings(session: Session, workspaceId: string, signal?: AbortSignal): Promise<Recording[]> {
      const id = validWorkspaceId(workspaceId);
      const response = await request(config.apiOrigin + '/api/workspaces/' + id + '/recordings', {
        method: 'GET', headers: { Authorization: authorization(session), Accept: 'application/json' },
      }, signal, true);
      const value = await json(response);
      if (!Array.isArray(value) || value.length > 50) throw new RequestError('unavailable');
      return value.map(item => recording(item, id));
    },
    async requestRecordingErasure(session: Session, workspaceId: string, recordingId: string, signal?: AbortSignal): Promise<void> {
      if (!recordingErasureEnabled) throw new RequestError('forbidden');
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' + validWorkspaceId(recordingId);
      const response = await request(config.apiOrigin + path, {
        method: 'DELETE', headers: { Authorization: authorization(session), Accept: 'application/json' },
      }, signal, true);
      if (response.status !== 202) unavailable();
      const value = await json(response);
      if (!record(value) || !exactKeys(value, ['status']) || value.status !== 'erasure_requested') unavailable();
    },
    async enqueueAnalysis(session: Session, workspaceId: string, recordingId: string, signal?: AbortSignal): Promise<AnalysisJob> {
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(recordingId) + '/analysis';
      const response = await request(config.apiOrigin + path, {
        method: 'POST', headers: {Authorization: authorization(session), Accept: 'application/json'},
      }, signal, true);
      if (response.status !== 202) unavailable();
      return analysisJob(await json(response), workspaceId, recordingId);
    },
    async getAnalysisStatus(session: Session, workspaceId: string, recordingId: string, signal?: AbortSignal): Promise<AnalysisJob> {
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(recordingId) + '/analysis';
      const response = await request(config.apiOrigin + path, {
        method: 'GET', headers: {Authorization: authorization(session), Accept: 'application/json'},
      }, signal, true);
      if (response.status !== 200) unavailable();
      return analysisJob(await json(response), workspaceId, recordingId);
    },
    async indexRecording(session: Session, workspaceId: string, recordingId: string, signal?: AbortSignal): Promise<void> {
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(recordingId) + '/retrieval-index';
      const response = await request(config.apiOrigin + path, {
        method: 'POST', headers: {Authorization: authorization(session)},
      }, signal, true);
      if (response.status !== 204) unavailable();
    },
    async searchRecording(session: Session, workspaceId: string, recordingId: string,
                          options: SearchOptions, signal?: AbortSignal): Promise<SearchResult> {
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(recordingId) + '/similar';
      if (!options || !['acoustic', 'pitch_class'].includes(options.component) ||
          !Number.isInteger(options.limit) || options.limit < 1 || options.limit > 10 ||
          typeof options.transposition_invariant !== 'boolean' ||
          (options.transposition_invariant && options.component !== 'pitch_class')) throw new RequestError('invalid');
      const expected: SearchOptions = {component: options.component, limit: options.limit,
        transposition_invariant: options.transposition_invariant};
      const query = new URLSearchParams({component: expected.component, limit: String(expected.limit),
        transposition_invariant: String(expected.transposition_invariant)});
      const response = await request(config.apiOrigin + path + '?' + query, {
        method: 'GET', headers: {Authorization: authorization(session), Accept: 'application/json'},
      }, signal, true);
      return searchResult(await json(response), recordingId, expected);
    },
    async searchPassages(session: Session, workspaceId: string, recordingId: string,
                         limit: number, signal?: AbortSignal): Promise<PassageResult> {
      const path = '/api/workspaces/' + validWorkspaceId(workspaceId) + '/recordings/' +
        validWorkspaceId(recordingId) + '/passages';
      if (!Number.isInteger(limit) || limit < 1 || limit > 10) throw new RequestError('invalid');
      const response = await request(config.apiOrigin + path + '?limit=' + limit, {
        method: 'GET', headers: {Authorization: authorization(session), Accept: 'application/json'},
      }, signal, true);
      if (response.status !== 200) unavailable();
      try { return passageResult(await json(response), recordingId, limit); } catch { unavailable(); }
    },
    async uploadRecording(session: Session, workspaceId: string, file: File, title: string,
                          authorized: boolean, signal?: AbortSignal): Promise<Recording> {
      const id = validWorkspaceId(workspaceId);
      const trimmed = title.trim();
      if (authorized !== true || !(file instanceof File) || !file.name.toLowerCase().endsWith('.wav') ||
          file.name.startsWith('.') || file.name !== file.name.trim() ||
          /[\x00-\x1f\x7f/\\:]/u.test(file.name) || [...file.name].length > 160 ||
          !trimmed || [...trimmed].length > 120 || /[\x00-\x1f\x7f]/u.test(trimmed) ||
          !['', 'audio/wav', 'audio/x-wav', 'audio/wave'].includes(file.type) || file.size < 1) {
        throw new RequestError('invalid');
      }
      if (file.size > MAX_RECORDING_BYTES) throw new RequestError('too_large');
      let encodedFilename: string, encodedTitle: string;
      try {
        encodedFilename = encodeURIComponent(file.name);
        encodedTitle = encodeURIComponent(trimmed);
      } catch { throw new RequestError('invalid'); }
      const response = await request(config.apiOrigin + '/api/workspaces/' + id + '/recordings', {
        method: 'POST',
        headers: { Authorization: authorization(session), 'Content-Type': 'audio/wav',
          'X-Recording-Filename': encodedFilename, 'X-Recording-Title': encodedTitle,
          'X-Recording-Authorized': 'true' },
        body: file,
      }, signal, true);
      if (response.status !== 201) throw new RequestError('unavailable');
      return recording(await json(response), id);
    },
  };
}
export type Client = ReturnType<typeof makeClient>;
