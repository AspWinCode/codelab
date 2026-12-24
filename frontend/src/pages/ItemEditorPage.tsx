import { AttachFile, Functions, Movie } from '@mui/icons-material';
import {
  Alert, Box, Button, Container, Stack, TextField, ToggleButton, ToggleButtonGroup, Typography,
} from '@mui/material';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { api, LearningItem } from '../api';
import Layout from '../components/Layout';
import { FONT_CODE } from '../theme';
import { renderContentHtml } from '../utils/renderContent';
import InteractiveLecture, { isInteractiveLecture, parseInteractiveLecture } from '../components/InteractiveLecture';
import VisualLecture, { isVisualLecture, importVisualLecture } from '../components/VisualLecture';

const AUTOSAVE_INTERVAL_MS = 15_000; // EDT-006: не реже раза в 15 секунд

/** Раздел 5.3 ТЗ (EDT-*), в объёме этого MVP: Markdown вместо полноценного
 * WYSIWYG (заголовки/списки/цитаты/таблицы/ссылки/код — обычный синтаксис
 * Markdown, EDT-001 частично), вставка изображений через буфер обмена и
 * drag-drop с загрузкой на сервер (EDT-002), автосохранение (EDT-006),
 * предпросмотр как ученик переключением вкладки (EDT-007), подсветка
 * синтаксиса кода и рендер LaTeX-формул `$...$`/`$$...$$` в предпросмотре
 * (EDT-005, с 2026-09-21), вставка видео через `[[video: ссылка]]` с
 * allowlist доменов — YouTube/VK Видео/RuTube (EDT-004, с 2026-09-21).
 *
 * Не реализовано: точная настройка alt/подписи/размера изображения и полный
 * WYSIWYG вместо Markdown-разметки (EDT-003) — см. README. */
