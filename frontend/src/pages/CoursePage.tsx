import { AttachFile, CheckCircle, CloseFullscreen, ContentCopy, ExpandLess, ExpandMore, FolderOutlined, Lock, OpenInFull, RadioButtonUnchecked } from '@mui/icons-material';
import {
  Alert, Box, Button, Checkbox, Chip, Container, Divider, Drawer, FormControlLabel,
  FormGroup, IconButton, LinearProgress, List, ListItem, ListItemButton, ListItemIcon, ListItemText, Paper, Stack, TextField, Tooltip, Typography,
} from '@mui/material';
import { SyntheticEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { api, LearningItemTree, OgeAttempt, ProblemForStudent, ProjectSubmission, QuizAttempt, RunResult, Submission, SnapAsset } from '../api';
import CodeEditor from '../components/CodeEditor';
import Layout from '../components/Layout';
import { FONT_CODE } from '../theme';
import {
  clearLocalDraft, readLocalDraft, clearLocalOgeAnswer, readLocalOgeAnswer, resolveInitialCode, writeLocalDraft, writeLocalOgeAnswer,
} from '../utils/draftStorage';
import { quizOptionIndices, quizReferencesOptionPosition } from '../utils/quizOptionOrder';
import { renderContentHtml } from '../utils/renderContent';
import InteractiveLecture, { isInteractiveLecture, parseInteractiveLecture } from '../components/InteractiveLecture';
import VisualLecture, { isVisualLecture } from '../components/VisualLecture';

const DRAFT_SAVE_DEBOUNCE_MS = 1200;
const COURSE_LOAD_TIMEOUT_MS = 30_000;

type SaveStatus = 'idle' | 'unsaved' | 'saving' | 'saved' | 'error';

const SAVE_STATUS_LABEL: Record<SaveStatus, string> = {
  idle: '',
  unsaved: 'Есть несохранённые изменения…',
  saving: 'Сохранение…',
  saved: 'Черновик сохранён',
  error: 'Не удалось сохранить черновик — проверьте соединение',
};

// Не запускаем новый запрос, пока предыдущий ещё не завершился: при
// медленном backend setInterval иначе накапливает запросы статуса и
// исчерпывает пул соединений PostgreSQL.
const POLL_INTERVAL_MS = 1500;
const TERMINAL_STATUSES = new Set(['done', 'cancelled', 'system_error']);
const DRAWER_WIDTH = 300;

const TYPE_LABEL: Record<string, string> = {
  theory: 'Теория', video: 'Видео', file: 'Файл', link: 'Ссылка',
  quiz: 'Тест', task: 'Задача', manual: 'Ручное задание', checkpoint: 'Контрольная точка',
  oge_task: 'Задание ОГЭ',
  ege_task: 'Задание ЕГЭ',
  snap_task: 'Задание Snap!', gdevelop_task: 'Задание GDevelop', turtle_task: 'Задание Черепашка', project: 'Проект',
};

// Материалы без собственного действия завершения (в отличие от theory,
// у которой уже есть "Дальше") — должны получить кнопку "Отметить
// изученным", иначе индикатор в дереве для них никогда не загорится
// (backend/app/services/course_admin.py::mark_content_item_completed
// обрабатывает их тип, но раньше фронт никогда не звал этот эндпоинт).
const MATERIAL_COMPLETE_TYPES = new Set(['video', 'file', 'link', 'manual', 'checkpoint']);

const PROJECT_STATUS_LABEL: Record<string, string> = {
  draft: 'Черновик — не отправлено', submitted: 'Отправлено, ждёт проверки',
  needs_revision: 'На доработке', accepted: 'Принято',
};

const PROJECT_STATUS_COLOR: Record<string, 'default' | 'info' | 'warning' | 'success'> = {
  draft: 'default', submitted: 'info', needs_revision: 'warning', accepted: 'success',
};

function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString('ru-RU');
}

const RESULT_PRE_SX = {
  fontFamily: FONT_CODE, fontSize: '0.8125rem', bgcolor: 'background.paper',
  border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5, whiteSpace: 'pre-wrap' as const,
};

// Условие задачи нельзя выделить/скопировать обычным способом (ПКМ,
// Ctrl+C) — методист просил не давать ученикам вставлять условие в
// сторонние инструменты (п.14.10.2026). Это лёгкий сдерживающий барьер, не
// защита: тот, кто откроет DevTools или посмотрит исходный код страницы,
// текст всё равно получит — целенаправленно не усложняем этим IDE-редактор
// кода и поле stdin, их копировать можно как обычно.
const NO_COPY_SX = {
  userSelect: 'none' as const,
  WebkitUserSelect: 'none' as const,
};
function blockCopy(e: SyntheticEvent) {
  e.preventDefault();
}

/** Вывод ученика/требуемый вывод с одного и того же первого несовпавшего
 * теста + сырая трассировка + готовое объяснение ошибки на русском (не
 * заменяет трассировку, а дополняет, см. backend/app/services/error_explain.py).
 * Ничего не рендерит, если посылке нечего показать (например, Accepted). */
function SubmissionResultDetails({ s }: { s: Submission }) {
  const hasDiff = s.actual_output != null || s.expected_output != null;
  if (!hasDiff && !s.stderr && !s.error_explanation) return null;
  return (
    <Box sx={{ mt: 1 }}>
      {hasDiff && (
        <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1.5} sx={{ mb: 1.5 }}>
          <Box sx={{ flex: 1 }}>
            <Typography variant="caption" color="text.secondary">Ваш вывод</Typography>
            <Box component="pre" sx={RESULT_PRE_SX}>{s.actual_output ?? s.stdout}</Box>
          </Box>
          <Box sx={{ flex: 1 }}>
            <Typography variant="caption" color="text.secondary">Должно быть</Typography>
            <Box component="pre" sx={RESULT_PRE_SX}>{s.expected_output}</Box>
          </Box>
        </Stack>
      )}
      {s.stderr && (
        <Box component="pre" sx={{ ...RESULT_PRE_SX, mb: s.error_explanation ? 1 : 0 }}>{s.stderr}</Box>
      )}
      {s.error_explanation && <Alert severity="info">{s.error_explanation}</Alert>}
    </Box>
  );
}

/** Ученик прикрепляет файлы к проекту (произвольный код и т.п.), отправляет
 * на проверку тренеру; "на доработку" не редактирует старую попытку — донос
 * нового файла заводит следующую (см. app/services/project_admin.py в
 * Codelab), поэтому после каждой загрузки состояние перечитывается целиком. */
function ProjectView({ item, editorUrl, editorTitle, editorOrigin, snapBridge }: {
  item: LearningItemTree;
  editorUrl?: string;
  editorTitle?: string;
  editorOrigin?: string;
  snapBridge?: boolean;
}) {
  const [submission, setSubmission] = useState<ProjectSubmission | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const editorRef = useRef<HTMLIFrameElement | null>(null);

  const load = async () => {
    try {
      setSubmission(await api.getProjectSubmission(item.id));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setError('');
    setSubmission(null);
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [item.id]);

  // Snap передаёт XML после нажатия «Сдать проект». Принимаем только
  // сообщение от доверенного origin и для текущего задания.
  useEffect(() => {
    if (!editorOrigin) return;
    const onMessage = async (event: MessageEvent) => {
      if (event.origin !== editorOrigin) return;
      const data = event.data as { type?: string; selector?: string; taskId?: number; xml?: string; response?: string } | null;
      const isSnapApiResponse = snapBridge && data?.selector === 'getProjectXML' && event.source === editorRef.current?.contentWindow;
      const isSubmitMessage = data?.type === 'codelab-snap-submit' && data.taskId === item.id && typeof data.xml === 'string';
      if (!data || (!isSnapApiResponse && !isSubmitMessage)) return;
      const source = event.source as Window | null;
      const reply = (ok: boolean, message: string) => {
        source?.postMessage({ type: 'codelab-snap-submit-result', taskId: item.id, ok, message }, editorOrigin);
      };
      const xml = isSnapApiResponse ? data.response : data.xml;
      if (typeof xml !== 'string' || !xml.trim()) { reply(false, 'Пустой проект — нечего сдавать.'); return; }
      setUploading(true);
      setError('');
      try {
        await api.uploadProjectFile(item.id, new File([xml], `snap_project_${item.id}.xml`, { type: 'application/xml' }));
        const fresh = await api.getProjectSubmission(item.id);
        setSubmission(await api.submitProjectSubmission(fresh.id));
        reply(true, 'Проект Snap отправлен на проверку тренеру.');
      } catch (e: any) {
        setError(e.message);
        reply(false, e.message || 'Не удалось отправить проект.');
      } finally { setUploading(false); }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [editorOrigin, item.id, snapBridge]);

  const requestSnapSubmission = () => {
    if (!editorOrigin || !editorRef.current?.contentWindow || uploading) return;
    setError('');
    editorRef.current.contentWindow.postMessage({ selector: 'getProjectXML', params: [] }, editorOrigin);
  };

  const onFilesSelected = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    setUploading(true);
    setError('');
    try {
      for (const file of Array.from(files)) {
        await api.uploadProjectFile(item.id, file);
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      // Перечитываем состояние сервера даже при ошибке посередине —
      // файлы, которые успели загрузиться до отказавшего, должны появиться
      // в списке, а не выглядеть как "ничего не загрузилось".
      await load();
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const removeFile = async (fileId: number) => {
    setError('');
    try {
      await api.deleteProjectFile(fileId);
      load();
    } catch (e: any) {
      setError(e.message);
    }
  };

  const submitNow = async () => {
    if (!submission) return;
    setError('');
    try {
      setSubmission(await api.submitProjectSubmission(submission.id));
    } catch (e: any) {
      setError(e.message);
    }
  };

  if (loading) {
    return <Typography color="text.secondary">Загрузка файлов…</Typography>;
  }
  if (!submission) {
    return (
      <Box>
        <Typography variant="h2" sx={{ mb: 2 }}>{item.title}</Typography>
        {error && <Alert severity="error">{error}</Alert>}
      </Box>
    );
  }

  const canAttach = submission.status === 'draft' || submission.status === 'needs_revision';
  const canDelete = submission.status === 'draft';
  const canSubmit = submission.status === 'draft' && submission.files.length > 0;

  return (
    <Box>
      <Typography variant="h2" sx={{ mb: 1 }}>{item.title}</Typography>
      {(item.content || item.description) && (
        <Box className="preview" sx={{ mb: 2 }} dangerouslySetInnerHTML={{ __html: renderContentHtml(item.content || item.description || '') }} />
      )}

      <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" sx={{ mb: 2, rowGap: 1 }}>
        <Chip size="small" color={PROJECT_STATUS_COLOR[submission.status]} label={PROJECT_STATUS_LABEL[submission.status] || submission.status} />
        {submission.due_at && (
          <Chip
            size="small"
            color={submission.is_overdue ? 'error' : 'default'}
            label={`Срок сдачи: ${formatDateTime(submission.due_at)}${submission.is_overdue ? ' — просрочено' : ''}`}
          />
        )}
        {submission.attempt_number > 1 && <Chip size="small" label={`Попытка ${submission.attempt_number}`} />}
      </Stack>

      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}

      {submission.status === 'needs_revision' && (
        <Alert severity="warning" sx={{ mb: 2 }}>
          Тренер вернул работу на доработку. Прикрепите исправленный файл — это создаст новую попытку.
        </Alert>
      )}

      {editorUrl && (
        <Box sx={{ height: 'min(62vh, 720px)', minHeight: 420, mb: 3, border: '1px solid', borderColor: 'divider', borderRadius: 2, overflow: 'hidden' }}>
          <iframe
            ref={editorRef}
            src={editorUrl}
            title={editorTitle || 'Редактор проекта'}
            style={{ width: '100%', height: '100%', border: 'none', display: 'block' }}
          />
        </Box>
      )}

      {snapBridge && (
        <Button variant="contained" color="success" onClick={requestSnapSubmission} disabled={uploading} sx={{ mb: 2 }}>
          {uploading ? 'Отправляем проект…' : 'Сдать проект из Snap'}
        </Button>
      )}

      <Typography variant="h3" sx={{ mb: 1 }}>Файлы</Typography>
      <Stack spacing={1} sx={{ mb: 2 }}>
        {submission.files.map((f) => (
          <Box key={f.id} sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5 }}>
            <Stack direction="row" justifyContent="space-between" alignItems="center" flexWrap="wrap">
              <Box>
                <Typography variant="body2">{f.original_filename}</Typography>
                <Typography variant="caption" color="text.secondary">
                  {(f.size / 1024).toFixed(1)} КБ · {formatDateTime(f.uploaded_at)}
                </Typography>
              </Box>
              <Stack direction="row" spacing={1}>
                <Button size="small" href={api.projectFileDownloadUrl(f.id)} target="_blank" rel="noopener">Скачать</Button>
                {canDelete && <Button size="small" color="error" onClick={() => removeFile(f.id)}>Удалить</Button>}
              </Stack>
            </Stack>
            {f.comments.length > 0 && (
              <>
                <Divider sx={{ my: 1 }} />
                <Stack spacing={0.5}>
                  {f.comments.map((c) => (
                    <Typography key={c.id} variant="body2" color="text.secondary">
                      <b>{c.author_full_name}:</b> {c.body}
                    </Typography>
                  ))}
                </Stack>
              </>
            )}
          </Box>
        ))}
        {submission.files.length === 0 && (
          <Typography variant="body2" color="text.secondary">Файлы ещё не прикреплены.</Typography>
        )}
      </Stack>

      {canAttach && (
        <Stack direction="row" spacing={1.5} sx={{ mb: 2 }}>
          <Button variant="outlined" component="label" disabled={uploading}>
            Прикрепить файл
            <input ref={fileInputRef} type="file" hidden multiple onChange={(e) => onFilesSelected(e.target.files)} />
          </Button>
          {canSubmit && <Button variant="contained" onClick={submitNow}>Отправить на проверку</Button>}
        </Stack>
      )}

      {submission.status !== 'draft' && submission.review_comment && (
        <Box sx={{ mb: 2, p: 1.5, border: '1px solid', borderColor: 'divider', borderRadius: 2 }}>
          <Typography variant="subtitle2">Комментарий тренера</Typography>
          <Typography variant="body2" color="text.secondary">{submission.review_comment}</Typography>
          {submission.score !== null && (
            <Typography variant="body2" color="text.secondary">Оценка: {submission.score}</Typography>
          )}
        </Box>
      )}

      {submission.history.length > 0 && (
        <Box sx={{ mt: 3 }}>
          <Typography variant="h3" sx={{ mb: 1.5 }}>Предыдущие попытки</Typography>
          <Stack spacing={1}>
            {submission.history.map((h) => (
              <Box key={h.id} sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5 }}>
                <Stack direction="row" justifyContent="space-between">
                  <Typography variant="body2">Попытка {h.attempt_number} — {PROJECT_STATUS_LABEL[h.status] || h.status}</Typography>
                  {h.score !== null && <Typography variant="body2">Оценка: {h.score}</Typography>}
                </Stack>
              </Box>
            ))}
          </Stack>
        </Box>
      )}
    </Box>
  );
}

