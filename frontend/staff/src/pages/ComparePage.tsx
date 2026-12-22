import { useEffect, useState } from 'react';
import { AlertTriangle, CheckCircle2, CircleSlash, FlaskConical } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { CompareRequest, CompareResponse, RagHealth, RagProfile } from '../lib/types';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Select } from '../components/ui/select';
import { Textarea } from '../components/ui/textarea';

// The T5 guardrail, verbatim: the baseline system prompt for every comparison.
const BASELINE_PROMPT =
  'Only use the information provided in the tagged context to answer questions. ' +
  'If the context does not contain enough information to answer, say so rather than guessing.';
const DEFAULT_THRESHOLD = 0.4;
const DEFAULT_MODEL = 'qwen2.5:1.5b';

const TYPE_LABELS: Record<string, string> = {
  syllabus: 'Syllabus',
  schedule: 'Schedule',
  repo_markdown: 'Repo markdown',
  repo_pdf: 'Repo PDF',
  historical_qa: 'Earlier thread',
};

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-line bg-surface-muted px-3 py-2">
      <p className="text-xs text-fg-subtle">{label}</p>
      <p className="text-lg font-semibold text-fg tabular-nums">{value}</p>
    </div>
  );
}

function ServiceWarning({ health }: { health: RagHealth | null }) {
  if (!health) return null;
  const down = [
    !health.infinity.ok && 'Infinity (embeddings)',
    !health.chroma.ok && 'ChromaDB (vector store)',
    !health.ollama.ok && 'Ollama (generation)',
  ].filter(Boolean);
  if (down.length === 0) return null;
  return (
    <p className="flex items-center gap-2 rounded-lg bg-warning-soft px-3 py-2 text-sm text-warning-soft-fg">
      <AlertTriangle size={14} aria-hidden="true" /> Not reachable: {down.join(', ')}. Compare runs will fail until
      they are up.
    </p>
  );
}