export default function ItemEditorPage() {
  const { itemId } = useParams();
  const [item, setItem] = useState<LearningItem | null>(null);
  const [title, setTitle] = useState('');
  const [content, setContent] = useState('');
  const [ogeAnswer, setOgeAnswer] = useState('');
  const [mode, setMode] = useState<'edit' | 'preview'>('edit');
  const [status, setStatus] = useState<'idle' | 'saving' | 'saved' | 'error'>('idle');
  const [uploadError, setUploadError] = useState('');
  const [loadError, setLoadError] = useState('');
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const dirtyRef = useRef(false);
  const revision = useRef(0);
  const saving = useRef(false);
  const latestSave = useRef<() => void>(() => {});
  const answerDirty = useRef(false);

  useEffect(() => {
    api.getItem(Number(itemId)).then((i) => {
      setItem(i);
      setTitle(i.title);
      setContent(i.content || '');
      setOgeAnswer(i.oge_answer?.answer || '');
    }).catch((e: any) => setLoadError(e.message || 'Не удалось загрузить элемент'));
  }, [itemId]);

  const save = useCallback(async () => {
    if (!item || !dirtyRef.current || saving.current) return;
    const sent = revision.current;
    saving.current = true;
    setStatus('saving');
    try {
      if (item.type === 'theory' && isInteractiveLecture(content)) parseInteractiveLecture(content);
      const preparedContent = item.type === 'theory' && isVisualLecture(content) ? importVisualLecture(content) : content;
      await api.updateItem(item.id, {
        title, content: preparedContent, ...(answerDirty.current ? { oge_answer: ogeAnswer } : {}),
      });
      if (sent === revision.current) {
        if (preparedContent !== content) setContent(preparedContent);
        dirtyRef.current = false;
        answerDirty.current = false;
        setStatus('saved');
      }
    } catch {
      setStatus('error');
    } finally {
      saving.current = false;
      if (sent !== revision.current) latestSave.current();
    }
  }, [item, title, content, ogeAnswer]);

  useEffect(() => { latestSave.current = save; }, [save]);
  useEffect(() => {
    const timer = setInterval(() => latestSave.current(), AUTOSAVE_INTERVAL_MS);
    const warn = (event: BeforeUnloadEvent) => {
      if (dirtyRef.current) {
        event.preventDefault();
        event.returnValue = '';
      }
    };
    window.addEventListener('beforeunload', warn);
    return () => {
      clearInterval(timer);
      window.removeEventListener('beforeunload', warn);
    };
  }, []);

  const markDirty = () => {
    revision.current++;
    dirtyRef.current = true;
    setStatus('idle');
  };

  const insertAtCursor = (text: string, selection?: { start: number; end: number }) => {
    const el = textareaRef.current;
    if (!el) {
      setContent((c) => c + text);
      markDirty();
      return;
    }
    const start = selection?.start ?? el.selectionStart;
    const end = selection?.end ?? el.selectionEnd;
    setContent((c) => c.slice(0, start) + text + c.slice(end));
    markDirty();
    requestAnimationFrame(() => {
      el.focus();
      el.selectionStart = el.selectionEnd = start + text.length;
    });
  };

  const uploadAndInsert = async (file: File, selection?: { start: number; end: number }) => {
    setUploadError('');
    try {
      const result = await api.upload(file);
      const isImage = result.content_type.startsWith('image/');
      insertAtCursor(
        isImage ? `![${file.name}](${result.url})\n` : `[${file.name}](${result.url})\n`,
        selection,
      );
    } catch (e: any) {
      setUploadError(e.message);
    }
  };

  // EDT-002: вставка изображения из буфера обмена (Ctrl+V).
  const handlePaste = (e: React.ClipboardEvent<HTMLDivElement>) => {
    // В зависимости от источника (скриншот, браузер, мессенджер) Chrome/Edge
    // кладут картинку либо в items, либо в files. Проверяем оба варианта.
    const imageItem = Array.from(e.clipboardData.items).find(
      (item) => item.kind === 'file' && item.type.startsWith('image/'),
    );
    const file = imageItem?.getAsFile() ?? Array.from(e.clipboardData.files).find(
      (candidate) => candidate.type.startsWith('image/'),
    );
    if (file) {
      e.preventDefault();
      const textarea = textareaRef.current;
      uploadAndInsert(file, {
        start: textarea?.selectionStart ?? content.length,
        end: textarea?.selectionEnd ?? content.length,
      });
    }
  };

  // EDT-002: вставка файла перетаскиванием.
  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    const file = e.dataTransfer.files[0];
    if (file) {
      e.preventDefault();
      uploadAndInsert(file);
    }
  };

  const handleFilePick = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) uploadAndInsert(file);
    e.target.value = '';
  };

  // EDT-004: ссылка на YouTube/VK Видео/RuTube — рендерится плеером в
  // предпросмотре, ссылка с другого домена — плейсхолдером-предупреждением
  // (см. utils/videoEmbed.ts, utils/renderContent.ts).
  const insertVideo = () => {
    // eslint-disable-next-line no-alert
    const url = window.prompt('Ссылка на видео (YouTube, VK Видео или RuTube):');
    if (url) insertAtCursor(`\n[[video: ${url.trim()}]]\n`);
  };

  const insertFormula = (display: boolean) => {
    insertAtCursor(display ? '\n$$\nE = mc^2\n$$\n' : '$x^2$');
  };

  if (loadError) {
    return (
      <Layout>
        <Container maxWidth="sm" sx={{ pt: 10 }}>
          <Alert severity="error">{loadError}</Alert>
        </Container>
      </Layout>
    );
  }
  if (!item) {
    return (
      <Layout>
        <Container maxWidth="sm" sx={{ pt: 10 }}>
          <Typography color="text.secondary">Загрузка…</Typography>
        </Container>
      </Layout>
    );
  }

  return (
    <Layout>
      <Container maxWidth="md" sx={{ py: 4 }}>
        <Typography variant="h2" sx={{ mb: 2 }}>Редактирование элемента #{item.id}</Typography>

        <TextField
          label="Заголовок" fullWidth value={title}
          onChange={(e) => { setTitle(e.target.value); markDirty(); }}
          onBlur={save}
          sx={{ mb: 2 }}
        />

        {item.type === 'oge_task' && (
          <TextField
            label="Правильный ответ"
            helperText="Число, которое будет проверяться без показа ученику. Допускается точка или запятая."
            value={ogeAnswer}
            onChange={(e) => { setOgeAnswer(e.target.value); answerDirty.current = true; markDirty(); }}
            onBlur={save}
            sx={{ mb: 2 }}
          />
        )}

        <Stack direction="row" spacing={1.5} alignItems="center" flexWrap="wrap" useFlexGap sx={{ mb: 2 }}>
          <ToggleButtonGroup size="small" exclusive value={mode} onChange={(_, v) => v && setMode(v)}>
            <ToggleButton value="edit">Редактировать</ToggleButton>
            {/* EDT-007: методист смотрит материал в режиме ученика до публикации. */}
            <ToggleButton value="preview">Предпросмотр как ученик</ToggleButton>
          </ToggleButtonGroup>

          <Button component="label" size="small" variant="outlined" startIcon={<AttachFile fontSize="small" />}>
            Вставить файл
            <input type="file" hidden onChange={handleFilePick} />
          </Button>
          <Button size="small" variant="outlined" startIcon={<Movie fontSize="small" />} onClick={insertVideo}>
            Видео
          </Button>
          <Button size="small" variant="outlined" startIcon={<Functions fontSize="small" />} onClick={() => insertFormula(false)}>
            Формула
          </Button>
          <Button size="small" variant="outlined" onClick={() => insertFormula(true)}>
            Формула (блок)
          </Button>
        </Stack>

        {mode === 'edit' ? (
          <TextField
            inputRef={textareaRef}
            multiline fullWidth minRows={18} maxRows={40}
            value={content}
            onChange={(e) => { setContent(e.target.value); markDirty(); }}
            onBlur={save}
            onPaste={handlePaste}
            onDrop={handleDrop}
            onDragOver={(e) => e.preventDefault()}
            placeholder="Markdown: # заголовок, **жирный**, - список, ```код```, вставьте изображение через Ctrl+V или перетащите файл"
            inputProps={{ style: { fontFamily: FONT_CODE, fontSize: '0.875rem' } }}
          />
        ) : item.type === 'theory' && isInteractiveLecture(content) ? (
          <InteractiveLecture content={content} itemId={item.id} preview />
        ) : item.type === 'theory' && isVisualLecture(content) ? (
          <VisualLecture content={content} />
        ) : (
          // SEC-006/SEC-007: marked пропускает сырой HTML из исходного текста как есть —
          // без санации методист (случайно или намеренно) мог бы вставить <script>,
          // который потом выполнится в браузере ученика.
          <Box
            className="preview"
            sx={{ border: '1px solid', borderColor: 'divider', borderRadius: 2, p: 2.5, bgcolor: 'background.paper' }}
            dangerouslySetInnerHTML={{ __html: renderContentHtml(content) }}
          />
        )}

        {uploadError && <Alert severity="error" sx={{ mt: 2 }}>{uploadError}</Alert>}
        <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1.5 }}>
          {status === 'saving' && <span>сохраняется…</span>}
          {status === 'saved' && <span>сохранено</span>}
          {status === 'error' && <span>ошибка сохранения</span>}
        </Typography>
      </Container>
    </Layout>
  );
}