const SNAP_URL = 'https://snap.tirskix.space';
const GDEVELOP_URL = 'https://gdevelop.tirskix.space';
const TURTLE_URL = 'https://turtle.tirskix.space';

function turtleIframeUrl(item: LearningItemTree, { project = false, preview = false } = {}): string {
  // task остаётся текущим ID: его проверяет родитель при приёме проекта.
  const params = new URLSearchParams({ task: String(item.id), blank: '1' });
  if (project) params.set('project', '1');
  if (!preview && item.turtle_draft_aliases?.length) {
    params.set('draft_aliases', item.turtle_draft_aliases.join(','));
  }
  return `${TURTLE_URL}?${params}`;
}

/** Слева — пошаговая инструкция (стрелки листают steps), справа — статичный
 * iframe редактора (Snap!/GDevelop/Черепашка). iframe рендерится безусловно
 * на каждый рендер компонента, поэтому не перемонтируется при листании шагов
 * или переключении полноэкранного режима — сохраняется состояние проекта
 * ученика внутри редактора (у Черепашки — ещё и в localStorage самого
 * редактора, см. turtle.tirskix.space). Общий для snap_task, gdevelop_task и
 * turtle_task — все устроены одинаково, различаются только адресом редактора
 * и подписями. */
const DEFAULT_PANE_PERCENT = 42;
const MIN_PANE_PERCENT = 15;
const MAX_PANE_PERCENT = 85;

function SnapAssets({ assets }: { assets?: SnapAsset[] }) {
  if (!assets?.length) return null;
  return (
    <Box sx={{ mt: 2, p: 1.5, border: '1px solid', borderColor: 'divider', borderRadius: 2 }}>
      <Typography variant="subtitle2" sx={{ mb: 1 }}>Материалы для Snap</Typography>
      <Stack spacing={1}>
        {assets.map((asset) => (
          <Stack key={asset.id} direction="row" spacing={1} alignItems="center">
            {asset.kind === 'file' ? (
              <Box sx={{ width: 52, height: 52, display: 'grid', placeItems: 'center', borderRadius: 1, bgcolor: 'action.hover' }}>
                <AttachFile color="action" />
              </Box>
            ) : (
              <Box
                component="img"
                src={asset.url}
                alt={asset.filename}
                sx={{ width: 52, height: 52, objectFit: 'contain', borderRadius: 1, bgcolor: 'action.hover' }}
              />
            )}
            <Box sx={{ flex: 1, minWidth: 0 }}>
              <Typography variant="body2" noWrap>{asset.filename}</Typography>
              <Typography variant="caption" color="text.secondary">
                {asset.kind === 'sprite' ? 'Спрайт' : asset.kind === 'background' ? 'Фон' : 'Файл проекта'}
              </Typography>
            </Box>
            <Button component="a" href={asset.url} download={asset.filename} size="small" variant="outlined" startIcon={asset.kind === 'file' ? <AttachFile /> : undefined}>
              Скачать
            </Button>
          </Stack>
        ))}
      </Stack>
    </Box>
  );
}

function StepIframeTaskView({ item, iframeUrl, iframeTitle, expandLabel, courseId, onCompleted, preview }: {
  item: LearningItemTree; iframeUrl: string; iframeTitle: string; expandLabel: string;
  courseId: number; onCompleted: () => void; preview?: boolean;
}) {
  const steps = item.steps || [];
  const [stepIndex, setStepIndex] = useState(0);
  const [stepChecks, setStepChecks] = useState<boolean[]>([]);
  const [stepCheckBusy, setStepCheckBusy] = useState<number | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [marking, setMarking] = useState(false);
  // Ширина левой панели (инструкция) в процентах — ученик тянет разделитель,
  // чтобы расширить редактор (Snap!/GDevelop/Черепашка) вправо или влево за
  // пределы исходных 42%. На мобильной раскладке (xs, панели друг под
  // другом) ширина не применяется — там работает брейкпоинт из sx.
  const [panePercent, setPanePercent] = useState(DEFAULT_PANE_PERCENT);
  const [isDragging, setIsDragging] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => { setStepIndex(0); }, [item.id]);

  useEffect(() => {
    if (preview || !steps.length) { setStepChecks([]); return; }
    api.getStepChecks(courseId, item.id).then((result) => setStepChecks(result.checks)).catch(() => setStepChecks([]));
  }, [courseId, item.id, preview, steps.length]);

  useEffect(() => {
    if (!isDragging) return;
    const onMove = (e: MouseEvent) => {
      if (!containerRef.current) return;
      const rect = containerRef.current.getBoundingClientRect();
      const percent = ((e.clientX - rect.left) / rect.width) * 100;
      setPanePercent(Math.min(MAX_PANE_PERCENT, Math.max(MIN_PANE_PERCENT, percent)));
    };
    const onUp = () => setIsDragging(false);
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
    };
  }, [isDragging]);

  const step = steps[stepIndex];

  return (
    <Box ref={containerRef} sx={{ display: 'flex', height: 'calc(100vh - 64px)', width: '100%' }}>
      <Box
        sx={{
          // Без брейкпоинта sm инструкция растягивалась на 100% ширины уже
          // при <900px (MUI берёт xs-значение, пока не встретит явный
          // sm/md) — редактор/панель Skulpt справа сжималась в 0 (совсем
          // не видна) на любом окне уже, чем "десктоп" в привычном смысле.
          width: expanded ? 0 : { xs: '100%', sm: `${panePercent}%` },
          minWidth: expanded ? 0 : { sm: 0 },
          overflow: 'hidden',
          transition: isDragging ? 'none' : 'width 0.2s ease',
          borderRight: expanded ? 'none' : '1px solid',
          borderColor: 'divider',
          display: 'flex',
          flexDirection: 'column',
          flexShrink: 0,
        }}
      >
        <Box sx={{ p: 3, flex: 1, overflowY: 'auto' }}>
          <Typography variant="h2" sx={{ mb: 0.5 }}>{item.title}</Typography>
          {steps.length > 0 && (
            <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
              Шаг {stepIndex + 1} из {steps.length}{step?.title ? ` — ${step.title}` : ''}
            </Typography>
          )}
          <Box className="preview" dangerouslySetInnerHTML={{ __html: renderContentHtml(step?.content || '') }} />
          <SnapAssets assets={step?.assets} />
          {steps.length > 0 && (
            <Box sx={{ mt: 2, p: 1.5, border: '1px solid', borderColor: 'divider', borderRadius: 2 }}>
              <Typography variant="subtitle2" sx={{ mb: 0.75 }}>Чек-лист выполнения</Typography>
              <Stack spacing={0.25}>
                {steps.map((stepItem, index) => (
                  <FormControlLabel
                    key={index}
                    control={<Checkbox size="small" checked={Boolean(stepChecks[index])} disabled={preview || stepCheckBusy === index}
                      onChange={async (event) => {
                        setStepCheckBusy(index);
                        try {
                          const result = await api.updateStepCheck(courseId, item.id, index, event.target.checked);
                          setStepChecks(result.checks);
                        } finally { setStepCheckBusy(null); }
                      }} />}
                    label={stepItem.title || `Шаг ${index + 1}`}
                  />
                ))}
              </Stack>
            </Box>
          )}
        </Box>
        {steps.length > 1 && (
          <Stack direction="row" spacing={1.5} sx={{ p: 2, borderTop: '1px solid', borderColor: 'divider' }}>
            <Button disabled={stepIndex === 0} onClick={() => setStepIndex((i) => i - 1)}>Назад</Button>
            <Button variant="contained" disabled={stepIndex >= steps.length - 1} onClick={() => setStepIndex((i) => i + 1)}>Далее</Button>
          </Stack>
        )}
        {/* Snap!/GDevelop/Черепашка пока без автопроверки (README) — это
            единственный способ для ученика получить зелёную отметку. В
            предпросмотре (Этап 5 ТЗ) отметка недоступна — она записала бы
            реальный ItemCompletion методисту. */}
        <Stack direction="row" sx={{ p: 2, borderTop: '1px solid', borderColor: 'divider' }}>
          {preview ? (
            <Typography variant="body2" color="text.secondary">
              Отметка «выполнено» недоступна в режиме предпросмотра.
            </Typography>
          ) : (
            <Button
              variant={item.completed ? 'outlined' : 'contained'}
              color="success"
              disabled={item.completed || marking}
              startIcon={item.completed ? <CheckCircle fontSize="small" /> : undefined}
              onClick={async () => {
                setMarking(true);
                try {
                  await api.completeItem(courseId, item.id);
                  onCompleted();
                } finally {
                  setMarking(false);
                }
              }}
            >
              {item.completed ? 'Выполнено' : 'Отметить выполненным'}
            </Button>
          )}
        </Stack>
      </Box>

      {!expanded && (
        <Box
          onMouseDown={() => setIsDragging(true)}
          sx={{
            display: { xs: 'none', sm: 'block' },
            width: 6,
            flexShrink: 0,
            cursor: 'col-resize',
            bgcolor: isDragging ? 'primary.main' : 'divider',
            '&:hover': { bgcolor: 'primary.main' },
          }}
        />
      )}

      <Box sx={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column' }}>
        <Stack direction="row" justifyContent="flex-end" sx={{ px: 1.5, py: 1, borderBottom: '1px solid', borderColor: 'divider' }}>
          <Button
            size="small"
            startIcon={expanded ? <CloseFullscreen fontSize="small" /> : <OpenInFull fontSize="small" />}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? 'Показать инструкцию' : expandLabel}
          </Button>
        </Stack>
        <Box sx={{ flex: 1, position: 'relative' }}>
          <iframe
            src={iframeUrl}
            title={iframeTitle}
            style={{ width: '100%', height: '100%', border: 'none', display: 'block' }}
          />
          {isDragging && (
            <Box sx={{ position: 'absolute', inset: 0, cursor: 'col-resize' }} />
          )}
        </Box>
      </Box>
    </Box>
  );
}

