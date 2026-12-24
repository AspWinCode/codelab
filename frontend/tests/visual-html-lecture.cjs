
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const marker = '<!-- codelab-visual-html:v1 -->';
const lesson = fs.readFileSync(path.join(__dirname, '../../content/vpr7-02-prototype/lesson-02-visual.html'), 'utf8');
const png = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aGEUAAAAASUVORK5CYII=';
const attack = '<div class="vl-card MuiButton-root" style="background:url(https://evil.invalid/css)" id="hostile" onclick="window.__owned=true">Безопасный текст</div>'+
  '<script>window.__owned=true</script><img src="https://evil.invalid/img" srcset="https://evil.invalid/srcset" onerror="window.__owned=true">'+
  '<svg onload="window.__owned=true"></svg><iframe src="https://evil.invalid/frame"></iframe><style>@import "https://evil.invalid/style";</style>'+
  '<a href="javascript:window.__owned=true">Текст ссылки</a><img src="data:image/svg+xml;base64,PHN2Zz4="><img src="data:image/png;base64,PHN2Zz4=">'+
  '<img src="'+png+'" alt="Растровое изображение" onload="window.__owned=true">';
const origin = 'http://localhost:5174';
(async()=>{
 const browser=await chromium.launch({executablePath:process.env.CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
 try {
  const page=await browser.newPage({viewport:{width:1440,height:900}}); page.setDefaultTimeout(20000);
  const external=[],errors=[],writes=[];
  page.on('request', r=>{if(r.url().includes('evil.invalid'))external.push(r.url())});
  page.on('pageerror', e=>errors.push(e.message));
  const rows=()=>[
    {id:1,type:'theory',title:'Программы и типы файлов (тест)',unlocked:true,children:[],content:marker+'\n'+lesson.replace('</body>',attack+'</body>'),completed:writes.some(w=>w.endsWith('/complete'))},
    {id:2,type:'theory',title:'Старый обычный материал',unlocked:true,children:[],content:'<h3>Старое содержание</h3><p>Обычная теория.</p>',completed:false},
  ];
  await page.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url()),p=u.pathname;
    if(u.origin!==origin)return r.abort();
    if(!p.startsWith('/api/')){const f=path.join(__dirname,'../dist',p.startsWith('/assets/')?p:'index.html');return fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404,body:''});}
    const reply=(json,status=200)=>r.fulfill({json,status});
    if(p.endsWith('/auth/me'))return reply({id:11,role:'student',groups:[],full_name:'Тест',directions:[]});
    if(p.endsWith('/unread-count'))return reply({count:0});
    if(p.endsWith('/notifications'))return reply([]);
    if(p.endsWith('/tree')||p.endsWith('/preview-tree'))return reply(rows());
    if(req.method()!=='GET')writes.push(p);
    return reply({});
  });
  await page.goto(origin+'/courses/1?item=1');
  const view=page.getByTestId('visual-lecture'); await view.waitFor();
  assert.equal(await view.locator('.vl-section').count(),5);
  assert(await view.locator('.vl-hero').evaluate(el=>getComputedStyle(el).backgroundImage.startsWith('linear-gradient')));
  assert.equal(await view.locator('.vl-grid').first().evaluate(el=>getComputedStyle(el).display),'grid');
  for(const name of ['01. Что ты научишься делать','02. Компьютер без программ','03. Файлы, имена и расширения','04. Почему нельзя просто изменить расширение','05. Как это выглядит в настоящей работе','06. Перед лабораторией'])
    assert(await view.getByRole('heading',{name,exact:true}).isVisible());
  assert.equal(await view.locator('script,style,svg,iframe,[onclick],[onload],[onerror],[style],[id],.MuiButton-root,img[src^="https:"],img[src^="data:image/svg"],a[href]').count(),0);
  assert.equal(await view.locator('img[src^="data:image/png"]').count(),1);
  assert.equal(await page.evaluate(()=>window.__owned),undefined);
  assert.deepEqual(external,[]);
  for(const width of [320,768,1440]){
    await page.setViewportSize({width,height:900});
    const dim=await view.evaluate(e=>({w:e.clientWidth,s:e.scrollWidth}));
    assert(dim.s<=dim.w+2,JSON.stringify({width,...dim}));
  }
  assert.equal(await page.getByTestId('lecture-sync').count(),0);
  assert.equal(await page.locator('[data-question]').count(),0);
  await page.getByRole('button',{name:'Дальше',exact:true}).click();
  await page.getByText('Старое содержание',{exact:true}).waitFor();
  assert.equal(writes.filter(p=>p.endsWith('/items/1/complete')).length,1);
  assert.equal(writes.filter(p=>p.includes('/interactive/')).length,0);
  assert.equal(await page.getByTestId('visual-lecture').count(),0);
  assert(await page.getByText('Обычная теория.',{exact:true}).isVisible());
  await page.goto(origin+'/courses/1/preview?item=1');
  await view.waitFor();
  const prior=writes.length;
  await page.getByRole('button',{name:'Дальше',exact:true}).click();
  await page.getByText('Старое содержание',{exact:true}).waitFor();
  assert.equal(writes.length,prior);
  assert.deepEqual(errors,[]);
  assert.deepEqual(external,[]);
  console.log('PASS visual HTML: six sections, branded cards/grids, 320/768/1440, ordinary theory completion, draft preview no writes, legacy material, direct hostile payload sanitized/no requests.');
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exit(1)});
