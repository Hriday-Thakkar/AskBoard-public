export interface MyCourse {
  id: number;
  name: string;
  semester: string;
  role: 'STUDENT' | 'STAFF';
}

export interface Category {
  id: number;
  course_id: number;
  name: string;
  description: string;
  created_at: string;
}

export interface AuthorSummary {
  id: string;
  display_name: string;
}

export interface QuestionSummary {
  id: number;
  course_id: number;
  title: string;
  status: 'OPEN' | 'CLOSED';
  author: AuthorSummary;
  categories: Category[];
  post_count: number;
  has_accepted_answer: boolean;
  created_at: string;
  updated_at: string;
}

/** A source retrieved for an AI answer (docs/design-rag.md section 6.3). */
export interface Citation {
  kind: 'text_fragment' | 'line_range' | 'page' | 'thread';
  label: string;
  /** Absolute http(s) URL, or null for thread citations and uploads with no real URL. */
  url: string | null;
  /** Set for `thread` citations: link to that thread inside this app. */
  thread_id: number | null;
  resource_type: string;
  score: number;
  clickable: boolean;
}

export interface AiMetadata {
  model: string;
  profile: string;
  threshold: number;
  top_score: number | null;
}

export type AiAnswerStatus = 'NONE' | 'PENDING' | 'POSTED' | 'SKIPPED' | 'FAILED';

export interface Post {
  id: number;
  question_id: number;
  author: AuthorSummary;
  author_role: 'STUDENT' | 'STAFF' | 'AI';
  kind: 'ANSWER' | 'FOLLOWUP';
  body: string;
  is_accepted: boolean;
  accepted_by: AuthorSummary | null;
  accepted_at: string | null;
  created_at: string;
  /** AI posts only. */
  citations?: Citation[] | null;
  ai_metadata?: AiMetadata | null;
}

export interface QuestionDetail {
  id: number;
  course_id: number;
  title: string;
  body: string;
  status: 'OPEN' | 'CLOSED';
  author: AuthorSummary;
  categories: Category[];
  posts: Post[];
  closed_by: AuthorSummary | null;
  closed_at: string | null;
  created_at: string;
  updated_at: string;
  ai_answer_status: AiAnswerStatus;
}