/** Проект с редактором "Черепашка" (type=project, embed_editor="turtle"):
 * тот же iframe, что у turtle_task, но вместо самоотметки — кнопка "Сдать
 * проект" внутри самого редактора шлёт код родителю через postMessage
 * ({type:'codelab-turtle-submit', taskId, code}); мы прикрепляем его файлом
 * к ProjectSubmission и сразу отправляем на проверку тренеру (как
 * ProjectView, только без формы ручной загрузки — файл приходит из
 * редактора). Проверяем event.origin/taskId, чтобы не принять сообщение
 * от постороннего фрейма или от другого задания "Черепашка" на той же
 * странице. */
function TurtleProjectView({ item }: { item: LearningItemTree }) {
  const editorRef = useRef<HTMLIFrameElement | null>(null);
  const [submission, setSubmission] = useState<ProjectSubmission | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const load = useCallback(async () => {
    try {
      setSubmission(await api.getProjectSubmission(item.id));
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, [item.id]);

  useEffect(() => {
    setError('');
    setSubmission(null);
    setLoading(true);
    void load();
  }, [item.id, load]);

  useEffect(() => {
    const turtleOrigin = new URL(TURTLE_URL).origin;
    const onMessage = async (event: MessageEvent) => {
      if (event.origin !== turtleOrigin || !editorRef.current || event.source !== editorRef.current.contentWindow) return;
      const data = event.data as { type?: string; taskId?: number | string; code?: string } | null;
      // URLSearchParams в редакторе отдаёт ID строкой. Старые ID из
      // draft_aliases остаются только ключами локальной истории.
      if (!data || data.type !== 'codelab-turtle-submit'
        || (data.taskId !== item.id && data.taskId !== String(item.id))) return;
      const source = event.source as Window | null;
      const reply = (ok: boolean, message: string) => {
        source?.postMessage({ type: 'codelab-turtle-submit-result', taskId: item.id, ok, message }, turtleOrigin);
      };
      const code = typeof data.code === 'string' ? data.code : '';
      if (!code.trim()) {
        reply(false, 'Пустой проект — нечего сдавать.');
        return;
      }
      setSubmitting(true);
      setError('');
      try {
        const file = new File([code], `turtle_project_${item.id}.py`, { type: 'text/x-python' });
        await api.uploadProjectFile(item.id, file);
        const fresh = await api.getProjectSubmission(item.id);
        const submitted = await api.submitProjectSubmission(fresh.id);
        setSubmission(submitted);
        reply(true, 'Проект отправлен на проверку тренеру.');
      } catch (e: any) {
        setError(e.message);
        reply(false, e.message || 'Не удалось отправить проект.');
      } finally {
        setSubmitting(false);
      }
    };
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [item.id]);

  const lastFile = submission && submission.files.length > 0 ? submission.files[submission.files.length - 1] : null;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', height: 'calc(100vh - 64px)', width: '100%' }}>
      <Box sx={{ p: 2, borderBottom: '1px solid', borderColor: 'divider' }}>
        <Typography variant="h2" sx={{ mb: 1 }}>{item.title}</Typography>
        {(item.content || item.description) && (
          <Box className="preview" sx={{ mb: 1.5 }} dangerouslySetInnerHTML={{ __html: renderContentHtml(item.content || item.description || '') }} />
        )}
        {!loading && (
          <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" sx={{ rowGap: 1 }}>
            {submission && (
              <Chip size="small" color={PROJECT_STATUS_COLOR[submission.status]} label={PROJECT_STATUS_LABEL[submission.status] || submission.status} />
            )}
            {submission?.due_at && (
              <Chip
                size="small"
                color={submission.is_overdue ? 'error' : 'default'}
                label={`Срок сдачи: ${formatDateTime(submission.due_at)}${submission.is_overdue ? ' — просрочено' : ''}`}
              />
            )}
            {submission && submission.attempt_number > 1 && <Chip size="small" label={`Попытка ${submission.attempt_number}`} />}
            {submitting && <Chip size="small" color="info" label="Отправляем…" />}
          </Stack>
        )}
        {error && <Alert severity="error" sx={{ mt: 1.5 }}>{error}</Alert>}
        {submission?.status === 'needs_revision' && (
          <Alert severity="warning" sx={{ mt: 1.5 }}>
            Тренер вернул работу на доработку. Нажмите «Сдать проект» в редакторе ещё раз — это создаст новую попытку.
          </Alert>
        )}
        {submission && submission.status !== 'draft' && submission.review_comment && (
          <Box sx={{ mt: 1.5 }}>
            <Typography variant="subtitle2">Комментарий тренера</Typography>
            <Typography variant="body2" color="text.secondary">{submission.review_comment}</Typography>
            {submission.score !== null && <Typography variant="body2" color="text.secondary">Оценка: {submission.score}</Typography>}
          </Box>
        )}
        {lastFile && (
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
            Последняя сданная версия:{' '}
            <a href={api.projectFileDownloadUrl(lastFile.id)} target="_blank" rel="noopener">{lastFile.original_filename}</a>
            {' '}· {formatDateTime(lastFile.uploaded_at)}
          </Typography>
        )}
      </Box>
      <Box sx={{ flex: 1, position: 'relative' }}>
        <iframe
          ref={editorRef}
          src={turtleIframeUrl(item, { project: true })}
          title="Черепашка"
          style={{ width: '100%', height: '100%', border: 'none', display: 'block' }}
        />
      </Box>
    </Box>
  );
}

/** HTML-лекция занимает всю доступную ширину ученического окна и может
 * разворачиваться на весь экран браузера. */
function HtmlLectureFrame({ content }: { content: string }) {
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [fullscreen, setFullscreen] = useState(false);

  useEffect(() => {
    const syncFullscreen = () => setFullscreen(document.fullscreenElement === stageRef.current);
    document.addEventListener('fullscreenchange', syncFullscreen);
    return () => document.removeEventListener('fullscreenchange', syncFullscreen);
  }, []);

  const toggleFullscreen = async () => {
    const stage = stageRef.current;
    if (!stage) return;
    try {
      if (document.fullscreenElement === stage) await document.exitFullscreen();
      else await stage.requestFullscreen();
    } catch {
      // Браузер может запретить fullscreen; встроенная лекция остаётся доступной.
    }
  };

  return (
    <Box ref={stageRef} className="html-lecture-stage">
      <Stack className="html-lecture-toolbar" direction="row" justifyContent="flex-end" sx={{ mb: 1 }}>
        <Button
          size="small"
          variant="outlined"
          startIcon={fullscreen ? <CloseFullscreen fontSize="small" /> : <OpenInFull fontSize="small" />}
          onClick={toggleFullscreen}
          aria-pressed={fullscreen}
        >
          {fullscreen ? 'Выйти из полного экрана' : 'На весь экран'}
        </Button>
      </Stack>
      <Box
        className="preview lecture-content html-lecture-body"
        onCopy={(event) => event.preventDefault()}
        onCut={(event) => event.preventDefault()}
        onContextMenu={(event) => event.preventDefault()}
        dangerouslySetInnerHTML={{ __html: renderContentHtml(content) }}
      />
    </Box>
  );
}

// Проверенные курсы: Snap! (3 класс) и Turtle. В остальных курсах
// сохраняем авторский порядок ответов.
const SHUFFLED_QUIZ_COURSE_IDS = new Set([27, 28]);

/** Прохождение теста (type=quiz) — один тип вопроса, несколько правильных
 * ответов (checkbox). key={item.id} на месте использования сбрасывает
 * локальный стейт при переключении на другой тест (та же проблема, что
 * чинили для code-редактора задач — старые отметки не должны переползать
 * на новый тест). */
function QuizView({ item, onSubmitted, courseId, preview }: {
  item: LearningItemTree; onSubmitted: () => void; courseId: number; preview?: boolean;
}) {
  const questions = item.quiz_questions || [];
  const shuffle = !preview && SHUFFLED_QUIZ_COURSE_IDS.has(courseId);
  const [attemptIndex, setAttemptIndex] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<number>[]>(() => questions.map(() => new Set()));
  const [textAnswers, setTextAnswers] = useState<string[]>(() => questions.map(() => ''));
  const [result, setResult] = useState<{ score: number; correct_answer?: string | null; explanation?: string | null } | null>(null);
  const [lastAttempt, setLastAttempt] = useState<QuizAttempt | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    // Этап 5 (ТЗ) — в предпросмотре попытки не сохраняются, поэтому истории
    // попыток для черновика и быть не может (см. api.previewCheckQuiz).
    if (preview) return;
    let active = true;
    api.myQuizAttempts(item.id)
      .then((attempts) => {
        if (!active) return;
        setLastAttempt(attempts[0] || null);
        setAttemptIndex(attempts.length);
      })
      // История не должна блокировать тест. В этом случае используем
      // начальную перестановку и всё равно отправляем исходные индексы.
      .catch(() => { if (active) setAttemptIndex(0); });
    return () => { active = false; };
  }, [item.id, preview]);

  const startNextAttempt = () => {
    setSelected(questions.map(() => new Set()));
    setTextAnswers(questions.map(() => ''));
    setResult(null);
    setError('');
    setAttemptIndex((index) => (index ?? 0) + 1);
  };

  const toggleOption = (qi: number, oi: number) => {
    setSelected((prev) => {
      const next = prev.map((s) => new Set(s));
      if (next[qi].has(oi)) next[qi].delete(oi); else next[qi].add(oi);
      return next;
    });
  };

  const submit = async () => {
    setSubmitting(true);
    setError('');
    try {
      const answers = questions.map((q, qi) => q.kind === 'short_text' ? (textAnswers[qi] || '') : Array.from(selected[qi] || []));
      if (preview) {
        setResult(await api.previewCheckQuiz(courseId, item.id, answers));
      } else {
        const attempt = await api.submitQuizAttempt(item.id, answers);
        setResult(attempt);
        setLastAttempt(attempt);
        // Индикатор в дереве курса (зелёный кружок) считается по 100% —
        // обновляем сразу, без перезагрузки страницы, как и после задачи.
        onSubmitted();
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Container maxWidth="md" sx={{ py: 4, minWidth: 0, overflowWrap: 'anywhere' }}>
      <Typography variant="h2" sx={{ mb: 1 }}>{item.title}</Typography>
      {shuffle && attemptIndex === null && <LinearProgress aria-label="Загружаем тест" />}
      {lastAttempt && !result && (
        <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
          Лучший результат: {lastAttempt.score}%
        </Typography>
      )}
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {result && (
        <Alert severity={result.score === 100 ? 'success' : 'info'} sx={{ mb: 2 }}>
          Результат: {result.score}% правильных ответов
        </Alert>
      )}

      <Stack spacing={2.5}>
        {(!shuffle || attemptIndex !== null) && questions.map((q, qi) => {
          const order = quizOptionIndices(q.options.length, shuffle && q.kind !== 'short_text'
            && !quizReferencesOptionPosition(q.text, q.options.map((option) => option.text))
            ? { itemId: item.id, questionIndex: qi, attemptIndex: attemptIndex ?? 0 }
            : null);
          return (
            <Paper key={qi} variant="outlined" sx={{ p: 2 }}>
              <Typography sx={{ mb: 1 }}>{qi + 1}. {q.text}</Typography>
              {q.kind === 'short_text' ? (
                <TextField
                  fullWidth
                  size="small"
                  label="Ваш ответ"
                  disabled={shuffle && (submitting || result !== null)}
                  value={textAnswers[qi] || ''}
                  onChange={(e) => setTextAnswers((prev) => prev.map((value, i) => i === qi ? e.target.value : value))}
                />
              ) : (
                <FormGroup>
                  {order.map((oi) => (
                    <FormControlLabel
                      key={oi}
                      sx={{alignItems:'flex-start',minWidth:0,mr:0,'& .MuiFormControlLabel-label':{minWidth:0,overflowWrap:'anywhere',whiteSpace:'normal'}}}
                      control={<Checkbox
                        checked={selected[qi]?.has(oi) ?? false}
                        disabled={shuffle && (submitting || result !== null)}
                        onChange={() => toggleOption(qi, oi)}
                      />}
                      label={q.options[oi].text}
                    />
                  ))}
                </FormGroup>
              )}
            </Paper>
          );
        })}
      </Stack>

      {shuffle && result ? (
        <Button variant="contained" sx={{ mt: 3 }} disabled={submitting} onClick={startNextAttempt}>
          Пройти ещё раз
        </Button>
      ) : (
        <Button variant="contained" sx={{ mt: 3 }} disabled={submitting || questions.length === 0 || (shuffle && attemptIndex === null)} onClick={submit}>
          Отправить
        </Button>
      )}
    </Container>
  );
}

const OGE_AUTO_ADVANCE_DELAY_MS = 1200;

interface OgeModuleProgress { title: string; completed: number; total: number; percent: number }

function OgeTaskView({ item, onSubmitted, courseId, preview, meId, navIndex, navTotal, hasPrevious, hasNext, onPrevious, onNext, moduleProgress }: {
  item: LearningItemTree; onSubmitted: () => void; courseId: number; preview?: boolean; meId: number | null;
  navIndex: number; navTotal: number; hasPrevious: boolean; hasNext: boolean;
  onPrevious: () => void; onNext: () => void; moduleProgress: OgeModuleProgress | null;
}) {
  // Этап 6 (ТЗ) — введённый, но ещё не отправленный ответ переживает
  // обновление страницы (localStorage, см. utils/draftStorage.ts); в
  // предпросмотре черновиков быть не может — у draft-элемента свой id на
  // каждую публикацию, хранить их локально смысла нет.
  const [answer, setAnswer] = useState(() => (preview ? '' : readLocalOgeAnswer(meId, item.id)));
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<{ score: number | null; correct_answer?: string | null; explanation?: string | null } | null>(null);
  const [lastAttempt, setLastAttempt] = useState<OgeAttempt | null>(null);
  const [attempts, setAttempts] = useState<OgeAttempt[]>([]);
  const [attemptsUsed, setAttemptsUsed] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');
  const autoAdvanceTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    // Этап 5 (ТЗ): в предпросмотре попытки не сохраняются — у черновика их
    // попросту не может быть (см. api.previewCheckOge).
    if (preview) return;
    (item.type === 'ege_task' ? api.myEgeAttempts(item.id) : api.myOgeAttempts(item.id)).then((items) => {
      setAttemptsUsed(items.length);
      setAttempts(items);
      setLastAttempt(items[0] || null);
    }).catch(() => {});
  }, [item.id, preview]);

  useEffect(() => () => {
    if (autoAdvanceTimer.current) clearTimeout(autoAdvanceTimer.current);
  }, [item.id]);

  const changeAnswer = (value: string) => {
    setAnswer(value);
    if (!preview) writeLocalOgeAnswer(meId, item.id, value);
  };

  const showResults = preview || item.oge_show_result_immediately !== false;
  const attemptsLimitReached = !preview && item.oge_max_attempts != null && attemptsUsed >= item.oge_max_attempts;
  const solvedAndLocked = !preview && lastAttempt?.score === 100 && item.oge_allow_retry_after_success === false;
  const submissionLocked = attemptsLimitReached || solvedAndLocked;

  const submit = async () => {
    if (!answer.trim() || submitting || submissionLocked) return;
    setSubmitting(true);
    setError('');
    try {
      if (preview) {
        const { is_correct } = await api.previewCheckOge(courseId, item.id, answer);
        setResult({ score: is_correct ? 100 : 0 });
      } else {
        const attempt = item.type === 'ege_task'
          ? await api.submitEgeAttempt(item.id, answer)
          : await api.submitOgeAttempt(item.id, answer, file);
        setResult(attempt);
        setLastAttempt(attempt);
        setAttempts((items) => [attempt, ...items]);
        setAttemptsUsed((count) => count + 1);
        setFile(null);
        onSubmitted();
        if (showResults && attempt.score === 100) {
          clearLocalOgeAnswer(meId, item.id);
          // Автопереход к следующему заданию после верного ответа — только
          // если оно есть и не заблокировано (hasNext это уже учитывает).
          if (hasNext) {
            autoAdvanceTimer.current = setTimeout(onNext, OGE_AUTO_ADVANCE_DELAY_MS);
          }
        }
      }
    } catch (e: any) {
      setError(e.message);
    } finally {
      setSubmitting(false);
    }
  };

  const statement = item.content || item.description || '';
  const statementIsHtml = /<\/?[a-z][\s\S]*>/i.test(statement);

  return (
    <Container maxWidth="md" sx={{ py: 4 }}>
      <Box className="oge-task-card" sx={{ bgcolor: 'background.paper', borderColor: 'divider', color: 'text.primary' }}>
        <Stack direction={{ xs: 'column', sm: 'row' }} justifyContent="space-between" alignItems={{ sm: 'center' }} spacing={0.5} sx={{ mb: 1 }}>
          <Typography variant="h2">{item.type === 'ege_task' ? 'Задание ЕГЭ' : 'Задание ОГЭ'} №{navIndex + 1}</Typography>
          {navTotal > 0 && (
            <Typography variant="body2" color="text.secondary">Задание {navIndex + 1} из {navTotal}</Typography>
          )}
        </Stack>
        {moduleProgress && (
          <Box sx={{ mb: 2 }}>
            <Stack direction="row" justifyContent="space-between" sx={{ mb: 0.5 }}>
              <Typography variant="caption" color="text.secondary">{moduleProgress.title}</Typography>
              <Typography variant="caption" color="text.secondary">{moduleProgress.completed} / {moduleProgress.total}</Typography>
            </Stack>
            <LinearProgress variant="determinate" value={moduleProgress.percent} />
          </Box>
        )}
        {statementIsHtml ? (
          <Box
            className="preview oge-task-statement"
            sx={{
              color: 'text.primary',
              '& table': { color: 'inherit', borderColor: 'divider' },
              '& th, & td': { color: 'inherit !important', borderColor: 'divider' },
              '& [style*="color"]': { color: 'inherit !important' },
            }}
            dangerouslySetInnerHTML={{ __html: renderContentHtml(statement) }}
          />
        ) : (
          <Typography component="div" className="oge-task-statement" sx={{ whiteSpace: 'pre-wrap' }}>
            {statement}
          </Typography>
        )}
        {error && <Alert severity="error" sx={{ mt: 2 }}>{error}</Alert>}
        {result && showResults && (
          <Alert severity={result.score === 100 ? 'success' : 'error'} sx={{ mt: 2 }}>
            {result.score === 100
              ? (hasNext ? 'Ответ верный. Переходим к следующему заданию…' : 'Ответ верный')
              : 'Ответ неверный. Попробуйте ещё раз.'}
            {result.score !== 100 && item.oge_show_correct_answer && result.correct_answer && (
              <Typography component="div" variant="body2" sx={{ mt: 0.5 }}>Правильный ответ: {result.correct_answer}</Typography>
            )}
            {result.explanation && <Typography component="div" variant="body2" sx={{ mt: 0.5 }}>{result.explanation}</Typography>}
          </Alert>
        )}
        {result && !showResults && (
          <Alert severity="info" sx={{ mt: 2 }}>Ответ отправлен. Показ результата отключён.</Alert>
        )}
        {!preview && item.oge_max_attempts != null && (
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
            Использовано попыток: {attemptsUsed} из {item.oge_max_attempts}
          </Typography>
        )}
        {submissionLocked && !result && (
          <Alert severity="info" sx={{ mt: 2 }}>
            {!showResults ? 'Повторная попытка недоступна.' : solvedAndLocked ? 'Задание уже решено. Повторная попытка недоступна.' : 'Доступные попытки закончились.'}
          </Alert>
        )}
        {showResults && !result && lastAttempt && <Typography variant="body2" color="text.secondary" sx={{ mt: 2 }}>Последняя попытка: {lastAttempt.score === 100 ? 'верно' : 'неверно'}</Typography>}
        {!result && lastAttempt?.file_original_filename && (
          <Typography variant="body2" sx={{ mt: 0.5 }}>
            Прикреплённый файл:{' '}
            <a href={api.ogeAttemptFileUrl(lastAttempt.id)} target="_blank" rel="noreferrer">{lastAttempt.file_original_filename}</a>
          </Typography>
        )}
        {!preview && showResults && attempts.length > 1 && (
          <Box sx={{ mt: 1.5 }}>
            <Typography variant="body2" color="text.secondary">История попыток</Typography>
            <Stack spacing={0.25} sx={{ mt: 0.5 }}>
              {attempts.map((attempt, index) => (
                <Typography key={attempt.id} variant="caption" color="text.secondary">
                  Попытка {attempts.length - index}: {attempt.score === 100 ? 'верно' : 'неверно'} · {new Date(attempt.created_at).toLocaleString('ru-RU')}
                </Typography>
              ))}
            </Stack>
          </Box>
        )}
        <Paper className="oge-answer-panel" elevation={0} sx={{ bgcolor: 'background.paper', borderColor: 'divider', color: 'text.primary' }}>
          <Typography sx={{ mr: 1 }}>Ответ:</Typography>
          <TextField
            size="small" value={answer} onChange={(e) => changeAnswer(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}
            disabled={submitting || submissionLocked}
            inputProps={{ inputMode: 'decimal', 'aria-label': 'Ответ' }}
          />
          <Button variant="contained" onClick={submit} disabled={submitting || submissionLocked || !answer.trim()} sx={{ ml: 1 }}>
            {submitting ? 'Проверяем…' : 'Проверить'}
          </Button>
        </Paper>
        {!preview && item.type === 'oge_task' && (
          <>
            <Stack direction="row" spacing={1} alignItems="center" sx={{ mt: 1.5 }}>
              <Button component="label" size="small" variant="outlined" startIcon={<AttachFile fontSize="small" />} disabled={submitting || submissionLocked}>
                {file ? 'Заменить файл' : 'Прикрепить файл'}
                <input type="file" hidden onChange={(e) => setFile(e.target.files?.[0] || null)} />
              </Button>
              {file && (
                <>
                  <Typography variant="body2" color="text.secondary">{file.name}</Typography>
                  <Button size="small" onClick={() => setFile(null)}>Убрать</Button>
                </>
              )}
            </Stack>
            <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
              Файл необязателен и не проверяется автоматически — например, фото решения на бумаге (jpg, png, webp, pdf).
            </Typography>
          </>
        )}

        {navTotal > 0 && (
          <Stack direction={{ xs: 'column', sm: 'row' }} justifyContent="space-between" spacing={1.5} sx={{ mt: 3 }}>
            <Button variant="outlined" disabled={!hasPrevious} onClick={onPrevious}>Предыдущее задание</Button>
            <Button variant="outlined" disabled={!hasNext} onClick={onNext}>Следующее задание</Button>
          </Stack>
        )}
      </Box>
    </Container>
  );
}

/** Этап 5 (ТЗ) — предпросмотр программной задачи: условие + примеры +
 * редактор кода с «Запустить» (POST /submissions/run — без побочных
 * эффектов, см. docker-compose.yml). «Отправить», автосохранение
 * черновика и история попыток сюда не входят намеренно — они пишут в
 * реальные таблицы (Submission/Draft) от имени методиста. */
function TaskPreviewView({ item }: { item: LearningItemTree }) {
  const [problem, setProblem] = useState<ProblemForStudent | null>(null);
  const [code, setCode] = useState('');
  const [stdin, setStdin] = useState('');
  const [runResult, setRunResult] = useState<RunResult | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    setProblem(null);
    setRunResult(null);
    setError('');
    if (!item.problem_revision_id) return;
    setCode('');
    api.getProblem(item.problem_revision_id)
      .then((p) => { setProblem(p); setCode(p.template_code || ''); })
      .catch((e) => setError(e.message));
  }, [item.id, item.problem_revision_id]);

  const run = async () => {
    if (!item.problem_revision_id) return;
    setError('');
    try {
      setRunResult(await api.run(item.problem_revision_id, code, stdin));
    } catch (e: any) {
      setError(e.message);
    }
  };

  return (
    <Container maxWidth="md" sx={{ py: 4 }}>
      <Typography variant="h2" sx={{ mb: 2 }}>{item.title}</Typography>
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {problem && (
        <Box sx={{ mb: 2.5 }}>
          <Box className="preview" dangerouslySetInnerHTML={{ __html: renderContentHtml(problem.statement) }} />
          {problem.visible_tests.length > 0 && (
            <Stack spacing={1} sx={{ mt: 1.5 }}>
              {problem.visible_tests.map((t, i) => (
                <Stack key={i} direction="row" spacing={2}>
                  <Box component="pre" sx={{ flex: 1, m: 0, fontFamily: FONT_CODE, fontSize: '0.8125rem', bgcolor: 'background.default', border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5, whiteSpace: 'pre-wrap' }}>{t.input}</Box>
                  <Box component="pre" sx={{ flex: 1, m: 0, fontFamily: FONT_CODE, fontSize: '0.8125rem', bgcolor: 'background.paper', border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5, whiteSpace: 'pre-wrap' }}>{t.expected}</Box>
                </Stack>
              ))}
            </Stack>
          )}
        </Box>
      )}
      <CodeEditor key={item.id} value={code} onChange={setCode} language={problem?.language ?? 'python3'} />
      <TextField
        label="stdin для «Запустить»" multiline fullWidth minRows={2} maxRows={6}
        inputProps={{ style: { fontFamily: FONT_CODE } }}
        value={stdin} onChange={(e) => setStdin(e.target.value)}
        sx={{ mt: 1, mb: 2 }}
      />
      <Button variant="contained" onClick={run}>Запустить</Button>
      <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
        В режиме предпросмотра доступен только прогон кода — отправка на проверку отключена.
      </Typography>
      {runResult && (
        <Box sx={{ mt: 2 }}>
          <Box component="pre" sx={{ ...RESULT_PRE_SX, mb: runResult.error_explanation ? 1 : 0 }}>
            stdout: {runResult.stdout}
            {'\n'}stderr: {runResult.stderr}
            {runResult.timed_out ? '\n(превышено время выполнения)' : ''}
          </Box>
          {runResult.error_explanation && <Alert severity="info">{runResult.error_explanation}</Alert>}
        </Box>
      )}
    </Container>
  );
}

