interface QuizOptionSeed {
  itemId: number;
  questionIndex: number;
  attemptIndex: number;
}

/**
 * Переставляем только индексы для отображения. Исходные индексы остаются
 * идентификаторами ответов для API и истории; ключи ответов здесь не нужны.
 */
export function quizOptionIndices(optionCount: number, seed: QuizOptionSeed | null): number[] {
  const indices = Array.from({ length: optionCount }, (_, index) => index);
  if (!seed || optionCount < 2) return indices;

  let state = 0x811c9dc5;
  for (const char of `${seed.itemId}:${seed.questionIndex}`) {
    state = Math.imul(state ^ char.charCodeAt(0), 0x01000193);
  }
  for (let index = indices.length - 1; index > 0; index--) {
    // PRNG только для устойчивой перестановки, не для защиты секретов.
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    const swap = Math.floor((state / 0x100000000) * (index + 1));
    [indices[index], indices[swap]] = [indices[swap], indices[index]];
  }

  // Соседние попытки обязательно отличаются. При неизменном количестве
  // сохранённых попыток перезагрузка открывает тот же порядок.
  const shift = seed.attemptIndex % optionCount;
  return [...indices.slice(shift), ...indices.slice(0, shift)];
}

// Не изменяем смысл вариантов «A и B», «первый вариант», «все выше».
const ORDINAL_REFERENCE = /(?<![\p{L}\d])(?:(?:перв\p{L}*|втор\p{L}*|треть\p{L}*|четв[её]рт\p{L}*|последн\p{L}*)\s+вариант\p{L}*|(?:оба|обе|вс[её]|ни один)(?:\s+(?:вариант\p{L}*|ответ\p{L}*))?\s+(?:первых|первые|выше|ниже)|(?:first|second|third|last)\s+(?:option|answer)|(?:all|none|both)\s+of\s+the\s+(?:above|below))(?![\p{L}\d])/iu;
const OPTION_PAIR = /^(?:(?:варианты|ответы|верны|options|answers)\s+)?[абвгa-d1-4][.)]?(?:\s*(?:и|или|and|or|\/|,|\+)\s*[абвгa-d1-4][.)]?)+[.!]?$/iu;

export function quizReferencesOptionPosition(question: string, optionTexts: string[]): boolean {
  return [question, ...optionTexts].some((text) => ORDINAL_REFERENCE.test(text) || OPTION_PAIR.test(text.trim()));
}