export default function ComparePage() {
  const { courseId } = useCourse();
  const [profiles, setProfiles] = useState<RagProfile[]>([]);
  const [health, setHealth] = useState<RagHealth | null>(null);
  const [form, setForm] = useState<CompareRequest>({
    question: '',
    ingestion_profile: '',
    similarity_threshold: DEFAULT_THRESHOLD,
    system_prompt: BASELINE_PROMPT,
    generation_model: DEFAULT_MODEL,
  });
  const [result, setResult] = useState<CompareResponse | null>(null);
  const [error, setError] = useState('');
  const [running, setRunning] = useState(false);

  useEffect(() => {
    if (!courseId) return;
    const base = `/courses/${courseId}/rag`;
    void api
      .get<RagProfile[]>(`${base}/profiles`)
      .then((list) => {
        setProfiles(list);
        setForm((f) =>
          list.some((p) => p.name === f.ingestion_profile)
            ? f
            : { ...f, ingestion_profile: list[0]?.name ?? '' }
        );
      })
      .catch(() => setProfiles([]));
    void api
      .get<RagHealth>(`${base}/health`)
      .then((h) => {
        setHealth(h);
        setForm((f) => (f.ingestion_profile ? f : { ...f, ingestion_profile: h.default_profile }));
      })
      .catch(() => setHealth(null));
  }, [courseId]);

  const models = health?.ollama.models ?? [];
  const modelOptions = models.includes(form.generation_model) ? models : [form.generation_model, ...models];

  async function run(e: React.FormEvent) {
    e.preventDefault();
    if (!courseId) return;
    setRunning(true);
    setError('');
    setResult(null);
    try {
      setResult(await api.post<CompareResponse>(`/courses/${courseId}/rag/compare`, form));
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Compare failed');
    } finally {
      setRunning(false);
    }
  }

  const set = <K extends keyof CompareRequest>(key: K, value: CompareRequest[K]) =>
    setForm((f) => ({ ...f, [key]: value }));

  return (
    <div className="p-8 max-w-4xl mx-auto space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-bold text-fg">
          <FlaskConical size={22} aria-hidden="true" /> Compare RAG configurations
        </h1>
        <p className="text-sm text-fg-subtle mt-1">
          A dry run of the auto-responder: nothing is posted to the board. Chunking and embedding model come from the
          ingestion profile; threshold, system prompt and generation model apply to this run only.
        </p>
      </div>

      <ServiceWarning health={health} />

      <Card>
        <CardContent className="pt-6">
          <form onSubmit={run} className="space-y-4">
            <label className="block text-sm text-fg-muted">
              Question
              <Textarea
                value={form.question}
                onChange={(e) => set('question', e.target.value)}
                rows={3}
                maxLength={2000}
                placeholder="How many slip days does each student get?"
                className="mt-1"
                required
              />
            </label>
            <div className="grid gap-4 sm:grid-cols-3">
              <label className="block text-sm text-fg-muted">
                Ingestion profile
                <Select
                  value={form.ingestion_profile}
                  onChange={(e) => set('ingestion_profile', e.target.value)}
                  className="mt-1 block w-full"
                  required
                >
                  {profiles.length === 0 && <option value="">No profiles ingested yet</option>}
                  {profiles.map((p) => (
                    <option key={p.name} value={p.name}>
                      {p.name}
                    </option>
                  ))}
                </Select>
              </label>
              <label className="block text-sm text-fg-muted">
                Similarity threshold
                <Input
                  type="number"
                  min={0}
                  max={1}
                  step={0.01}
                  value={form.similarity_threshold}
                  onChange={(e) => set('similarity_threshold', Number(e.target.value))}
                  className="mt-1 block w-full"
                  required
                />
              </label>
              <label className="block text-sm text-fg-muted">
                Generation model
                <Select
                  value={form.generation_model}
                  onChange={(e) => set('generation_model', e.target.value)}
                  className="mt-1 block w-full"
                >
                  {modelOptions.map((m) => (
                    <option key={m} value={m}>
                      {m}
                      {models.includes(m) ? '' : ' (not pulled)'}
                    </option>
                  ))}
                </Select>
              </label>
            </div>
            <label className="block text-sm text-fg-muted">
              System prompt
              <Textarea
                value={form.system_prompt}
                onChange={(e) => set('system_prompt', e.target.value)}
                rows={4}
                maxLength={4000}
                className="mt-1"
                required
              />
            </label>
            <div className="flex items-center gap-3">
              <Button type="submit" disabled={running || !form.ingestion_profile}>
                {running ? 'Running… (CPU generation can take a while)' : 'Run comparison'}
              </Button>
              <Button
                type="button"
                variant="ghost"
                onClick={() => set('system_prompt', BASELINE_PROMPT)}
                disabled={form.system_prompt === BASELINE_PROMPT}
              >
                Reset prompt to baseline
              </Button>
            </div>
            {error && <p className="text-sm text-danger-text">{error}</p>}
          </form>
        </CardContent>
      </Card>

      {result && (
        <Card>
          <CardContent className="pt-6 space-y-5">
            <div className="flex items-center gap-2">
              {result.matched ? (
                <Badge variant="success" className="gap-1">
                  <CheckCircle2 size={12} aria-hidden="true" /> Matched
                </Badge>
              ) : (
                <Badge variant="outline" className="gap-1">
                  <CircleSlash size={12} aria-hidden="true" /> No match above threshold: left for a human
                </Badge>
              )}
              <span className="text-xs text-fg-subtle">
                {result.retrieved_chunks.length} chunk{result.retrieved_chunks.length === 1 ? '' : 's'} at or above{' '}
                {form.similarity_threshold}
              </span>
            </div>

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Metric label="Embedding" value={`${result.metrics.embedding_time_ms} ms`} />
              <Metric label="Retrieval" value={`${result.metrics.retrieval_time_ms} ms`} />
              <Metric label="Generation" value={`${result.metrics.generation_time_ms} ms`} />
              <Metric label="Host CPU (avg)" value={`${result.metrics.cpu_percent.toFixed(1)}%`} />
            </div>

            {result.answer !== null && (
              <div>
                <h2 className="text-sm font-semibold text-fg mb-1">Answer</h2>
                <p className="whitespace-pre-wrap text-fg">{result.answer}</p>
              </div>
            )}

            {result.retrieved_chunks.length > 0 && (
              <div>
                <h2 className="text-sm font-semibold text-fg mb-2">Retrieved chunks</h2>
                <ol className="space-y-2">
                  {result.retrieved_chunks.map((chunk, i) => (
                    <li key={i} className="rounded-lg border border-line bg-surface-muted p-3">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <Badge variant="outline">{TYPE_LABELS[chunk.resource_type] ?? chunk.resource_type}</Badge>
                        <span className="font-semibold tabular-nums text-fg">
                          {chunk.similarity_score.toFixed(3)}
                        </span>
                        <span className="break-all text-fg-subtle">{chunk.source_url}</span>
                      </div>
                      <details className="mt-2">
                        <summary className="cursor-pointer text-sm text-accent-text focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded">
                          Show text
                        </summary>
                        <p className="mt-2 whitespace-pre-wrap text-sm text-fg-muted">{chunk.text}</p>
                      </details>
                    </li>
                  ))}
                </ol>
              </div>
            )}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