/** Этап 5 (ТЗ) — предпросмотр проекта: только условие, без загрузки файлов
 * (ProjectSubmission/ProjectFile — реальные таблицы, писать туда от имени
 * методиста не нужно). */
function ProjectPreviewView({ item }: { item: LearningItemTree }) {
  return (
    <Container maxWidth="md" sx={{ py: 4 }}>
      <Typography variant="h2" sx={{ mb: 2 }}>{item.title}</Typography>
      {(item.content || item.description) && (
        <Box className="preview" dangerouslySetInnerHTML={{ __html: renderContentHtml(item.content || item.description || '') }} />
      )}
      <Alert severity="info" sx={{ mt: 2 }}>
        В режиме предпросмотра загрузка и отправка файлов проекта отключены.
      </Alert>
    </Container>
  );
}

function flatten(items: LearningItemTree[]): LearningItemTree[] {
  return items.flatMap((i) => [i, ...flatten(i.children)]);
}

function TreeNode({ item, depth, selectedId, onSelect }: {
  item: LearningItemTree; depth: number; selectedId: number | null; onSelect: (i: LearningItemTree) => void;
}) {
  const locked = !item.unlocked;
  const hasChildren = item.children.length > 0;
  const isStructural = ['module', 'submodule', 'topic', 'subtopic'].includes(item.type);
  // Развёрнуто по умолчанию — прежнее поведение (все узлы всегда видны),
  // стрелка только добавляет возможность свернуть, не меняет дефолт.
  const [open, setOpen] = useState(true);

  return (
    <>
      {isStructural ? (
        <ListItem
          dense
          sx={{
            pl: 1 + depth * 2,
            pr: 1,
            py: 0.35,
            my: 0.25,
            minHeight: 36,
            bgcolor: item.type === 'module' ? 'action.hover' : 'action.selected',
            borderLeft: '3px solid',
            borderColor: item.type === 'module' ? 'primary.main' : 'secondary.main',
            borderRadius: '0 8px 8px 0',
          }}
        >
          <ListItemIcon sx={{ minWidth: 28, color: item.completed ? 'success.main' : 'text.secondary' }}>
            {item.completed ? <CheckCircle fontSize="small" /> : <FolderOutlined fontSize="small" />}
          </ListItemIcon>
          <ListItemText
            primary={item.title}
            secondary={isStructural ? undefined : TYPE_LABEL[item.type] || item.type}
            primaryTypographyProps={{ fontSize: '0.78rem', fontWeight: 700, lineHeight: 1.2 }}
            secondaryTypographyProps={{ fontSize: '0.65rem', lineHeight: 1.1 }}
          />
          {hasChildren && (
            <ListItemIcon
              sx={{ minWidth: 24, justifyContent: 'flex-end', cursor: 'pointer' }}
              onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
            >
              {open ? <ExpandLess fontSize="small" /> : <ExpandMore fontSize="small" />}
            </ListItemIcon>
          )}
        </ListItem>
      ) : (
        <ListItemButton
          selected={selectedId === item.id}
          disabled={locked}
          onClick={() => !locked && onSelect(item)}
          sx={{ pl: 2 + depth * 2 }}
          dense
        >
          <ListItemIcon sx={{ minWidth: 30 }}>
            {item.completed ? <CheckCircle fontSize="small" color="success" /> : locked ? <Lock fontSize="small" /> : <RadioButtonUnchecked fontSize="small" />}
          </ListItemIcon>
          <ListItemText
            primary={item.title}
            secondary={TYPE_LABEL[item.type] || item.type}
            primaryTypographyProps={{ fontSize: '0.9rem', fontWeight: 500 }}
            secondaryTypographyProps={{ fontSize: '0.75rem' }}
          />
          {hasChildren && (
            <ListItemIcon
              sx={{ minWidth: 24, justifyContent: 'flex-end', cursor: 'pointer' }}
              onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
            >
              {open ? <ExpandLess fontSize="small" /> : <ExpandMore fontSize="small" />}
            </ListItemIcon>
          )}
        </ListItemButton>
      )}
      {hasChildren && open && item.children.map((c) => (
        <TreeNode key={c.id} item={c} depth={depth + 1} selectedId={selectedId} onSelect={onSelect} />
      ))}
    </>
  );
}

