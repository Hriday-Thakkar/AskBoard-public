import { Link } from 'react-router-dom';
import { BookOpen, ExternalLink, MessageSquare, Sparkles } from 'lucide-react';
import type { Citation, Post } from '../lib/types';
import { Badge } from './ui/badge';

/** Only http(s) URLs ever become an href; anything else is shown as text. */
function isHttpUrl(url: string | null): url is string {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

export function AiBadge() {
  return (
    <Badge variant="warning" className="gap-1">
      <Sparkles size={12} aria-hidden="true" /> AI-generated
    </Badge>
  );
}

/** The honesty note under an AI answer: unreviewed until staff verify it. */
export function AiReviewNote({ post }: { post: Post }) {
  if (post.is_accepted) return null;
  return (
    <p className="text-xs text-warning-text mt-3">
      AI-generated from course materials, not reviewed by course staff yet. Check the sources below.
    </p>
  );
}

function CitationItem({ citation }: { citation: Citation }) {
  const Icon = citation.kind === 'thread' ? MessageSquare : BookOpen;
  const linkClass =
    'inline-flex items-center gap-1 text-accent-text underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded';

  let content: React.ReactNode = <span className="text-fg-muted">{citation.label}</span>;
  if (citation.kind === 'thread' && citation.thread_id != null) {
    content = (
      <Link to={`/questions/${citation.thread_id}`} className={linkClass}>
        {citation.label}
      </Link>
    );
  } else if (citation.clickable && isHttpUrl(citation.url)) {
    content = (
      <a href={citation.url} target="_blank" rel="noopener noreferrer" className={linkClass}>
        {citation.label}
        <ExternalLink size={12} aria-hidden="true" />
        <span className="sr-only">(opens in a new tab)</span>
      </a>
    );
  }

  return (
    <li className="flex items-start gap-2 text-sm">
      <Icon size={14} className="mt-0.5 shrink-0 text-fg-subtle" aria-hidden="true" />
      {content}
    </li>
  );
}

export function CitationList({ citations }: { citations: Citation[] | null | undefined }) {
  if (!citations || citations.length === 0) return null;
  return (
    <div className="mt-4 rounded-lg border border-line bg-surface-muted px-4 py-3">
      <p className="text-xs font-semibold uppercase tracking-wide text-fg-subtle mb-2">
        Sources retrieved for this answer
      </p>
      <ul className="space-y-1.5">
        {citations.map((citation, i) => (
          <CitationItem key={`${citation.kind}-${citation.url ?? citation.thread_id}-${i}`} citation={citation} />
        ))}
      </ul>
    </div>
  );
}
