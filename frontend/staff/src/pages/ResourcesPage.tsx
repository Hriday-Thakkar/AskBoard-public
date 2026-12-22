import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, FileUp, Link2, Plus, RefreshCw, Trash2, Upload } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { IngestionStatus, IngestRequest, RagProfile, RagResource, ResourceType } from '../lib/types';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent, CardHeader } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Select } from '../components/ui/select';

const PRESETS: { value: 'sliding-window' | 'type-tailored'; label: string }[] = [
  { value: 'sliding-window', label: 'sliding-window (baseline)' },
  { value: 'type-tailored', label: 'type-tailored' },
];
const KNOWN_MODELS = [
  'sentence-transformers/all-MiniLM-L6-v2',
  'Alibaba-NLP/gte-Qwen2-1.5B-instruct',
  'BAAI/bge-small-en-v1.5',
];
const TYPE_LABEL: Record<ResourceType, string> = {
  syllabus: 'Syllabus',
  schedule: 'Schedule',
  repository: 'Repository',
  historical_qa: 'Board Q&A history',
};
const UPLOAD_ACCEPT: Record<string, string> = {
  syllabus: '.html,.htm',
  schedule: '.html,.htm',
  repository: '.zip,.md,.pdf',
};
const PROFILE_NAME = /^[a-z0-9]([a-z0-9-]{0,29}[a-z0-9])$/;