function VerdictChip({ verdict, score }: { verdict: string | null; score: number | null }) {
  if (!verdict) return <Chip size="small" label="проверяется" />;
  const color = verdict === 'Accepted' ? 'success' : verdict === 'Wrong Answer' ? 'error' : 'warning';
  return <Chip size="small" color={color} label={score !== null ? `${verdict} · ${score}` : verdict} />;
}

function SubmissionNextAction({ submission }: { submission: Submission }) {
  if (submission.verdict === 'Accepted') {
    return <Alert severity="success" sx={{ mt: 1 }}>Задача решена. Перейдите к следующему элементу курса.</Alert>;
  }
  if (submission.verdict === 'Wrong Answer') {
    return <Alert severity="warning" sx={{ mt: 1 }}>Сравните блоки «Ваш вывод» и «Должно быть», затем проверьте граничные случаи.</Alert>;
  }
  if (submission.verdict === 'Time Limit Exceeded') {
    return <Alert severity="warning" sx={{ mt: 1 }}>Проверьте циклы и повторные вычисления: программа не уложилась в ограничение времени.</Alert>;
  }
  if (submission.verdict === 'Runtime Error' || submission.stderr) {
    return <Alert severity="info" sx={{ mt: 1 }}>Прочитайте сообщение об ошибке и проверьте строку, на которую указывает трассировка.</Alert>;
  }
  return null;
}

/** STU-002: структура курса, статусы элементов, доступность заблокированных
 * (LMS-004). STU-004: история попыток по выбранной задаче. STU-005: последняя
 * открытая позиция сохраняется на сервере и подставляется через ?item=.
 *
 * preview=true — Этап 5 (ТЗ) «Предпросмотр как ученик»: та же разметка, но
 * дерево читается из черновика курса (api.getPreviewTree), последняя
 * позиция не сохраняется, а задания с автопроверкой (ОГЭ/тест) проверяют
 * ответ без сохранения попытки — см. OgeTaskView/QuizView выше. */
