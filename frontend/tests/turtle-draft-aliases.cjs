// Run after npm run build on both projects. TURTLE_DIST points to the built Turtle editor.
const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('playwright-core');

const codelab = 'https://codelab.tirskix.space';
const turtle = 'https://turtle.tirskix.space';
const makeItems = (practiceId, projectId, practiceAliases = [], projectAliases = []) => [
  { id: practiceId, title: 'Turtle practice', type: 'turtle_task', unlocked: true, children: [],
    steps: [{ title: 'Draw', content: 'Draw a line', assets: [] }], turtle_draft_aliases: practiceAliases },
  { id: projectId, title: 'Turtle project', type: 'project', embed_editor: 'turtle', unlocked: true,
    children: [], turtle_draft_aliases: projectAliases },
];
let tree = makeItems(110, 120);
const attempt = { id: 700, status: 'draft', files: [] };
const posts = [];

(async () => {
  assert(process.env.TURTLE_DIST, 'Set TURTLE_DIST to the built Turtle editor');
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(7500);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      const p = url.pathname;
      const asset = p.startsWith('/assets/') || p.startsWith('/vendor/') ? '.' + p : 'index.html';
      if (url.origin === turtle) {
        if (url.searchParams.has('fixture')) return route.fulfill({
          contentType: 'text/html; charset=utf-8',
          body: '<p>Other fixture ready</p><script>window.parent.postMessage({type:"codelab-turtle-submit", taskId:121, code:"OTHER"}, "https://codelab.tirskix.space");</script>',
        });
        return route.fulfill({ path: path.resolve(process.env.TURTLE_DIST, asset) });
      }
      if (url.origin !== codelab) return route.abort();
      if (!p.startsWith('/api/')) return route.fulfill({ path: path.resolve(__dirname, '../dist', asset) });
      const reply = json => route.fulfill({ json });
      if (p.endsWith('/auth/me')) return reply({ id: 9, role: 'student', full_name: 'Synthetic Student' });
      if (p.endsWith('/tree') || p.endsWith('/preview-tree')) return reply(tree);
      if (p.endsWith('/step-checks')) return reply({ checks: [true] });
      if (p.endsWith('/submission')) return reply(attempt);
      if (p.endsWith('/files') || p.endsWith('/submit')) {
        posts.push({ path: p, body: req.postDataBuffer()?.toString() });
        return reply({ ...attempt, status: 'submitted' });
      }
      return reply({});
    });

    const match = page.locator('iframe[title="Черепашка"]');
    const frame = page.frameLocator('iframe[title="Черепашка"]');
    const textInput = frame.locator('.cm-content');
    const open = async (id, preview = false) => {
      await page.goto(codelab + '/courses/28' + (preview ? '/preview' : '') + '?item=' + id);
      await textInput.waitFor();
      return new URL(await match.getAttribute('src')).searchParams;
    };
    const practiceText = 'print("PRACTICE DRAFT")';
    const projectText = 'print("PROJECT DRAFT")';

    let params = await open(110);
    assert.equal(params.get('task'), '110');
    assert.equal(params.get('draft_aliases'), null);
    await textInput.fill(practiceText);
    params = await open(120);
    assert.equal(params.get('task'), '120');
    assert.equal(params.get('project'), '1');
    await textInput.fill(projectText);

    // Re-publish: the original browser data is left on the previous IDs.
    tree = makeItems(111, 121, [110, 109], [120, 119]);
    params = await open(111);
    assert.equal(params.get('task'), '111');
    assert.equal(params.get('draft_aliases'), '110,109');
    assert.equal(await textInput.innerText(), practiceText);
    params = await open(121);
    assert.equal(params.get('task'), '121');
    assert.equal(params.get('project'), '1');
    assert.equal(params.get('draft_aliases'), '120,119');
    assert.equal(await textInput.innerText(), projectText);

    // A previous ID is valid as a storage alias only, not for submission.
    await textInput.evaluate(() => {
      window.parent.postMessage({ type: 'codelab-turtle-submit', taskId: 120, code: 'OLD' }, 'https://codelab.tirskix.space');
    });
    await page.evaluate(() => {
      const other = document.createElement('iframe');
      other.id = 'other-turtle';
      other.src = 'https://turtle.tirskix.space/?fixture=another';
      document.body.append(other);
    });
    await page.frameLocator('#other-turtle').getByText('Other fixture ready').waitFor({ state: 'attached' });
    await frame.getByRole('button', { name: /Сдать проект/ }).click();
    await frame.getByText('Проект отправлен на проверку тренеру.', { exact: true }).waitFor();
    assert.deepEqual(posts.map(post => post.path), [
      '/api/projects/items/121/files', '/api/projects/submissions/700/submit',
    ]);
    assert(posts[0].body.includes('turtle_project_121.py'));
    assert(posts[0].body.includes(projectText));
    const numericSubmit = page.waitForRequest(req => req.method() === 'POST'
      && req.url() === codelab + '/api/projects/items/121/files');
    await textInput.evaluate(() => {
      window.parent.postMessage({ type: 'codelab-turtle-submit', taskId: 121, code: 'print("NUMERIC")' }, 'https://codelab.tirskix.space');
    });
    assert((await numericSubmit).postDataBuffer().toString().includes('NUMERIC'));

    params = await open(111, true);
    assert.equal(params.get('draft_aliases'), null, 'preview does not pass storage aliases');
    assert.deepEqual(errors, []);
    console.log('PASS Codelab + Turtle: keep practice/project drafts after republish, submit only current ID, no preview aliases');
  } finally {
    await browser.close();
  }
})().catch(err => { console.error(err); process.exitCode = 1; });
