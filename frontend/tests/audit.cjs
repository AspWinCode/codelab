// Run after npm run build with playwright-core available and CHROME pointing to Chromium.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const tree = ['ege_task', 'ege_task', 'task', 'task', 'oge_task'].map((type, i) => ({
  id: i+1, type, title: 'Unit '+(i+1), unlocked: true, children: [],
  problem_revision_id: i+1, content: 'Q', oge_show_result_immediately: false,
}));
(async () => {
  const browser = await chromium.launch({executablePath: process.env.CHROME});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    const saves = [];
    let dashboardError = true;
    const origin = 'http://localhost:5174';
    await page.route('**/*', async route => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.origin !== origin) return route.abort();
      const p = url.pathname;
      if (!p.startsWith('/api/')) return route.fulfill({
        path: path.join(__dirname, '../dist', p.startsWith('/assets/') ? p : 'index.html')
      });
      const reply = (json, status=200) => route.fulfill({json, status});
      if (p.endsWith('/auth/me')) return reply({id: 1, role:'student', groups:[], full_name:'Test'});
      if (p.endsWith('/dashboard')) return dashboardError ? reply({detail:'Dashboard unavailable'},503) : reply({courses:[],recent_results:[]});
      if (p.endsWith('/unread-count')) return reply({count:1});
      if (p.endsWith('/notifications')) return reply([{id:1,title:'New',is_read:false}]);
      if (p.includes('notification-preferences') || p.endsWith('/read')) return req.method()==='PUT' ? reply({},503) : reply([{type:'deadline_approaching',enabled:true}]);
      if (p.endsWith('/items/1')) {
        if (req.method()==='PUT') { saves.push(req.postDataJSON()); await sleep(350); }
        return reply({...tree[4],id:1,oge_answer:{answer:'42'}});
      }
      if (p.endsWith('/tree')) return reply(tree);
      if (p.endsWith('/attempts')) return reply(req.method()==='POST' ? {id:3,score:100} : [{id:1,score:100},{id:2,score:0}]);
      if (p.includes('/problems/')) return reply({statement:'Problem '+p.at(-1),visible_tests:[],template_code:''});
      if (p.endsWith('/draft')) { await sleep(650); return reply({}); }
      if (p.endsWith('/run')) { await sleep(2300); return reply({stdout:'OLD OUTPUT'}); }
      if (p.endsWith('/submissions/9')) { await sleep(800); return reply({id:9,status:'done',score:100,verdict:'accepted'}); }
      if (p.endsWith('/submissions')) return reply(req.method()==='POST' ? {id:9,status:'queued'} : []);
      return reply({});
    });
    const text = s => page.getByText(s, {exact:true});
    await page.clock.install();
    await page.goto(origin+'/items/1/edit');
    const answer = page.getByLabel('Правильный ответ');
    await answer.fill('43'); await answer.blur();
    const title = page.getByLabel('Заголовок');
    await title.fill('Edited'); await title.blur();
    await text('сохранено').waitFor();
    assert.equal(saves[0].oge_answer,'43');
    assert.equal(saves.at(-1).title,'Edited');
    const count = saves.length;
    for (let i=0; i<4; i++) {
      await title.fill('Typing '+i);
      await page.clock.fastForward(4000);
    }
    await text('сохранено').waitFor();
    assert(saves.length > count);
    assert.equal(saves.at(-1).title,'Typing 3');
    assert(!('oge_answer' in saves.at(-1)));
    console.log('PASS editor answer, concurrent changes and periodic autosave');
    await page.goto(origin);
    await text('Dashboard unavailable').waitFor();
    dashboardError=false;
    await text('Повторить').click();
    await text('Пока нет назначенных курсов.').waitFor();
    await page.getByLabel('Уведомления').click();
    await text('New').click();
    await page.getByText('Не удалось обновить уведомления').waitFor();
    const checkbox = page.getByRole('checkbox');
    await checkbox.click();
    await page.getByText('Не удалось обновить уведомления').waitFor();
    assert(await checkbox.isChecked());
    console.log('PASS dashboard retry and failed notifications');
    await page.goto(origin+'/courses/1?item=1');
    await page.getByLabel('Ответ',{exact:true}).fill('42');
    assert.equal(await page.locator('input[type=file]').count(),0);
    await text('Проверить').click();
    await page.getByText('Ответ отправлен').waitFor();
    await sleep(1400);
    assert.equal(await text('История попыток').count(),0);
    assert.equal(await page.getByText('Задание ЕГЭ №1').count(),1);
    await text('Unit 5').click();
    await text('Прикрепить файл').waitFor();
    console.log('PASS deferred results and attachment visibility');
    await text('Unit 3').click();
    await text('Problem 3').waitFor();
    const editor = page.locator('.cm-content').first();
    await editor.click();
    const sent = page.waitForRequest('**/submissions/draft');
    await page.keyboard.type('aaa');
    await sent;
    await page.keyboard.type('bbb');
    await sleep(850);
    assert.equal(await page.evaluate(() => JSON.parse(localStorage.getItem('codelab:draft:1:3'))?.code),'aaabbb');
    console.log('PASS stale draft response');
    const poll = page.waitForRequest('**/submissions/9');
    await text('Запустить').click();
    await text('Отправить').click();
    await poll;
    await text('Unit 4').click();
    await text('Problem 4').waitFor();
    await sleep(1300);
    assert(await text('Problem 4').isVisible());
    assert.equal(await page.getByText('OLD OUTPUT').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS late run and poll after navigation');
  } finally { await browser.close(); }
})().catch(err => {console.error(err); process.exitCode = 1;});