export default function CoursePage({ preview = false }: { preview?: boolean }) {
  const [workshopReadiness,setWorkshopReadiness]=useState<{id:number;ready:boolean}|null>(null);
  const onWorkshopReady=useCallback((id:number,ready:boolean)=>setWorkshopReadiness(old=>old?.id===id&&old.ready===ready?old:{id,ready}),[]);

  const { courseId } = useParams();
  const [searchParams] = useSearchParams();
  const [tree, setTree] = useState<LearningItemTree[]>([]);
  const treeRef = useRef<LearningItemTree[]>([]);
  const storeTree = (value: LearningItemTree[]) => { treeRef.current = value; setTree(value); };
  const [treeStatus, setTreeStatus] = useState<'loading' | 'ready' | 'error'>('loading');
  const [treeError, setTreeError] = useState('');
  const [treeRetry, setTreeRetry] = useState(0);
  const [itemStatus, setItemStatus] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle');
  const [itemError, setItemError] = useState('');
  const detailRequestSeq = useRef(0);
  const detailAbort = useRef<AbortController | null>(null);
  const positionQueue = useRef(Promise.resolve());
  const mergeProgress = (detail: LearningItemTree, rows: LearningItemTree[]) => {
    const metadata = flatten(rows).find(i => i.id === detail.id);
    return metadata ? { ...detail, unlocked: metadata.unlocked, completed: metadata.completed, turtle_draft_aliases: metadata.turtle_draft_aliases } : detail;
  };
  const [selected, setSelected] = useState<LearningItemTree | null>(null);
  const [code, setCode] = useState('print("hello")\n');
  const [stdin, setStdin] = useState('');
  const [runResult, setRunResult] = useState<RunResult | null>(null);
  const [submission, setSubmission] = useState<Submission | null>(null);
  const [history, setHistory] = useState<Submission[]>([]);
  const [problem, setProblem] = useState<ProblemForStudent | null>(null);
  const [error, setError] = useState('');
  const [lectureNavigationBusy, setLectureNavigationBusy] = useState(false);
  const [completingItem, setCompletingItem] = useState(false);
  const [saveStatus, setSaveStatus] = useState<SaveStatus>('idle');
  const pollTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  const submitSeq = useRef(0);
  const runSeq = useRef(0);
  const draftSeq = useRef(0);
  const saveQueue = useRef(Promise.resolve());
  const resetRequests = () => {
    submitSeq.current++;
    runSeq.current++;
    draftSeq.current++;
    if (pollTimer.current) clearInterval(pollTimer.current);
  };
  const treeRequestSeq = useRef(0);

  // IDE-002: id пользователя — только для ключа локальной резервной копии
  // черновика (utils/draftStorage.ts), чтобы она не путалась между учениками
  // на одном браузере/компьютере. До её загрузки draftStorage использует
  // временный общий бакет — минимальный, самоисправляющийся зазор (следующее
  // успешное сохранение на сервер всё расставит по местам).
  const [meId, setMeId] = useState<number | null>(null);
  const [meRole, setMeRole] = useState<string | null>(null);
  // Направления ученика (из LMS, см. kodex_sso.py на портале) — используются,
  // например, чтобы показать кнопку копирования входных данных примеров
  // только ученикам направления "эксперт" (п.14.10.2026).
  const [meDirections, setMeDirections] = useState<string[]>([]);
  const [profileError, setProfileError] = useState('');
  useEffect(() => {
    if (meRole !== null) return;
    let alive = true;
    const controller = new AbortController();
    const timer = setTimeout(() => { controller.abort(); if (alive) setProfileError('Профиль загружается слишком долго. Попробуйте снова.'); }, COURSE_LOAD_TIMEOUT_MS);
    setProfileError('');
    api.me(controller.signal).then((me) => { if (alive && !controller.signal.aborted) { setMeId(me.id); setMeRole(me.role); setMeDirections(me.directions || []); } })
      .catch(e => { if (alive && !controller.signal.aborted) setProfileError(e.message || 'Не удалось загрузить профиль.'); }).finally(() => clearTimeout(timer));
    return () => { alive = false; controller.abort(); clearTimeout(timer); };
  }, [treeRetry, meRole]);
  const isExpertDirection = meDirections.includes('expert');

  // Текущая задача, которую видит ученик в редакторе — "источник истины" для
  // debounce-сохранения и защиты от гонки, когда ответ сервера приходит уже
  // после того, как ученик переключился на другую задачу: ссылка нужна,
  // чтобы колбэки fetch/setTimeout всегда знали АКТУАЛЬНУЮ задачу, а не ту,
  // что была на момент их запуска (замыкание на code/selected было бы
  // устаревшим).
  const activeProblemRef = useRef<number | null>(null);
  const pendingCodeRef = useRef('');
  const draftSaveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const flushDraftSave = useCallback((problemRevisionId: number, codeToSave: string) => {
    if (draftSaveTimer.current) {
      clearTimeout(draftSaveTimer.current);
      draftSaveTimer.current = null;
    }
    setSaveStatus('saving');
    const seq = ++draftSeq.current;
    saveQueue.current = saveQueue.current.then(() => api.saveDraft(problemRevisionId, codeToSave))
      .then(() => {
        // Пока шёл запрос, ученик мог уже уйти на другую задачу — не
        // показываем "сохранено" по чужому для текущего экрана результату.
        if (activeProblemRef.current !== problemRevisionId) return;
        if (seq !== draftSeq.current || pendingCodeRef.current !== codeToSave) return;
        const local = readLocalDraft(meId, problemRevisionId);
        if (!local || local.code === codeToSave) clearLocalDraft(meId, problemRevisionId);
        setSaveStatus('saved');
      })
      .catch(() => {
        if (seq !== draftSeq.current || activeProblemRef.current !== problemRevisionId) return;
        setSaveStatus('error');
      });
  }, [meId]);

  // Debounce ещё не успел сработать, а вкладка уже закрывается/обновляется —
  // отправляем последний известный код синхронно (keepalive переживает уход
  // со страницы, обычный fetch-промис — нет). Та же функция вызывается и при
  // размонтировании компонента (уход со страницы курса целиком).
  const flushOnLeave = useCallback(() => {
    if (!draftSaveTimer.current || !activeProblemRef.current) return;
    clearTimeout(draftSaveTimer.current);
    draftSaveTimer.current = null;
    try {
      fetch('/api/submissions/draft', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'include',
        keepalive: true,
        body: JSON.stringify({ problem_revision_id: activeProblemRef.current, code: pendingCodeRef.current }),
      });
    } catch {
      // Уже есть localStorage-снимок на каждое изменение (handleCodeChange) — он переживёт закрытие вкладки и без этого запроса.
    }
  }, []);

  useEffect(() => {
    window.addEventListener('beforeunload', flushOnLeave);
    return () => {
      window.removeEventListener('beforeunload', flushOnLeave);
      flushOnLeave();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!preview && meRole === null) return;
    const requestSeq = ++treeRequestSeq.current;
    const controller = new AbortController();
    detailAbort.current?.abort();
    detailRequestSeq.current++;
    storeTree([]);
    setSelected(null);
    setItemStatus('idle');
    setTreeError('');
    setTreeStatus('loading');
    const id = Number(courseId);
    if (!Number.isInteger(id) || id <= 0) {
      setTreeStatus('error'); setTreeError('Неверная ссылка на курс.'); return;
    }
    const timer = setTimeout(() => {
      controller.abort();
      if (requestSeq === treeRequestSeq.current) { setTreeError('Курс загружается слишком долго. Попробуйте снова.'); setTreeStatus('error'); }
    }, COURSE_LOAD_TIMEOUT_MS);
    (preview ? api.getPreviewTree(id, controller.signal) : api.getTree(id, meRole === 'student', controller.signal)).then((t) => {
      if (requestSeq !== treeRequestSeq.current || controller.signal.aborted) return;
      storeTree(t);
      setTreeStatus('ready');
      const wantedId = Number(searchParams.get('item'));
      const flat = flatten(t).filter(i => i.unlocked && !['module', 'submodule', 'topic', 'subtopic'].includes(i.type));
      const initial = flat.find(i => i.id === wantedId) || flat.find(i => i.type === 'task') || flat[0];
      if (initial) selectItem(initial);
    }).catch((e) => { if (!controller.signal.aborted && requestSeq === treeRequestSeq.current) { setTreeError(e.message || 'Не удалось загрузить курс.'); setTreeStatus('error'); } }).finally(() => clearTimeout(timer));
    return () => { controller.abort(); clearTimeout(timer); treeRequestSeq.current++; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [courseId, preview, preview ? null : meRole, treeRetry]);

  useEffect(() => () => {
    resetRequests();
    detailAbort.current?.abort();
    detailRequestSeq.current++;
  }, []);

  const handleCodeChange = (value: string) => {
    draftSeq.current++;
    setCode(value);
    pendingCodeRef.current = value;
    const problemRevisionId = activeProblemRef.current;
    if (!problemRevisionId) return;
    // Мгновенный локальный снимок — страховка на случай быстрого ухода или
    // ошибки сети, ПЕРЕД debounce-запросом на сервер, не вместо него.
    writeLocalDraft(meId, problemRevisionId, value);
    setSaveStatus('unsaved');
    if (draftSaveTimer.current) clearTimeout(draftSaveTimer.current);
    draftSaveTimer.current = setTimeout(() => flushDraftSave(problemRevisionId, value), DRAFT_SAVE_DEBOUNCE_MS);
  };

  const selectItem = (item: LearningItemTree) => {
    // Не ждём debounce — последние несколько секунд набора на ПРЕДЫДУЩЕЙ
    // задаче должны уйти на сервер до переключения, а не потеряться.
    flushOnLeave();
    resetRequests();
    setError('');
    setItemError('');
    detailAbort.current?.abort();
    const detailSeq = ++detailRequestSeq.current;
    const controller = new AbortController();
    detailAbort.current = controller;
    setSelected(item);
    setItemStatus(item.is_lean && !preview ? 'loading' : 'ready');
    setRunResult(null);
    setSubmission(null);
    setHistory([]);
    setProblem(null);
    // Иначе в редакторе оставался код предыдущей задачи — ниже, после
    // загрузки problem, подставляется черновик/шаблон именно этой задачи.
    setCode('');
    setStdin('');
    setSaveStatus('idle');
    pendingCodeRef.current = '';
    activeProblemRef.current = item.type === 'task' ? item.problem_revision_id ?? null : null;
    // Предпросмотр (Этап 5 ТЗ): "последняя позиция" — реальное поле
    // Enrollment.last_item_id настоящего студента, у методиста в
    // предпросмотре его просто нет смысла трогать. Программная задача в
    // предпросмотре рендерится отдельным, самодостаточным TaskPreviewView
    // (ниже) — не трогает draft/submissions/история этого компонента.
    if (preview) return;
    const open = (material: LearningItemTree) => {
      if (detailSeq !== detailRequestSeq.current || controller.signal.aborted) return;
      setSelected(mergeProgress(material, treeRef.current));
      setItemStatus('ready');
      // Position changes do not change unlocked/completed; avoid a second tree
      // request on every click, especially when many students enter together.
      positionQueue.current = positionQueue.current.then(async () => {
        if (detailSeq !== detailRequestSeq.current) return;
        await api.setLastPosition(Number(courseId), material.id);
      }).catch(() => {});
      loadProblem(material);
    };
    const loadProblem = (item: LearningItemTree) => {
      if (item.type === 'task' && item.problem_revision_id) {
        const problemRevisionId = item.problem_revision_id;
        api.mySubmissions(problemRevisionId).then((h) => {
          // Та же гонка, что и с getProblem ниже: если ученик уже переключился
          // на другую задачу, пока шёл запрос, — не подставляем сюда историю
          // уже неактуальной (предыдущей) задачи.
          if (detailSeq !== detailRequestSeq.current || activeProblemRef.current !== problemRevisionId) return;
          setHistory(h);
        }).catch(() => {});
        api.getProblem(problemRevisionId).then((p) => {
          // Пока грузилась задача, ученик уже мог уйти на другую — не
          // подставляем её код/статус в уже неактуальный экран.
          if (detailSeq !== detailRequestSeq.current || activeProblemRef.current !== problemRevisionId) return;
          setProblem(p);
          const { code: initialCode, shouldPushToServer, source } = resolveInitialCode({
            userId: meId,
            problemRevisionId,
            serverDraftCode: p.draft_code,
            serverDraftUpdatedAt: p.draft_updated_at,
            templateCode: p.template_code,
          });
          setCode(initialCode);
          pendingCodeRef.current = initialCode;
          if (shouldPushToServer) {
            // Локальная резервная копия была новее серверного черновика —
            // досылаем её, чтобы сервер и другие вкладки/устройства её тоже увидели.
            flushDraftSave(problemRevisionId, initialCode);
          } else {
            // source==='template' — это ещё не черновик, а стартовая заготовка:
            // ничего не сохранено, статус "Черновик сохранён" был бы неправдой.
            setSaveStatus(source === 'server' ? 'saved' : 'idle');
          }
        }).catch((e) => { if (detailSeq === detailRequestSeq.current) setError(e.message); });
      }
    };
    if (item.is_lean) {
      const timer = setTimeout(() => {
        controller.abort();
        if (detailSeq === detailRequestSeq.current) { setItemError('Материал загружается слишком долго. Попробуйте снова.'); setItemStatus('error'); }
      }, COURSE_LOAD_TIMEOUT_MS);
      api.getStudentItem(Number(courseId), item.id, controller.signal).then(open).catch(e => {
        if (!controller.signal.aborted && detailSeq === detailRequestSeq.current) {
          setItemError(e.message || 'Не удалось загрузить материал.'); setItemStatus('error');
        }
      }).finally(() => clearTimeout(timer));
    } else open(item);
  };

  const refreshTreeAndSelected = () => {
    if (preview) return;
    const requestSeq = ++treeRequestSeq.current;
    api.getTree(Number(courseId), meRole === 'student').then((t) => {
      if (requestSeq !== treeRequestSeq.current) return;
      storeTree(t);
      setSelected(current => current ? mergeProgress(current, t) : current);
    }).catch((e) => { if (requestSeq === treeRequestSeq.current) setError(e.message); });
  };

  const markSelectedCompleted = async () => {
    if (!selected || preview) return;
    setCompletingItem(true);
    try {
      await api.completeItem(Number(courseId), selected.id);
      refreshTreeAndSelected();
    } catch (e: any) {
      setError(e.message);
    } finally {
      setCompletingItem(false);
    }
  };

  const run = async () => {
    if (!selected?.problem_revision_id) return;
    const seq = ++runSeq.current;
    setError('');
    try {
      const result = await api.run(selected.problem_revision_id, code, stdin);
      if (seq === runSeq.current) setRunResult(result);
    } catch (e: any) {
      if (seq === runSeq.current) setError(e.message);
    }
  };

  const submit = async () => {
    if (!selected?.problem_revision_id) return;
    const problemId = selected.problem_revision_id;
    const seq = ++submitSeq.current;
    setError('');
    setSubmission(null);
    if (pollTimer.current) clearInterval(pollTimer.current);
    try {
      const created = await api.submit(problemId, code);
      if (seq !== submitSeq.current) return;
      setSubmission(created);
      let polling = false;
      const timer = setInterval(async () => {
        if (polling || seq !== submitSeq.current) return;
        polling = true;
        try {
          const updated = await api.getSubmission(created.id);
          if (seq !== submitSeq.current) return;
          setSubmission(updated);
          if (TERMINAL_STATUSES.has(updated.status)) {
            clearInterval(timer);
            api.mySubmissions(problemId).then((h) => {
              if (seq === submitSeq.current) setHistory(h);
            }).catch(() => {});
            refreshTreeAndSelected();
          }
        } catch (e: any) {
          clearInterval(timer);
          if (seq === submitSeq.current) setError(e.message);
        } finally {
          polling = false;
        }
      }, POLL_INTERVAL_MS);
      pollTimer.current = timer;
    } catch (e: any) {
      if (seq === submitSeq.current) setError(e.message);
    }
  };

  const navigationItems = flatten(tree).filter((item) =>
    item.unlocked && !['module', 'submodule', 'topic', 'subtopic'].includes(item.type),
  );
  const requiresWorkshopCompletion=useMemo(()=>{
    if(selected?.type!=='theory'||!isInteractiveLecture(selected.content))return false;
    try{const sim=parseInteractiveLecture(selected.content!).simulation;return sim?.kind==='files-workshop-v1'&&sim.handsOn===true;}catch{return false;}
  },[selected?.id,selected?.content]);
  const workshopBlocked=requiresWorkshopCompletion&&!selected?.completed&&!(workshopReadiness?.id===selected?.id&&workshopReadiness?.ready);
  const lectureIndex = selected?.type === 'theory'
    ? navigationItems.findIndex((item) => item.id === selected.id)
    : -1;
  const previousLecture = lectureIndex > 0 ? navigationItems[lectureIndex - 1] : null;
  const nextLecture = lectureIndex >= 0 && lectureIndex < navigationItems.length - 1
    ? navigationItems[lectureIndex + 1]
    : null;

  // Этап 6 (ТЗ) — навигация «следующее/предыдущее задание» и индикатор
  // "Задание N из M" для заданий ОГЭ, по аналогии с лекциями выше. Порядок
  // считается по всему дереву курса (document order из flatten), а не
  // только по текущему модулю — так ученик видит сквозной прогресс по
  // всему банку заданий ОГЭ.
  const ogeTaskItems = flatten(tree).filter((item) => item.type === selected?.type && ['oge_task', 'ege_task'].includes(item.type));
  const ogeTaskIndex = selected && ['oge_task', 'ege_task'].includes(selected.type)
    ? ogeTaskItems.findIndex((item) => item.id === selected.id)
    : -1;
  const previousOgeTask = ogeTaskIndex > 0 ? ogeTaskItems[ogeTaskIndex - 1] : null;
  const nextOgeTask = ogeTaskIndex >= 0 && ogeTaskIndex < ogeTaskItems.length - 1
    ? ogeTaskItems[ogeTaskIndex + 1]
    : null;

  // Прогресс по текущему модулю (родитель типа "module" по цепочке parent_id) —
  // доля пройденных обязательных элементов внутри него, не всего курса.
  const itemsById = new Map(flatten(tree).map((item) => [item.id, item]));
  const moduleProgress = (() => {
    if (!selected) return null;
    let node: LearningItemTree | undefined = itemsById.get(selected.id);
    while (node && node.type !== 'module') {
      node = node.parent_id != null ? itemsById.get(node.parent_id) : undefined;
    }
    if (!node) return null;
    const collectRequiredLeaves = (n: LearningItemTree): LearningItemTree[] =>
      n.children.length === 0 ? (n.is_required ? [n] : []) : n.children.flatMap(collectRequiredLeaves);
    const leaves = collectRequiredLeaves(node);
    if (leaves.length === 0) return null;
    const completedCount = leaves.filter((l) => l.completed).length;
    return { title: node.title, completed: completedCount, total: leaves.length, percent: Math.round(100 * completedCount / leaves.length) };
  })();

  const moveLecture = async (target: LearningItemTree, completeCurrent: boolean) => {
    if (!selected || lectureNavigationBusy || !target.unlocked) return;
    setLectureNavigationBusy(true);
    setError('');
    try {
      // Предпросмотр (Этап 5 ТЗ): просто переключаем выбранный узел по уже
      // загруженному дереву черновика — ни "изучено", ни "последняя
      // позиция" у методиста тут не настоящий прогресс, записывать нечего.
      if (preview) {
        selectItem(target);
        return;
      }
      const currentSelection = detailRequestSeq.current;
      if (completeCurrent) {
        await api.completeItem(Number(courseId), selected.id);
        if (currentSelection !== detailRequestSeq.current) return;
        const requestSeq = ++treeRequestSeq.current;
        const refreshedTree = await api.getTree(Number(courseId), meRole === 'student');
        if (currentSelection !== detailRequestSeq.current || requestSeq !== treeRequestSeq.current) return;
        storeTree(refreshedTree);
        const refreshedTarget = flatten(refreshedTree).find(item => item.id === target.id);
        if (refreshedTarget?.unlocked) selectItem(refreshedTarget);
        else setError('Материал больше недоступен. Обновите курс.');
      } else if (currentSelection === detailRequestSeq.current) selectItem(target);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLectureNavigationBusy(false);
    }
  };

  return (
    <Layout
      actions={preview ? (
        <Button component={Link} to={`/courses/${courseId}`} size="small" color="inherit" sx={{ textTransform: 'none' }}>
          Выйти из предпросмотра
        </Button>
      ) : undefined}
    >
      {preview && (
        <Alert severity="info" sx={{ borderRadius: 0 }}>
          Режим предпросмотра — вы видите черновик курса так же, как его увидит ученик. Ответы и прогресс не сохраняются.
        </Alert>
      )}
      <Box sx={{ display: 'flex', flexDirection: (selected?.type === 'quiz' || (selected?.type === 'theory' && (isInteractiveLecture(selected.content) || isVisualLecture(selected.content)))) ? { xs: 'column', md: 'row' } : 'row' }}>
        <Drawer
          variant="permanent"
          sx={{
            width: (selected?.type === 'quiz' || (selected?.type === 'theory' && (isInteractiveLecture(selected.content) || isVisualLecture(selected.content)))) ? { xs: '100%', md: DRAWER_WIDTH } : DRAWER_WIDTH, flexShrink: 0,
            '& .MuiDrawer-paper': (selected?.type === 'quiz' || (selected?.type === 'theory' && (isInteractiveLecture(selected.content) || isVisualLecture(selected.content)))) ? { width: { xs: '100%', md: DRAWER_WIDTH }, position: { xs: 'static', md: 'sticky' }, top: 64, height: { xs: 'auto', md: 'calc(100vh - 64px)' }, maxHeight: { xs: '35vh', md: 'none' } } : { width: DRAWER_WIDTH, position: 'sticky', top: 64, height: 'calc(100vh - 64px)' },
          }}
        >
          <List dense aria-label="Содержание курса">
            {tree.map((item) => (
              <TreeNode key={item.id} item={item} depth={0} selectedId={selected?.id ?? null} onSelect={selectItem} />
            ))}
          </List>
        </Drawer>

        <Box sx={{ flex: 1, minWidth: 0 }}>
          {(treeStatus === 'loading' && (preview || !profileError)) ? (
            <Container sx={{ py: 4 }}><Typography role="status">Загружаем содержание курса…</Typography><LinearProgress sx={{ mt: 2 }} /></Container>
          ) : profileError && !preview ? (
            <Container sx={{ py: 4 }}><Alert severity="error" action={<Button onClick={() => setTreeRetry(v => v + 1)}>Повторить</Button>}>{profileError}</Alert></Container>
          ) : treeStatus === 'error' ? (
            <Container sx={{ py: 4 }}><Alert severity="error" action={<Button onClick={() => setTreeRetry(v => v + 1)}>Повторить</Button>}>{treeError}</Alert></Container>
          ) : tree.length === 0 ? (
            <Container sx={{ py: 4 }}><Alert severity="info" action={<Button onClick={() => setTreeRetry(v => v + 1)}>Проверить снова</Button>}>В курсе пока нет доступных опубликованных материалов. Если курс должен быть открыт, обратитесь к преподавателю.</Alert></Container>
          ) : itemStatus === 'loading' ? (
            <Container sx={{ py: 4 }}><Typography role="status">Загружаем материал…</Typography><LinearProgress sx={{ mt: 2 }} /></Container>
          ) : itemStatus === 'error' ? (
            <Container sx={{ py: 4 }}><Alert severity="error" action={<Button onClick={() => selected && selectItem(selected)}>Повторить</Button>}>{itemError}</Alert></Container>
          ) : selected && selected.type === 'snap_task' ? (
            <StepIframeTaskView item={selected} iframeUrl={SNAP_URL} iframeTitle="Snap!" expandLabel="Snap! на весь экран" courseId={Number(courseId)} onCompleted={refreshTreeAndSelected} preview={preview} />
          ) : selected && selected.type === 'gdevelop_task' ? (
            <StepIframeTaskView item={selected} iframeUrl={GDEVELOP_URL} iframeTitle="GDevelop" expandLabel="GDevelop на весь экран" courseId={Number(courseId)} onCompleted={refreshTreeAndSelected} preview={preview} />
          ) : selected && selected.type === 'turtle_task' ? (
            <StepIframeTaskView
              item={selected}
              iframeUrl={turtleIframeUrl(selected, { preview })}
              iframeTitle="Черепашка"
              expandLabel="Черепашка на весь экран"
              courseId={Number(courseId)}
              onCompleted={refreshTreeAndSelected}
              preview={preview}
            />
          ) : selected && selected.type === 'project' && selected.embed_editor === 'turtle' && !preview ? (
            <TurtleProjectView key={selected.id} item={selected} />
          ) : selected && selected.type === 'project' && selected.embed_editor === 'snap' && !preview ? (
            <ProjectView
              key={selected.id}
              item={selected}
              editorUrl={SNAP_URL}
              editorTitle="Snap!"
              editorOrigin={new URL(SNAP_URL).origin}
              snapBridge
            />
          ) : selected && ['oge_task', 'ege_task'].includes(selected.type) ? (
            <OgeTaskView
              key={selected.id}
              item={selected}
              onSubmitted={refreshTreeAndSelected}
              courseId={Number(courseId)}
              preview={preview}
              meId={meId}
              navIndex={ogeTaskIndex}
              navTotal={ogeTaskItems.length}
              hasPrevious={!!previousOgeTask}
              hasNext={!!nextOgeTask && nextOgeTask.unlocked}
              onPrevious={() => previousOgeTask && moveLecture(previousOgeTask, false)}
              onNext={() => nextOgeTask && moveLecture(nextOgeTask, false)}
              moduleProgress={moduleProgress}
            />
          ) : selected && selected.type === 'quiz' ? (
            <QuizView key={selected.id} item={selected} onSubmitted={refreshTreeAndSelected} courseId={Number(courseId)} preview={preview} />
          ) : selected && selected.type === 'task' && preview ? (
            <TaskPreviewView key={selected.id} item={selected} />
          ) : selected && selected.type === 'project' && preview ? (
            <ProjectPreviewView key={selected.id} item={selected} />
          ) : (
          <Container
            maxWidth={selected?.type === 'theory' && ((selected.content || '').includes('html-lesson-embed') || isVisualLecture(selected.content)) ? false : 'md'}
            sx={selected?.type === 'theory' && ((selected.content || '').includes('html-lesson-embed') || isVisualLecture(selected.content))
              ? { py: 2, px: { xs: 1.5, md: 2.5 }, width: '100%' }
              : { py: 4 }}
          >
            {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
            {!selected && <Typography color="text.secondary">Выберите элемент курса слева.</Typography>}

            {selected && selected.type !== 'task' && selected.type !== 'project' && (
              <Box>
                <Typography variant="h2" sx={{ mb: 2 }}>{selected.title}</Typography>
                {selected.type === 'theory' && isInteractiveLecture(selected.content) ? (
                  (!preview && meRole === null ? <Alert severity="info">Загрузка профиля ученика…</Alert> : <InteractiveLecture content={selected.content!} itemId={selected.id} userId={meId} preview={preview} learner={meRole === 'student'} onReady={onWorkshopReady} />)
                ) : selected.type === 'theory' && isVisualLecture(selected.content) ? (
                  <Box className="lecture-content" onCopy={event => event.preventDefault()} onCut={event => event.preventDefault()} onContextMenu={event => event.preventDefault()}>
                    <VisualLecture content={selected.content!} />
                  </Box>
                ) : selected.type === 'theory' && (selected.content || '').includes('html-lesson-embed') ? (
                  <HtmlLectureFrame content={selected.content || selected.description || ''} />
                ) : (
                  <Box
                    className={`preview${selected.type === 'theory' ? ' lecture-content' : ''}`}
                    onCopy={selected.type === 'theory' ? (event) => event.preventDefault() : undefined}
                    onCut={selected.type === 'theory' ? (event) => event.preventDefault() : undefined}
                    onContextMenu={selected.type === 'theory' ? (event) => event.preventDefault() : undefined}
                    dangerouslySetInnerHTML={{ __html: renderContentHtml(selected.content || selected.description || '') }}
                  />
                )}
                {selected.type === 'theory' && (
                  <Stack direction="row" justifyContent="space-between" sx={{ mt: 4 }}>
                    <Button
                      variant="outlined"
                      disabled={!previousLecture || lectureNavigationBusy}
                      onClick={() => previousLecture && moveLecture(previousLecture, false)}
                    >
                      Назад
                    </Button>
                    <Button
                      variant="contained"
                      disabled={!nextLecture || lectureNavigationBusy || workshopBlocked}
                      onClick={() => nextLecture && moveLecture(nextLecture, true)}
                    >
                      Дальше
                    </Button>
                  </Stack>
                )}
                {/* video/file/link/manual/checkpoint — раньше нечем было
                    отметить такой материал пройденным (только у теории была
                    кнопка "Дальше"), индикатор в дереве никогда не загорался. */}
                {MATERIAL_COMPLETE_TYPES.has(selected.type) && (
                  <Stack direction="row" sx={{ mt: 4 }}>
                    {preview ? (
                      <Typography variant="body2" color="text.secondary">
                        Отметка «изучено» недоступна в режиме предпросмотра.
                      </Typography>
                    ) : (
                      <Button
                        variant={selected.completed ? 'outlined' : 'contained'}
                        color="success"
                        disabled={selected.completed || completingItem}
                        startIcon={selected.completed ? <CheckCircle fontSize="small" /> : undefined}
                        onClick={markSelectedCompleted}
                      >
                        {selected.completed ? 'Изучено' : 'Отметить изученным'}
                      </Button>
                    )}
                  </Stack>
                )}
              </Box>
            )}

            {selected && selected.type === 'project' && <ProjectView item={selected} />}

            {selected && selected.type === 'task' && (
              <Box>
                <Typography variant="h2" sx={{ mb: 2 }}>{selected.title}</Typography>

                {problem && (
                  <Box sx={{ mb: 2.5, ...NO_COPY_SX }} onCopy={blockCopy} onContextMenu={blockCopy}>
                    <Box className="preview" dangerouslySetInnerHTML={{ __html: renderContentHtml(problem.statement) }} />
                    {problem.hints?.length > 0 && (
                      <Box sx={{ mt: 1.5, p: 1.5, border: '1px solid', borderColor: 'warning.light', borderRadius: 2, bgcolor: 'warning.50' }}>
                        <Typography variant="subtitle2" sx={{ mb: 0.5 }}>Подсказки</Typography>
                        <Stack spacing={0.75}>
                          {problem.hints.map((hint, i) => (
                            <Typography key={i} variant="body2"><strong>{i + 1}.</strong> {hint}</Typography>
                          ))}
                        </Stack>
                      </Box>
                    )}
                    {(problem.input_format || problem.output_format) && (
                      <Stack direction="row" spacing={3} sx={{ mt: 1.5 }}>
                        {problem.input_format && (
                          <Box>
                            <Typography variant="subtitle2">Формат ввода</Typography>
                            <Typography variant="body2" color="text.secondary">{problem.input_format}</Typography>
                          </Box>
                        )}
                        {problem.output_format && (
                          <Box>
                            <Typography variant="subtitle2">Формат вывода</Typography>
                            <Typography variant="body2" color="text.secondary">{problem.output_format}</Typography>
                          </Box>
                        )}
                      </Stack>
                    )}
                    {problem.visible_tests.length > 0 && (
                      <Box sx={{ mt: 1.5 }}>
                        <Typography variant="subtitle2" sx={{ mb: 1 }}>Примеры</Typography>
                        <Stack spacing={1}>
                          {problem.visible_tests.map((t, i) => (
                            <Stack key={i} direction="row" spacing={2}>
                              <Box sx={{ position: 'relative', flex: 1 }}>
                                <Box component="pre" sx={{ m: 0, color: 'text.primary', fontFamily: FONT_CODE, fontSize: '0.8125rem', bgcolor: 'background.default', border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5, pr: isExpertDirection ? 5 : 1.5, whiteSpace: 'pre-wrap' }}>{t.input}</Box>
                                {isExpertDirection && (
                                  <Tooltip title="Скопировать входные данные">
                                    <IconButton
                                      size="small"
                                      sx={{ position: 'absolute', top: 4, right: 4 }}
                                      onClick={() => { navigator.clipboard.writeText(t.input); }}
                                    >
                                      <ContentCopy fontSize="inherit" />
                                    </IconButton>
                                  </Tooltip>
                                )}
                              </Box>
                              <Box component="pre" sx={{ flex: 1, m: 0, color: 'text.primary', fontFamily: FONT_CODE, fontSize: '0.8125rem', bgcolor: 'background.paper', border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5, whiteSpace: 'pre-wrap' }}>{t.expected}</Box>
                            </Stack>
                          ))}
                        </Stack>
                      </Box>
                    )}
                  </Box>
                )}

                <Box sx={{ mb: 0.5 }}>
                  <CodeEditor
                    key={selected.id}
                    value={code}
                    onChange={handleCodeChange}
                    language={problem?.language ?? 'python3'}
                  />
                </Box>
                <Typography
                  variant="caption"
                  color={saveStatus === 'error' ? 'error' : 'text.secondary'}
                  sx={{ display: 'block', minHeight: '1.2em', mb: 1 }}
                >
                  {SAVE_STATUS_LABEL[saveStatus]}
                </Typography>
                <TextField
                  label="stdin для «Запустить»" helperText="Каждое значение input() — с новой строки"
                  multiline fullWidth minRows={2} maxRows={6}
                  inputProps={{ style: { fontFamily: FONT_CODE } }}
                  value={stdin}
                  onChange={(e) => setStdin(e.target.value)}
                  sx={{ mb: 2 }}
                />

                <Stack direction="row" spacing={1.5} sx={{ mb: 2 }}>
                  <Button variant="outlined" onClick={run}>Запустить</Button>
                  <Button variant="contained" onClick={submit}>Отправить</Button>
                </Stack>

                {runResult && (
                  <Box sx={{ mb: 2 }}>
                    <Box component="pre" sx={{ ...RESULT_PRE_SX, mb: runResult.error_explanation ? 1 : 0 }}>
                      stdout: {runResult.stdout}
                      {'\n'}stderr: {runResult.stderr}
                      {runResult.timed_out ? '\n(превышено время выполнения)' : ''}
                    </Box>
                    {runResult.error_explanation && <Alert severity="info">{runResult.error_explanation}</Alert>}
                  </Box>
                )}

                {submission && (
                  <Box sx={{ mb: 2 }}>
                    <Stack direction="row" spacing={1.5} alignItems="center">
                      <Typography variant="body2" color="text.secondary">Статус: {submission.status}</Typography>
                      {!TERMINAL_STATUSES.has(submission.status)
                        ? <Chip size="small" label="проверяется…" />
                        : <VerdictChip verdict={submission.verdict} score={submission.score} />}
                    </Stack>
                    {TERMINAL_STATUSES.has(submission.status) && <SubmissionResultDetails s={submission} />}
                    {TERMINAL_STATUSES.has(submission.status) && <SubmissionNextAction submission={submission} />}
                  </Box>
                )}

                {history.length > 0 && (
                  <Box sx={{ mt: 3 }}>
                    <Typography variant="h3" sx={{ mb: 1.5 }}>История попыток</Typography>
                    <Stack spacing={1}>
                      {history.map((s) => (
                        <Box key={s.id} sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 1.5 }}>
                          <Stack direction="row" justifyContent="space-between" alignItems="center">
                            <Typography variant="body2" color="text.secondary">
                              {new Date(s.created_at).toLocaleString('ru-RU')}
                            </Typography>
                            <VerdictChip verdict={s.verdict} score={s.score} />
                          </Stack>
                          {s.manual_comment && (
                            <>
                              <Divider sx={{ my: 1 }} />
                              <Typography variant="body2" color="text.secondary">Комментарий: {s.manual_comment}</Typography>
                            </>
                          )}
                          <SubmissionResultDetails s={s} />
                        </Box>
                      ))}
                    </Stack>
                  </Box>
                )}
              </Box>
            )}
          </Container>
          )}
        </Box>
      </Box>
    </Layout>
  );
}
