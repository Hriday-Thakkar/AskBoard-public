import { useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ArrowLeft, CheckCircle2, Loader2, Lock } from 'lucide-react';
import { api } from '../lib/api';
import { useCourse } from '../lib/CourseContext';
import type { QuestionDetail } from '../lib/types';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Textarea } from '../components/ui/textarea';
import { Badge } from '../components/ui/badge';
import { AiBadge, AiReviewNote, CitationList } from '../components/AiAnswer';

// While the auto-responder works on a new question, re-fetch the thread every
// few seconds; stop after two minutes (a late answer shows on the next load).
const POLL_INTERVAL_MS = 3000;
const POLL_LIMIT_MS = 120_000;

export default function QuestionDetailPage() {
  const { courseId } = useCourse();
  const { questionId } = useParams();
  const [question, setQuestion] = useState<QuestionDetail | null>(null);
  const [kind, setKind] = useState<'ANSWER' | 'FOLLOWUP'>('FOLLOWUP');
  const [body, setBody] = useState('');
  const [error, setError] = useState('');
  const [posting, setPosting] = useState(false);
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
    if (!pending) return;
    pollStarted.current ??= Date.now();
    if (Date.now() - pollStarted.current > POLL_LIMIT_MS) return;
    const timer = window.setTimeout(() => void load().catch(() => undefined), POLL_INTERVAL_MS);
    return () => window.clearTimeout(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pending, question]);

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

  if (!question) return <p className="p-8 text-fg-subtle">Loading…</p>;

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
            <Badge variant={question.status === 'OPEN' ? 'success' : 'outline'}>
              {question.status}
            </Badge>
          </div>
          <p className="text-fg-subtle text-sm mt-1">
            Asked by {question.author.display_name}
          </p>
          <p className="text-fg mt-4 whitespace-pre-wrap">{question.body}</p>
          <div className="flex gap-1.5 mt-4 flex-wrap">
            {question.categories.map((c) => (
              <Badge key={c.id}>{c.name}</Badge>
            ))}
          </div>
        </CardContent>
      </Card>

      {pending && (
        <p className="flex items-center gap-2 text-fg-subtle text-sm" role="status">
          <Loader2 size={14} className="animate-spin" aria-hidden="true" /> Checking course materials for an answer…
        </p>
      )}

      <div className="space-y-3">
        {question.posts.map((post) => (
          <Card
            key={post.id}
            className={post.is_accepted ? 'border-success' : post.author_role === 'AI' ? 'border-warning-text/40' : ''}
          >
            <CardContent className="pt-6">
              <div className="flex items-center justify-between gap-3 mb-2">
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
                {post.is_accepted && (
                  <span className="flex items-center gap-1 text-success-text text-sm">
                    <CheckCircle2 size={16} /> Verified by staff
                  </span>
                )}
              </div>
              <p className="text-fg whitespace-pre-wrap">{post.body}</p>
              {post.author_role === 'AI' && (
                <>
                  <CitationList citations={post.citations} />
                  <AiReviewNote post={post} />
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
                  onClick={() => setKind('FOLLOWUP')}
                  className={`rounded-lg px-3 py-1.5 text-sm border ${
                    kind === 'FOLLOWUP'
                      ? 'bg-accent border-accent text-accent-fg'
                      : 'border-line-input text-fg-muted'
                  }`}
                >
                  Follow-up
                </button>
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
              </div>
              <Textarea
                placeholder={kind === 'ANSWER' ? 'Write an answer…' : 'Add a follow-up…'}
                value={body}
                onChange={(e) => setBody(e.target.value)}
                rows={4}
                required
              />
              {error && <p className="text-danger-text text-sm">{error}</p>}
              <Button type="submit" disabled={posting}>
                {posting ? 'Posting…' : 'Post'}
              </Button>
            </form>
          </CardContent>
        </Card>
      ) : (
        <p className="flex items-center gap-2 text-fg-subtle text-sm">
          <Lock size={14} /> This thread was closed by course staff and no longer accepts new posts.
        </p>
      )}
    </div>
  );
}
