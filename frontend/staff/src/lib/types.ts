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

export type ResourceType = 'syllabus' | 'schedule' | 'repository' | 'historical_qa';

export interface IngestionStatus {
  resource_id: number;
  profile: string;
  status: 'PENDING' | 'RUNNING' | 'DONE' | 'FAILED';
  generation: number;
  chunk_count: number;
  /** Live count in the vector store; null if it could not be reached. */
  indexed_chunks: number | null;
  /** Built from an older snapshot than the resource's current one. */
  stale: boolean;
  /** Stored chunks no longer match the recorded count (e.g. the vector store was reset). */
  needs_reingest: boolean;
  /** A failure message, or a note about files skipped during a successful run. */
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface RagResource {
  id: number;
  course_id: number;
  resource_type: ResourceType;
  source_kind: 'url' | 'upload' | 'board';
  name: string;
  source_url: string | null;
  snapshot_revision: string | null;
  last_fetched_at: string | null;
  created_at: string;
  ingestions: IngestionStatus[];
}

export interface RagProfile {
  name: string;
  embedding_model: string;
  query_instruction: string | null;
  chunking: Record<string, { strategy: string } | null>;
  collection: string;
  resources_ingested: number;
  created_at: string;
}

export interface IngestRequest {
  profile: string;
  refetch: boolean;
  preset?: 'sliding-window' | 'type-tailored';
  embedding_model?: string;
}

/** POST /courses/{id}/rag/compare: the fixed T6 contract (instructions.md). */
export interface CompareRequest {
  question: string;
  ingestion_profile: string;
  similarity_threshold: number;
  system_prompt: string;
  generation_model: string;
}

export interface CompareChunk {
  resource_type: string;
  source_url: string;
  similarity_score: number;
  text: string;
}

export interface CompareResponse {
  matched: boolean;
  retrieved_chunks: CompareChunk[];
  answer: string | null;
  metrics: {
    embedding_time_ms: number;
    retrieval_time_ms: number;
    generation_time_ms: number;
    cpu_percent: number;
  };
}

export interface ServiceHealth {
  ok: boolean;
  models: string[];
}

export interface RagHealth {
  infinity: ServiceHealth;
  chroma: ServiceHealth;
  ollama: ServiceHealth;
  default_profile: string;
}
