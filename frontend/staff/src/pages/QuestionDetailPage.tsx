import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, Lock, LockOpen, RefreshCw, ShieldCheck } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { AiAnswerStatus, QuestionDetail } from '../lib/types';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Textarea } from '../components/ui/textarea';
import { Badge } from '../components/ui/badge';
import { AiBadge, AiReviewNote, CitationList } from '../components/AiAnswer';

const POLL_INTERVAL_MS = 3000;
const POLL_LIMIT_MS = 120_000;

// What the auto-responder did with this thread (docs/design-rag.md 5.5).
const AI_STATUS_CHIPS: Partial<Record<AiAnswerStatus, { label: string; variant: 'outline' | 'warning' | 'danger' }>> = {
  PENDING: { label: 'AI checking…', variant: 'outline' },
  SKIPPED: { label: 'AI: no confident match', variant: 'warning' },
  FAILED: { label: 'AI: error', variant: 'danger' },
};

export default function QuestionDetailPage() {
  const { courseId } = useCourse();
  const { questionId } = useParams();
  const [question, setQuestion] = useState<QuestionDetail | null>(null);
  const [kind, setKind] = useState<'ANSWER' | 'FOLLOWUP'>('ANSWER');
  const [body, setBody] = useState('');
  const [error, setError] = useState('');
  const [posting, setPosting] = useState(false);
  const [busy, setBusy] = useState(false);
  const pollStarted = useRef<number | null>(null);

  async function load() {
    if (!courseId) return;
    const data = await api.get<QuestionDetail>(`/courses/${courseId}/questions/${questionId}`);
    setQuestion(data);
  }

  useEffect(() => {
    pollStarted.current = null;
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId, questionId]);

  const pending = question?.ai_answer_status === 'PENDING';
  useEffect(() => {
    if (!pending) {
      pollStarted.current = null;
      return;
    }
    pollStarted.current ??= Date.now();
    if (Date.now() - pollStarted.current > POLL_LIMIT_MS) return;
    const timer = window.setTimeout(() => void load().catch(() => undefined), POLL_INTERVAL_MS);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending, question]);

  async function retryAiAnswer() {
    if (!courseId) return;
    setBusy(true);
    setError('');
    try {
      const updated = await api.post<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/ai-answer`
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to request an AI answer');
    } finally {
      setBusy(false);
    }
  }

  async function handlePost(e: React.FormEvent) {
    e.preventDefault();
    if (!courseId) return;
    setPosting(true);
    setError('');
    try {
      const updated = await api.post<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/posts`,
        { kind, body }
      );
      setQuestion(updated);
      setBody('');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to post');
    } finally {
      setPosting(false);
    }
  }

  async function toggleAccepted(postId: number, next: boolean) {
    if (!courseId) return;
    setBusy(true);
    try {
      const updated = await api.patch<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/posts/${postId}/accept`,
        { is_accepted: next }
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update');
    } finally {
      setBusy(false);
    }
  }

  async function toggleThreadOpen() {
    if (!courseId || !question) return;
    setBusy(true);
    try {
      const action = question.status === 'OPEN' ? 'close' : 'reopen';
      const updated = await api.post<QuestionDetail>(
        `/courses/${courseId}/questions/${questionId}/${action}`
      );
      setQuestion(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update thread status');
    } finally {
      setBusy(false);
    }
  }

  if (!question) return <p className="p-8 text-fg-subtle">Loading…</p>;

  const aiChip = AI_STATUS_CHIPS[question.ai_answer_status];
  const canRetryAi =
    question.status === 'OPEN' &&
    question.ai_answer_status !== 'PENDING' &&
    !question.posts.some((p) => p.author_role === 'AI');

  return (
    <div className="p-8 max-w-2xl mx-auto space-y-6">
      <Link
        to="/questions"
        className="inline-flex items-center gap-1.5 text-sm text-fg-subtle hover:text-fg"
      >
        <ArrowLeft size={16} /> Back to Questions
      </Link>
      <Card>
        <CardContent className="pt-6">
          <div className="flex items-start justify-between gap-4">
            <h2 className="text-xl font-bold text-fg">{question.title}</h2>
            <div className="flex items-center gap-2 flex-wrap justify-end">
              {aiChip && <Badge variant={aiChip.variant}>{aiChip.label}</Badge>}
              <Badge variant={question.status === 'OPEN' ? 'success' : 'outline'}>
                {question.status}
              </Badge>
              {canRetryAi && (
                <Button size="sm" variant="outline" disabled={busy} onClick={retryAiAnswer}>
                  <span className="flex items-center gap-1.5">
                    <RefreshCw size={14} /> Retry AI answer
                  </span>
                </Button>
              )}
              <Button size="sm" variant="outline" disabled={busy} onClick={toggleThreadOpen}>
                {question.status === 'OPEN' ? (
                  <span className="flex items-center gap-1.5">
                    <Lock size={14} /> Close thread
                  </span>
                ) : (
                  <span className="flex items-center gap-1.5">
                    <LockOpen size={14} /> Reopen
                  </span>
                )}
              </Button>
            </div>
          </div>
          <p className="text-fg-subtle text-sm mt-1">Asked by {question.author.display_name}</p>
          <p className="text-fg mt-4 whitespace-pre-wrap">{question.body}</p>
          <div className="flex gap-1.5 mt-4 flex-wrap">
            {question.categories.map((c) => (
              <Badge key={c.id}>{c.name}</Badge>
            ))}
          </div>
        </CardContent>
      </Card>

      {error && <p className="text-danger-text text-sm">{error}</p>}

      <div className="space-y-3">
        {question.posts.map((post) => (
          <Card
            key={post.id}
            className={post.is_accepted ? 'border-success' : post.author_role === 'AI' ? 'border-warning-text/40' : ''}
          >
            <CardContent className="pt-6">
              <div className="flex items-center justify-between gap-3 mb-2 flex-wrap">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-semibold text-fg">{post.author.display_name}</span>
                  {post.author_role === 'AI' ? (
                    <AiBadge />
                  ) : (
                    <Badge variant={post.author_role === 'STAFF' ? 'default' : 'outline'}>
                      {post.author_role === 'STAFF' ? 'Course Staff' : 'Student'}
                    </Badge>
                  )}
                  <Badge variant="outline">{post.kind === 'ANSWER' ? 'Answer' : 'Follow-up'}</Badge>
                </div>
                {post.kind === 'ANSWER' && (
                  <Button
                    size="sm"
                    variant={post.is_accepted ? 'default' : 'outline'}
                    disabled={busy}
                    onClick={() => toggleAccepted(post.id, !post.is_accepted)}
                  >
                    <span className="flex items-center gap-1.5">
                      {post.is_accepted ? <CheckCircle2 size={14} /> : <ShieldCheck size={14} />}
                      {post.is_accepted ? 'Verified' : 'Mark verified'}
                    </span>
                  </Button>
                )}
              </div>
              <p className="text-fg whitespace-pre-wrap">{post.body}</p>
              {post.author_role === 'AI' && (
                <>
                  <CitationList citations={post.citations} />
                  <AiReviewNote post={post} />
                  {post.ai_metadata && (
                    <p className="text-xs text-fg-subtle mt-2">
                      {post.ai_metadata.model} · profile {post.ai_metadata.profile} · best match{' '}
                      {post.ai_metadata.top_score?.toFixed(2) ?? '–'} (threshold {post.ai_metadata.threshold})
                    </p>
                  )}
                </>
              )}
            </CardContent>
          </Card>
        ))}
      </div>

      {question.status === 'OPEN' ? (
        <Card>
          <CardContent className="pt-6">
            <form onSubmit={handlePost} className="space-y-3">
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => setKind('ANSWER')}
                  className={`rounded-lg px-3 py-1.5 text-sm border ${
                    kind === 'ANSWER'
                      ? 'bg-accent border-accent text-accent-fg'
                      : 'border-line-input text-fg-muted'
                  }`}
                >
                  Answer
                </button>
                <button
                  type="button"
                  onClick={() => setKind('FOLLOWUP')}
                  className={`rounded-lg px-3 py-1.5 text-sm border ${
                    kind === 'FOLLOWUP'
                      ? 'bg-accent border-accent text-accent-fg'
                      : 'border-line-input text-fg-muted'
                  }`}
                >
                  Follow-up
                </button>
              </div>
              <Textarea
                placeholder={kind === 'ANSWER' ? 'Write an answer…' : 'Add a follow-up…'}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={4}
                required
              />
              <Button type="submit" disabled={posting}>
                {posting ? 'Posting…' : 'Post'}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : (
        <p className="flex items-center gap-2 text-fg-subtle text-sm">
          <Lock size={14} /> This thread is closed. Reopen it above to add more posts.
        </p>
      )}
    </div>
  );
}
