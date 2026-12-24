const BASE = '/api';

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `Ошибка ${res.status}`);
  }
  return res.json();
}

export interface Me {
  id: number;
  external_ref: string;
  full_name: string;
  role: string;
  groups: string[];
  directions: string[];
  return_to_url: string | null;
}

export interface Course {
  id: number;
  slug: string | null;
  title: string;
  description: string | null;
  status: string;
}

export interface RunResult {
  stdout: string;
  stderr: string;
  timed_out: boolean;
  error_explanation: string | null;
}

// JDG-001: посылка проходит статусы created → queued → running → done
// (или cancelled/system_error) — воркер обрабатывает очередь асинхронно.
export interface Submission {
  id: number;
  status: 'created' | 'queued' | 'running' | 'done' | 'cancelled' | 'system_error';
  verdict: string | null;
  score: number | null;
  stdout: string | null;
  stderr: string | null;
  // Вывод ученика и требуемый вывод с одного и того же первого несовпавшего
  // теста — null при ACCEPTED (см. backend/app/models.py: Submission).
  actual_output: string | null;
  expected_output: string | null;
  error_explanation: string | null;
  manual_score_override: number | null;
  manual_comment: string | null;
  created_at: string;
}

export interface SnapAsset {
  id: string;
  kind: 'sprite' | 'background' | 'file';
  filename: string;
  url: string;
  content_type: string;
  size: number;
}

export interface SnapStep {
  title: string;
  content: string;
  assets?: SnapAsset[];
}

// Один тип вопроса — несколько правильных ответов (checkbox). У ученика
// `correct` всегда false (сервер стирает его перед выдачей, см. Codelab
// course_admin.build_student_tree/_strip_quiz_answers) — просто не читаем.
export interface QuizOption {
  text: string;
  correct: boolean;
}

export interface QuizQuestion {
  text: string;
  options: QuizOption[];
  kind?: 'choice' | 'short_text';
  accepted_answers?: string[];
  case_sensitive?: boolean;
  ignore_spaces?: boolean;
}

export interface QuizAttempt {
  id: number;
  item_id: number;
  score: number;
  created_at: string;
}

export interface OgeAttempt {
  id: number;
  item_id: number;
  score: number | null;
  created_at: string;
  file_original_filename: string | null;
  file_size: number | null;
  correct_answer?: string | null;
  explanation?: string | null;
}

export interface LearningItem {
  id: number;
  type: string;
  title: string;
  description: string | null;
  content: string | null;
  parent_id: number | null;
  is_required: boolean;
  weight: number;
  position: number;
  unlock_rules: Record<string, unknown>;
  problem_revision_id: number | null;
  steps: SnapStep[] | null;
  quiz_questions: QuizQuestion[] | null;
  oge_answer?: { answer: string; explanation?: string | null } | null;
  oge_max_attempts?: number | null;
  oge_allow_retry_after_success?: boolean;
  oge_show_result_immediately?: boolean;
  oge_show_correct_answer?: boolean;
  due_at: string | null;
  // Для type="project": если "turtle" — справа показывается iframe
  // редактора черепашки вместо формы ручной загрузки файла.
  embed_editor: string | null;
}

// Проект с ручной проверкой (type=project): ученик прикрепляет файлы,
// тренер комментирует/принимает/отправляет на доработку — см. README Codelab.
export interface ProjectFileComment {
  id: number;
  author_id: number;
  author_full_name: string;
  body: string;
  created_at: string;
}

export interface ProjectFile {
  id: number;
  original_filename: string;
  content_type: string;
  size: number;
  uploaded_at: string;
  comments: ProjectFileComment[];
}

export interface ProjectAttemptSummary {
  id: number;
  attempt_number: number;
  status: string;
  submitted_at: string | null;
  score: number | null;
}

export interface ProjectSubmission {
  id: number;
  learning_item_id: number;
  attempt_number: number;
  status: 'draft' | 'submitted' | 'needs_revision' | 'accepted';
  submitted_at: string | null;
  reviewed_at: string | null;
  score: number | null;
  review_comment: string | null;
  due_at: string | null;
  is_overdue: boolean;
  files: ProjectFile[];
  history: ProjectAttemptSummary[];
}

export interface LearningItemTree extends LearningItem {
  children: LearningItemTree[];
  unlocked: boolean;
  completed: boolean;
  turtle_draft_aliases?: number[];
  is_lean?: boolean;
}

