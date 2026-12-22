// Run after npm run build with playwright-core available and CHROME pointing to Chromium.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { chromium } = require('playwright-core');

const origin = 'https://codelab.tirskix.space';
const sample = [
  '/uploads/lesson-001-module1-v1.html',
  '/uploads/snap3-v115-lecture-002-ad9b116cabb21f.html',
  '/uploads/snap3-v116-lesson-011-53673e018b5eb1.html',
].map((src, index) => ({ id: index + 1, title: 'Lecture ' + (index + 1), src: origin + src }));
const valid = process.env.SNAP_LECTURE_FIXTURE
  ? JSON.parse(fs.readFileSync(process.env.SNAP_LECTURE_FIXTURE, 'utf8'))
  : sample;
const excluded = [
  'https://example.com/uploads/snap3-v115-lecture-002-ad9b116cabb21f.html',
  origin + '/uploads/unrelated.html',
].map((src, index) => ({ id: 9000000 + index, title: 'Blocked ' + index, src }));
const items = [...valid, ...excluded].map(({ id, title, src }) => ({
  id, type: 'theory', title, unlocked: true, children: [],
  content: '<div class="html-lesson-embed"><iframe src="' + src + '" title="Lecture"></iframe></div>',
}));

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage();
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      const p = url.pathname;
      if (p === '/api/auth/me') {
        return route.fulfill({ json: { id: 99, role: 'student', groups: [], full_name: 'QA' } });
      }
      if (p === '/api/courses/27/tree') return route.fulfill({ json: items });
      if (p.startsWith('/api/')) return route.fulfill({ json: {} });
      if (p.startsWith('/uploads/')) {
        return process.env.SNAP_LECTURE_FIXTURE
          ? route.continue()
          : route.fulfill({ contentType: 'text/html', body: '<h1>Lecture body</h1>' });
      }
      return route.fulfill({
        path: p.startsWith('/assets/') ? path.join(__dirname, '../dist', p) : path.join(__dirname, '../dist/index.html'),
      });
    });
    for (const { id, title, src } of valid) {
      await page.goto(origin + '/courses/27?item=' + id, { waitUntil: 'domcontentloaded' });
      await page.getByRole('heading', { name: title, exact: true }).waitFor();
      const frame = page.locator('.html-lecture-body iframe');
      assert.equal(await frame.getAttribute('src', { timeout: 6000 }), src, title);
      await page.frameLocator('.html-lecture-body iframe').locator('h1').first().waitFor({ timeout: 12000 });
    }
    for (const { id, title } of excluded) {
      await page.goto(origin + '/courses/27?item=' + id, { waitUntil: 'domcontentloaded' });
      await page.getByRole('heading', { name: title, exact: true }).waitFor();
      assert.equal(await page.locator('.html-lecture-body iframe').count(), 0, title);
    }
    console.log(`Rendered ${valid.length} lectures; ${excluded.length} unapproved iframes remained blocked.`);
  } finally { await browser.close(); }
})().catch(err => { console.error(err); process.exitCode = 1; });
