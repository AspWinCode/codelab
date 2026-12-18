// Run after npm run build: NODE_PATH=<directory with playwright-core> CHROME=<Chromium binary> node tests/quiz-option-order.cjs [27|28]
// Run separately for Snap! (27) and Turtle (28); default is Turtle.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright-core');
const courseId = Number(process.argv[2] ?? 28);
assert([27, 28].includes(courseId));

const choices = (number, correct) => ({
  text: 'Вопрос ' + number,
  options: Array.from({ length: 4 }, (_, index) => ({
    text: `Вариант ${number}.${index + 1}`,
    correct: correct.includes(index),
  })),
});
const questionKeys = [choices(1, [0]), choices(2, [0]), choices(3, [0, 3]), {
  text: 'Вопрос 4', kind: 'short_text', options: [], accepted_answers: ['лес'],
}];
const studentQuestions = questionKeys.map(q => ({
  ...q, options: q.options.map(opt => ({ ...opt, correct: false })), accepted_answers: [],
}));
const quiz = { id: 501, type: 'quiz', title: 'Пробный тест', unlocked: true, children: [],
  quiz_questions: studentQuestions };
const noop = { id: 502, type: 'theory', title: 'Пробная теория', unlocked: true, children: [], content: 'Содержимое контрольной карточки' };
const fixedQuiz = {
  ...quiz, id: 503, title: 'Пробный вопрос со ссылкой на позиции', quiz_questions: [{
    text: 'Какой выбор верен?', kind: 'choice',
    options: ['Синий', 'Красный', 'A и B', 'Другой'].map(text => ({ text, correct: false })),
  }],
};
const expected = [[0], [0], [0, 3], 'лес'];
const previousFailed = { id: 1, item_id: quiz.id, score: 25, answers: [[1], [1], [2], 'лес'] };
const attempts = [previousFailed];
const posts = [];
let failNext = false;
let treeReads = 0;
const origin = 'http://localhost:5174';

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      const p = url.pathname;
      if (!p.startsWith('/api/')) return route.fulfill({
        path: path.join(__dirname, '../dist', p.startsWith('/assets/') ? p : 'index.html'),
      });
      const reply = (json, status = 200) => route.fulfill({ json, status });
      if (p.endsWith('/auth/me')) return reply({ id: 99, role: 'student', groups: [], full_name: 'Тест' });
      if (p.endsWith('/tree') || p.endsWith('/preview-tree')) {
        treeReads++;
        return reply([{ ...quiz, completed: attempts.some(a => a.score === 100) }, noop, fixedQuiz]);
      }
      if (p.endsWith('/preview-check')) {
        posts.push(['preview', req.postDataJSON().answers]);
        return reply({ score: 100 });
      }
      if (p.endsWith('/quizzes/503/attempts') && req.method() === 'GET') return reply([]);
      if (p.endsWith('/quizzes/501/attempts')) {
        if (req.method() === 'GET') return reply([...attempts].reverse());
        const { answers } = req.postDataJSON();
        posts.push(['real', answers]);
        if (failNext) {
          failNext = false;
          return reply({ detail: 'Тестовая ошибка сети' }, 503);
        }
        const score = JSON.stringify(answers) === JSON.stringify(expected) ? 100 : 0;
        const attempt = { id: attempts.length + 1, item_id: quiz.id, score, answers };
        attempts.push(attempt);
        return reply(attempt);
      }
      return reply({});
    });

    const text = value => page.getByText(value, { exact: true });
    const check = (number, position) => page.getByRole('checkbox', { name: `Вариант ${number}.${position}`, exact: true });
    const positions = () => page.getByText(/^Вариант \d\.\d$/).allTextContents();
    const answer = page.getByLabel('Ваш ответ', { exact: true });
    const submit = page.getByRole('button', { name: 'Отправить', exact: true });
    const authoredOrder = studentQuestions.flatMap(q => q.options.map(option => option.text));
    const courseUrl = origin + '/courses/' + courseId;
    const quizUrl = courseUrl + '?item=501';

    await page.goto(quizUrl);
    await text('Лучший результат: 25%').waitFor();
    const first = await positions();
    assert.notDeepEqual(first, authoredOrder, 'порядок вариантов реально изменён');
    assert.deepEqual([...first].sort(), [...authoredOrder].sort(), 'ни один вариант не изменён и не потерян');
    await page.reload();
    await check(1, 1).waitFor();
    assert.deepEqual(await positions(), first, 'без отправки порядок переживает перезагрузку');
    await check(1, 1).check();
    await check(2, 1).check();
    await check(3, 1).check();
    await check(3, 4).check();
    await answer.fill('лес');
    assert.deepEqual(await positions(), first, 'порядок не меняется при выборе и вводе');

    failNext = true;
    await submit.click();
    await text('Тестовая ошибка сети').waitFor();
    assert.equal(attempts.length, 1);
    assert.deepEqual(await positions(), first);
    assert.equal(await check(1, 1).isChecked(), true);
    assert.equal(await answer.inputValue(), 'лес');

    const beforeRefresh = treeReads;
    await submit.click();
    await text('Результат: 100% правильных ответов').waitFor();
    assert.deepEqual(posts.slice(0, 2), [['real', expected], ['real', expected]]);
    assert.equal(attempts[0], previousFailed);
    assert.equal(attempts.length, 2);
    assert.deepEqual(await positions(), first, 'результат остаётся рядом с тем же порядком');
    assert.equal(await check(1, 1).isDisabled(), true);
    await page.locator('[data-testid="CheckCircleIcon"]').waitFor();
    assert(treeReads > beforeRefresh, 'дерево и прогресс перечитываются после отправки');

    await page.getByRole('button', { name: 'Пройти ещё раз', exact: true }).click();
    const second = await positions();
    for (let offset = 0; offset < first.length; offset += 4) {
      assert.notDeepEqual(first.slice(offset, offset + 4), second.slice(offset, offset + 4));
    }
    assert.equal(await check(1, 1).isChecked(), false);
    assert.equal(await answer.inputValue(), '');
    assert.equal(attempts.length, 2, 'начало повтора само по себе не сохраняет попытку');
    await page.reload();
    await check(1, 1).waitFor();
    assert.deepEqual(await positions(), second, 'новый порядок стабилен и после перезагрузки');
    await check(1, 1).check();
    await check(2, 1).check();
    await check(3, 1).check();
    await check(3, 4).check();
    await answer.fill('лес');
    await submit.click();
    await text('Результат: 100% правильных ответов').waitFor();
    assert.deepEqual(posts.at(-1), ['real', expected], 'та же оценка при новых позициях');
    assert.equal(attempts.length, 3);
    await text('Пробная теория').click();
    await text('Содержимое контрольной карточки').waitFor();
    await text('Пробный тест').click();
    await check(1, 1).waitFor();
    assert.notDeepEqual(await positions(), second, 'после возврата видна новая попытка без старой отметки');
    assert.equal(await check(1, 1).isChecked(), false);

    await page.goto(courseUrl + '?item=503');
    await page.getByRole('checkbox', { name: 'A и B', exact: true }).waitFor();
    assert.deepEqual(await page.locator('label:has(input[type=checkbox])').allTextContents(),
      ['Синий', 'Красный', 'A и B', 'Другой'], 'позиционная ссылка сохраняет исходный порядок');

    await page.goto(origin + '/courses/29?item=501');
    await check(1, 1).waitFor();
    assert.deepEqual(await positions(), authoredOrder, 'другие курсы сохраняют авторский порядок');
    await page.goto(courseUrl + '/preview?item=501');
    await check(1, 1).waitFor();
    assert.deepEqual(await positions(), authoredOrder, 'предпросмотр оставляет авторский порядок');
    await check(1, 1).check();
    await check(2, 1).check();
    await check(3, 1).check();
    await check(3, 4).check();
    await answer.fill('лес');
    await submit.click();
    await text('Результат: 100% правильных ответов').waitFor();
    assert.deepEqual(posts.at(-1), ['preview', expected]);
    assert.equal(attempts.length, 3, 'предпросмотр не создаёт попытку');
    assert.deepEqual(errors, []);
    console.log('PASS quiz course ' + courseId + ': stable order, retry, index mapping, score/progress, text/multiple choice, preview/other course');
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