function formatTime(value: string | null): string {
  if (!value) return 'never';
  // The API sends UTC timestamps without a zone marker.
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`);
  return date.toLocaleString();
}

function statusBadge(i: IngestionStatus) {
  if (i.status === 'DONE') return <Badge variant="success">Done</Badge>;
  if (i.status === 'FAILED') return <Badge variant="danger">Failed</Badge>;
  return <Badge variant="warning">{i.status === 'RUNNING' ? 'Running…' : 'Queued'}</Badge>;
}

interface IngestFormProps {
  profiles: RagProfile[];
  showRefetch: boolean;
  submitLabel: string;
  busy: boolean;
  onSubmit: (body: IngestRequest) => void;
}

/** Choose a profile (an existing one, or a new name with a preset) and start ingesting. */
function IngestForm({ profiles, showRefetch, submitLabel, busy, onSubmit }: IngestFormProps) {
  const listId = useRef(`profiles-${Math.random().toString(36).slice(2)}`).current;
  const [profile, setProfile] = useState('');
  const [preset, setPreset] = useState<'sliding-window' | 'type-tailored'>('sliding-window');
  const [model, setModel] = useState('');
  const [refetch, setRefetch] = useState(false);
  const exists = profiles.some((p) => p.name === profile);
  const validName = PROFILE_NAME.test(profile);

  function submit(e: React.FormEvent) {
    e.preventDefault();
    const body: IngestRequest = { profile, refetch };
    if (!exists) {
      body.preset = preset;
      if (model.trim()) body.embedding_model = model.trim();
    }
    onSubmit(body);
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="block text-sm text-fg-muted">
          Profile
          <Input
            list={listId}
            value={profile}
            onChange={(e) => setProfile(e.target.value.trim().toLowerCase())}
            placeholder="sliding-window"
            className="mt-1 block w-56"
            required
          />
          <datalist id={listId}>
            {profiles.map((p) => (
              <option key={p.name} value={p.name} />
            ))}
          </datalist>
        </label>
        {profile && !exists && (
          <>
            <label className="block text-sm text-fg-muted">
              Chunking preset (new profile)
              <Select
                value={preset}
                onChange={(e) => setPreset(e.target.value as typeof preset)}
                className="mt-1 block"
              >
                {PRESETS.map((p) => (
                  <option key={p.value} value={p.value}>
                    {p.label}
                  </option>
                ))}
              </Select>
            </label>
            <label className="block text-sm text-fg-muted">
              Embedding model (optional)
              <Input
                list="embedding-models"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder="preset default: all-MiniLM-L6-v2"
                className="mt-1 block w-72"
              />
              <datalist id="embedding-models">
                {KNOWN_MODELS.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </label>
          </>
        )}
        <Button type="submit" disabled={busy || !validName}>
          {submitLabel}
        </Button>
      </div>
      {showRefetch && (
        <label className="flex items-center gap-2 text-sm text-fg-muted">
          <input
            type="checkbox"
            checked={refetch}
            onChange={(e) => setRefetch(e.target.checked)}
            className="h-4 w-4 accent-[rgb(var(--color-accent))]"
          />
          Re-fetch the source first
        </label>
      )}
      {profile && !validName && (
        <p className="text-sm text-danger-text">
          Profile names are 2–31 characters: lowercase letters, digits and hyphens, starting and ending
          with a letter or digit.
        </p>
      )}
      {profile && exists && (
        <p className="text-sm text-fg-subtle">
          This profile already exists, so its chunking and embedding model are fixed.
        </p>
      )}
    </form>
  );
}

export default function ResourcesPage() {
  const { courseId } = useCourse();
  const [resources, setResources] = useState<RagResource[]>([]);
  const [profiles, setProfiles] = useState<RagProfile[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [openIngest, setOpenIngest] = useState<number | null>(null);

  const [regType, setRegType] = useState<'syllabus' | 'schedule' | 'repository'>('syllabus');
  const [regName, setRegName] = useState('');
  const [regUrl, setRegUrl] = useState('');
  const [upType, setUpType] = useState<'syllabus' | 'schedule' | 'repository'>('syllabus');
  const [upName, setUpName] = useState('');
  const [upSource, setUpSource] = useState('');
  const [upFile, setUpFile] = useState<File | null>(null);
  const upFileInput = useRef<HTMLInputElement>(null);
  const replaceInput = useRef<HTMLInputElement>(null);
  const replaceTarget = useRef<number | null>(null);

  const base = `/courses/${courseId}/rag`;

  const load = useCallback(async () => {
    if (!courseId) return;
    try {
      const [r, p] = await Promise.all([
        api.get<RagResource[]>(`${base}/resources`),
        api.get<RagProfile[]>(`${base}/profiles`),
      ]);
      setResources(r);
      setProfiles(p);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load resources');
    } finally {
      setLoading(false);
    }
  }, [base, courseId]);

  useEffect(() => {
    void load();
  }, [load]);

  const active = resources.some((r) =>
    r.ingestions.some((i) => i.status === 'PENDING' || i.status === 'RUNNING')
  );
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => void load(), 3000);
    return () => window.clearInterval(timer);
  }, [active, load]);

  /** Run an action, then refresh. Shows the server's message if it fails. */
  async function act(action: () => Promise<unknown>, success?: string) {
    setBusy(true);
    setError('');
    setNotice('');
    try {
      await action();
      if (success) setNotice(success);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Something went wrong');
    } finally {
      setBusy(false);
    }
  }

  function register(e: React.FormEvent) {
    e.preventDefault();
    void act(async () => {
      await api.post(`${base}/resources`, { resource_type: regType, name: regName, source_url: regUrl });
      setRegName('');
      setRegUrl('');
    }, 'Resource registered. Choose a profile to ingest it.');
  }

  function uploadFile(e: React.FormEvent) {
    e.preventDefault();
    if (!upFile) return;
    void act(async () => {
      const form = new FormData();
      form.append('resource_type', upType);
      form.append('name', upName);
      form.append('file', upFile);
      if (upSource.trim()) form.append('source_url', upSource.trim());
      await api.upload(`${base}/resources/upload`, form);
      setUpName('');
      setUpSource('');
      setUpFile(null);
      if (upFileInput.current) upFileInput.current.value = '';
    }, 'File uploaded. Choose a profile to ingest it.');
  }

  function replaceFile(file: File) {
    const id = replaceTarget.current;
    if (id === null) return;
    void act(async () => {
      const form = new FormData();
      form.append('file', file);
      await api.upload(`${base}/resources/${id}/upload`, form, 'PUT');
    }, 'File replaced. Profiles built from the old file now show as stale.');
  }

  function ingest(resource: RagResource, body: IngestRequest) {
    void act(async () => {
      await api.post(`${base}/resources/${resource.id}/ingest`, body);
      setOpenIngest(null);
    }, `Ingesting “${resource.name}” into ${body.profile}.`);
  }

  function ingestAll(body: IngestRequest) {
    void act(
      () => api.post(`${base}/ingest-all`, body),
      `Ingesting every resource into ${body.profile}.`
    );
  }

  function refresh(resource: RagResource, item: IngestionStatus) {
    // A stale profile is brought up to date from the current snapshot; a current one is re-synced.
    const refetch = !item.stale && resource.source_kind !== 'upload';
    void act(
      () => api.post(`${base}/resources/${resource.id}/ingest`, { profile: item.profile, refetch }),
      `Re-ingesting “${resource.name}” into ${item.profile}.`
    );
  }

  function remove(resource: RagResource) {
    if (!window.confirm(`Delete “${resource.name}” and all of its indexed chunks?`)) return;
    void act(() => api.delete(`${base}/resources/${resource.id}`), `Deleted “${resource.name}”.`);
  }

  function removeProfile(profile: RagProfile) {
    if (!window.confirm(`Delete profile “${profile.name}” and its whole collection?`)) return;
    void act(() => api.delete(`${base}/profiles/${profile.name}`), `Deleted profile ${profile.name}.`);
  }

  if (!courseId) return <p className="p-8 text-fg-subtle">Pick a course first.</p>;

  const hasBoard = resources.some((r) => r.resource_type === 'historical_qa');

  return (
    <div className="mx-auto max-w-4xl space-y-8 p-8">
      <div>
        <h2 className="text-2xl font-bold text-fg">Resources</h2>
        <p className="mt-1 text-sm text-fg-subtle">
          Course material the AI answers from. Register a source, then ingest it into a profile: a named
          chunking and embedding configuration. A new profile name makes a separate copy, so
          configurations can be compared side by side.
        </p>
      </div>

      {error && (
        <p role="alert" className="flex items-start gap-2 text-sm text-danger-text">
          <AlertTriangle size={16} className="mt-0.5 shrink-0" aria-hidden="true" /> {error}
        </p>
      )}
      {notice && (
        <p role="status" className="text-sm text-success-text">
          {notice}
        </p>
      )}

      <div className="grid gap-6 md:grid-cols-2">
        <Card>
          <CardHeader>
            <h3 className="flex items-center gap-2 font-semibold text-fg">
              <Link2 size={16} aria-hidden="true" /> Register by URL
            </h3>
            <p className="mt-1 text-sm text-fg-subtle">The server fetches it when you ingest.</p>
          </CardHeader>
          <CardContent>
            <form onSubmit={register} className="space-y-3">
              <Select
                aria-label="Resource type"
                value={regType}
                onChange={(e) => setRegType(e.target.value as typeof regType)}
                className="w-full"
              >
                <option value="syllabus">Syllabus (web page)</option>
                <option value="schedule">Schedule (web page)</option>
                <option value="repository">Course repository (git)</option>
              </Select>
              <Input
                aria-label="Name"
                placeholder="Name, e.g. Fall 2026 syllabus"
                value={regName}
                onChange={(e) => setRegName(e.target.value)}
                required
              />
              <Input
                aria-label="URL"
                type="url"
                placeholder={
                  regType === 'repository'
                    ? 'https://git.doit.wisc.edu/group/project.git'
                    : 'https://…'
                }
                value={regUrl}
                onChange={(e) => setRegUrl(e.target.value)}
                required
              />
              <Button type="submit" disabled={busy}>
                <span className="flex items-center gap-1.5">
                  <Plus size={16} aria-hidden="true" /> Register
                </span>
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <h3 className="flex items-center gap-2 font-semibold text-fg">
              <FileUp size={16} aria-hidden="true" /> Upload a file
            </h3>
            <p className="mt-1 text-sm text-fg-subtle">For a source that can’t be reached by URL.</p>
          </CardHeader>
          <CardContent>
            <form onSubmit={uploadFile} className="space-y-3">
              <Select
                aria-label="Upload type"
                value={upType}
                onChange={(e) => setUpType(e.target.value as typeof upType)}
                className="w-full"
              >
                <option value="syllabus">Syllabus (.html)</option>
                <option value="schedule">Schedule (.html)</option>
                <option value="repository">Repository (.zip, or one .md / .pdf)</option>
              </Select>
              <Input
                aria-label="Name"
                placeholder="Name"
                value={upName}
                onChange={(e) => setUpName(e.target.value)}
                required
              />
              <Input
                aria-label="Source URL"
                placeholder="Source URL this stands in for (used in citations)"
                value={upSource}
                onChange={(e) => setUpSource(e.target.value)}
              />
              <input
                ref={upFileInput}
                aria-label="File"
                type="file"
                accept={UPLOAD_ACCEPT[upType]}
                onChange={(e) => setUpFile(e.target.files?.[0] ?? null)}
                className="block w-full text-sm text-fg-muted file:mr-3 file:rounded-lg file:border file:border-line-input file:bg-surface-muted file:px-3 file:py-1.5 file:text-sm file:font-semibold file:text-fg"
                required
              />
              <Button type="submit" disabled={busy || !upFile}>
                <span className="flex items-center gap-1.5">
                  <Upload size={16} aria-hidden="true" /> Upload
                </span>
              </Button>
            </form>
          </CardContent>
        </Card>
      </div>

      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h3 className="text-lg font-semibold text-fg">Registered resources</h3>
          {!hasBoard && (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() =>
                void act(
                  () =>
                    api.post(`${base}/resources`, { resource_type: 'historical_qa', name: 'Board history' }),
                  'Board Q&A history added.'
                )
              }
            >
              Add the board’s Q&A history
            </Button>
          )}
        </div>

        <input
          ref={replaceInput}
          type="file"
          hidden
          aria-label="Replacement file"
          onChange={(e) => {
            const file = e.target.files?.[0];
            if (file) replaceFile(file);
            e.target.value = '';
          }}
        />

        {loading ? (
          <p className="text-fg-subtle">Loading…</p>
        ) : resources.length === 0 ? (
          <p className="text-fg-subtle">Nothing registered yet.</p>
        ) : (
          resources.map((r) => (
            <Card key={r.id}>
              <CardContent className="space-y-3 pt-6">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="flex flex-wrap items-center gap-2 font-semibold text-fg">
                      {r.name}
                      <Badge>{TYPE_LABEL[r.resource_type]}</Badge>
                      <Badge variant="outline">
                        {r.source_kind === 'url' ? 'URL' : r.source_kind === 'upload' ? 'Uploaded' : 'Board'}
                      </Badge>
                    </p>
                    <p className="mt-1 break-all text-sm text-fg-subtle">
                      {r.source_url ?? (r.source_kind === 'board' ? 'Accepted and closed threads on this board' : 'No source URL')}
                      {' · '}last fetched {formatTime(r.last_fetched_at)}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => setOpenIngest(openIngest === r.id ? null : r.id)}
                    >
                      Ingest into a profile
                    </Button>
                    {r.source_kind === 'upload' && (
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={busy}
                        onClick={() => {
                          replaceTarget.current = r.id;
                          replaceInput.current?.click();
                        }}
                      >
                        Replace file
                      </Button>
                    )}
                    <Button size="sm" variant="destructive" disabled={busy} onClick={() => remove(r)}>
                      <span className="flex items-center gap-1.5">
                        <Trash2 size={14} aria-hidden="true" /> Delete
                      </span>
                    </Button>
                  </div>
                </div>

                {r.ingestions.length > 0 && (
                  <ul className="space-y-2">
                    {r.ingestions.map((i) => (
                      <li
                        key={i.profile}
                        className="rounded-lg border border-line bg-surface-muted px-3 py-2"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2 text-sm">
                            <span className="font-medium text-fg">{i.profile}</span>
                            {statusBadge(i)}
                            {i.status === 'DONE' && (
                              <span className="text-fg-subtle">{i.chunk_count} chunks</span>
                            )}
                            {i.stale && <Badge variant="warning">Stale</Badge>}
                            {i.needs_reingest && <Badge variant="warning">Needs re-ingest</Badge>}
                          </div>
                          <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy || i.status === 'PENDING' || i.status === 'RUNNING'}
                            onClick={() => refresh(r, i)}
                            aria-label={`${i.stale ? 'Update' : r.source_kind === 'upload' ? 'Re-ingest' : 'Re-sync'} ${r.name} in ${i.profile}`}
                          >
                            <span className="flex items-center gap-1.5">
                              <RefreshCw size={14} aria-hidden="true" />
                              {i.stale ? 'Update' : r.source_kind === 'upload' ? 'Re-ingest' : 'Re-sync'}
                            </span>
                          </Button>
                        </div>
                        {i.error && (
                          <p
                            className={`mt-1 text-sm ${i.status === 'FAILED' ? 'text-danger-text' : 'text-warning-text'}`}
                          >
                            {i.error}
                          </p>
                        )}
                      </li>
                    ))}
                  </ul>
                )}

                {openIngest === r.id && (
                  <div className="rounded-lg border border-line p-4">
                    <IngestForm
                      profiles={profiles}
                      showRefetch={r.source_kind !== 'upload'}
                      submitLabel="Ingest"
                      busy={busy}
                      onSubmit={(body) => ingest(r, body)}
                    />
                  </div>
                )}
              </CardContent>
            </Card>
          ))
        )}
      </section>

      <Card>
        <CardHeader>
          <h3 className="font-semibold text-fg">Ingest everything into one profile</h3>
          <p className="mt-1 text-sm text-fg-subtle">
            Builds a full copy of all registered resources, plus the board’s Q&A history, under one profile.
            Use this to prepare each configuration you want to compare.
          </p>
        </CardHeader>
        <CardContent>
          <IngestForm
            profiles={profiles}
            showRefetch
            submitLabel="Ingest all"
            busy={busy || resources.length === 0}
            onSubmit={ingestAll}
          />
        </CardContent>
      </Card>

      <section className="space-y-3">
        <h3 className="text-lg font-semibold text-fg">Profiles</h3>
        {profiles.length === 0 ? (
          <p className="text-fg-subtle">No profiles yet. Ingesting under a new name creates one.</p>
        ) : (
          profiles.map((p) => (
            <Card key={p.name}>
              <CardContent className="flex flex-wrap items-start justify-between gap-3 pt-6">
                <div className="min-w-0 text-sm">
                  <p className="font-semibold text-fg">{p.name}</p>
                  <p className="mt-1 break-all text-fg-subtle">
                    {p.embedding_model} · collection {p.collection} · {p.resources_ingested}{' '}
                    {p.resources_ingested === 1 ? 'resource' : 'resources'} ingested
                  </p>
                  <p className="mt-1 text-fg-subtle">
                    Chunking:{' '}
                    {Object.entries(p.chunking)
                      .filter(([, cfg]) => cfg !== null)
                      .map(([type, cfg]) => `${type.replace('_', ' ')} ${cfg!.strategy.replace('_', ' ')}`)
                      .join(' · ')}
                  </p>
                </div>
                <Button size="sm" variant="destructive" disabled={busy} onClick={() => removeProfile(p)}>
                  <span className="flex items-center gap-1.5">
                    <Trash2 size={14} aria-hidden="true" /> Delete
                  </span>
                </Button>
              </CardContent>
            </Card>
          ))
        )}
      </section>
    </div>
  );
}