export interface UploadResult {
  url: string;
  content_type: string;
  size: number;
}

// STU-001: главная страница ученика.
export interface NextItem {
  id: number;
  title: string;
}

export interface DashboardCourse {
  course_id: number;
  title: string;
  percent: number;
  completed_items: number;
  total_items: number;
  deadline: string | null;
  next_item: NextItem | null;
  last_item_id: number | null;
}

export interface RecentResult {
  submission_id: number;
  task_title: string;
  verdict: string | null;
  score: number | null;
  created_at: string;
}

export interface Dashboard {
  courses: DashboardCourse[];
  recent_results: RecentResult[];
}

// NTF-001/003
export interface Notification {
  id: number;
  type: string;
  title: string;
  body: string | null;
  is_read: boolean;
  created_at: string;
}

export interface NotificationPreference {
  type: string;
  enabled: boolean;
  mandatory: boolean;
}

// STU-003: условие задачи для ученика — без reference_solution и скрытых тестов.
export interface ProblemTest {
  input: string;
  expected: string;
  is_hidden: boolean;
  group: string;
  weight: number;
}

export interface ProblemForStudent {
  id: number;
  title: string;
  statement: string;
  input_format: string | null;
  output_format: string | null;
  constraints: string | null;
  time_limit_ms: number;
  memory_limit_mb: number;
  language: string;
  allowed_libraries: string[];
  visible_tests: ProblemTest[];
  hints: string[];
  template_code: string | null;
  draft_code: string | null;
  // Момент последнего серверного сохранения черновика — используется для
  // сравнения с локальной резервной копией (см. utils/draftStorage.ts),
  // чтобы не перезаписать более свежие несохранённые правки.
  draft_updated_at: string | null;
}

export const api = {
  me: (signal?: AbortSignal) => request<Me>('/auth/me', { signal }),
  courses: () => request<Course[]>('/courses'),
  dashboard: () => request<Dashboard>('/me/dashboard'),
  getTree: (courseId: number, lean = false, signal?: AbortSignal) => request<LearningItemTree[]>(`/courses/${courseId}/tree${lean ? "?lean=true" : ""}`, { signal }),
  getStudentItem: (courseId: number, itemId: number, signal?: AbortSignal) => request<LearningItemTree>(`/courses/${courseId}/items/${itemId}/student`, { signal }),
  // Этап 5 (ТЗ) — «Предпросмотр как ученик»: черновик курса в student-форме,
  // проверка ответов ничего не сохраняет (см. backend/app/services/course_admin.py).
  getPreviewTree: (courseId: number, signal?: AbortSignal) => request<LearningItemTree[]>(`/courses/${courseId}/preview-tree`, { signal }),
  previewCheckOge: (courseId: number, itemId: number, answer: string) =>
    request<{ is_correct: boolean }>(`/courses/${courseId}/oge/${itemId}/preview-check`, {
      method: 'POST', body: JSON.stringify({ answer }),
    }),
  previewCheckQuiz: (courseId: number, itemId: number, answers: unknown[]) =>
    request<{ score: number }>(`/courses/${courseId}/quiz/${itemId}/preview-check`, {
      method: 'POST', body: JSON.stringify({ answers }),
    }),
  setLastPosition: (courseId: number, itemId: number) =>
    request(`/courses/${courseId}/last-position`, { method: 'PUT', body: JSON.stringify({ item_id: itemId }) }),
  completeItem: (courseId: number, itemId: number) =>
    request(`/courses/${courseId}/items/${itemId}/complete`, { method: 'PUT' }),
  getStepChecks: (courseId: number, itemId: number) =>
    request<{ checks: boolean[] }>(`/courses/${courseId}/items/${itemId}/step-checks`),
  updateStepCheck: (courseId: number, itemId: number, stepIndex: number, checked: boolean) =>
    request<{ checks: boolean[] }>(`/courses/${courseId}/items/${itemId}/step-checks`, {
      method: 'PUT', body: JSON.stringify({ step_index: stepIndex, checked }),
    }),
  getItem: (id: number) => request<LearningItem>(`/courses/items/${id}`),
  updateItem: (id: number, patch: Partial<Pick<LearningItem, 'title' | 'content' | 'description'>> & { oge_answer?: string }) =>
    request<LearningItem>(`/courses/items/${id}`, { method: 'PUT', body: JSON.stringify(patch) }),
  mySubmissions: (problemRevisionId: number) =>
    request<Submission[]>(`/submissions?problem_revision_id=${problemRevisionId}`),
  getProblem: (problemRevisionId: number) => request<ProblemForStudent>(`/courses/problems/${problemRevisionId}`),
  // IDE-002: автосохранение кода без прогона/отправки — фронт шлёт это с
  // debounce по мере набора (CoursePage), не только попутно с run()/submit().
  saveDraft: (problem_revision_id: number, code: string) =>
    request<{ updated_at: string }>('/submissions/draft', {
      method: 'PUT',
      body: JSON.stringify({ problem_revision_id, code }),
    }),
  submitQuizAttempt: (itemId: number, answers: unknown[]) =>
    request<QuizAttempt>(`/courses/quizzes/${itemId}/attempts`, { method: 'POST', body: JSON.stringify({ answers }) }),
  myQuizAttempts: (itemId: number) => request<QuizAttempt[]>(`/courses/quizzes/${itemId}/attempts`),
  submitOgeAttempt: async (itemId: number, answer: string, file?: File | null): Promise<OgeAttempt> => {
    const form = new FormData();
    form.append('answer', answer);
    if (file) form.append('file', file);
    const res = await fetch(`${BASE}/courses/oge/${itemId}/attempts`, { method: 'POST', credentials: 'include', body: form });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `Ошибка ${res.status}`);
    }
    return res.json();
  },
  myOgeAttempts: (itemId: number) => request<OgeAttempt[]>(`/courses/oge/${itemId}/attempts`),
  submitEgeAttempt: async (itemId: number, answer: string): Promise<OgeAttempt> => {
    const form = new FormData(); form.append('answer', answer);
    const res = await fetch(`${BASE}/courses/ege/${itemId}/attempts`, { method: 'POST', credentials: 'include', body: form });
    if (!res.ok) { const body = await res.json().catch(() => ({})); throw new Error(body.detail || `Ошибка ${res.status}`); }
    return res.json();
  },
  myEgeAttempts: (itemId: number) => request<OgeAttempt[]>(`/courses/ege/${itemId}/attempts`),
  ogeAttemptFileUrl: (attemptId: number) => `${BASE}/courses/oge/attempts/${attemptId}/file`,
  upload: async (file: File): Promise<UploadResult> => {
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${BASE}/uploads`, { method: 'POST', credentials: 'include', body: form });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `Ошибка ${res.status}`);
    }
    return res.json();
  },
  run: (problem_revision_id: number, code: string, stdin: string) =>
    request<RunResult>('/submissions/run', {
      method: 'POST',
      body: JSON.stringify({ problem_revision_id, code, stdin }),
    }),
  submit: (problem_revision_id: number, code: string) =>
    request<Submission>('/submissions', {
      method: 'POST',
      body: JSON.stringify({ problem_revision_id, code }),
    }),
  getSubmission: (id: number) => request<Submission>(`/submissions/${id}`),

  getProjectSubmission: (itemId: number) => request<ProjectSubmission>(`/projects/items/${itemId}/submission`),
  uploadProjectFile: async (itemId: number, file: File): Promise<ProjectFile> => {
    const form = new FormData();
    form.append('file', file);
    const res = await fetch(`${BASE}/projects/items/${itemId}/files`, { method: 'POST', credentials: 'include', body: form });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `Ошибка ${res.status}`);
    }
    return res.json();
  },
  deleteProjectFile: (fileId: number) => request(`/projects/files/${fileId}`, { method: 'DELETE' }),
  submitProjectSubmission: (submissionId: number) =>
    request<ProjectSubmission>(`/projects/submissions/${submissionId}/submit`, { method: 'POST' }),
  projectFileDownloadUrl: (fileId: number) => `${BASE}/projects/files/${fileId}/download`,

  notifications: (offset = 0) =>
    request<Notification[]>(`/me/notifications?offset=${offset}`),
  unreadCount: () => request<{ count: number }>('/me/notifications/unread-count'),
  markNotificationRead: (id: number) => request(`/me/notifications/${id}/read`, { method: 'PUT' }),
  notificationPreferences: () => request<NotificationPreference[]>('/me/notification-preferences'),
  updateNotificationPreference: (type: string, enabled: boolean) =>
    request(`/me/notification-preferences/${type}`, { method: 'PUT', body: JSON.stringify({ enabled }) }),
};
