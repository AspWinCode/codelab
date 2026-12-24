const { chromium }=require(process.env.PLAYWRIGHT_MODULE||'playwright-core');
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const origin='http://localhost:5174';
const visual='<!-- codelab-visual-html:v1 -->\n<section class="vl-section"><h2>Lazy visual</h2><p>Only here.</p></section>';
const lecture=fs.readFileSync(path.join(__dirname,'../../content/vpr7-02-prototype/lesson-02-practice.clesson'),'utf8');
(async()=>{const browser=await chromium.launch({executablePath:process.env.CHROME,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});try{
 const page=await browser.newPage({viewport:{width:1440,height:950}}),errors=[],requests=[],positions=[],complete=new Set();
 let treeMode='pending',detailError=false,slowId=0,releaseTree,releaseDetail;
 const leaf=(id,title,content,type='theory',extra={})=>({id,title,content,type,description:null,children:[],unlocked:true,completed:complete.has(id),is_required:true,...extra});
 const full=()=>[leaf(1,'Visual lesson',visual),leaf(2,'Second lesson','<h3>Second body</h3>'),leaf(3,'Interactive lesson',lecture),leaf(4,'Quiz material',null,'quiz',{quiz_questions:[{text:'Quiz question',kind:'choice',options:[{text:'A',correct:false},{text:'B',correct:false}]}]}),leaf(5,'Project material','<h3>Project instructions</h3>','project'),leaf(6,'Locked','<p>never</p>','theory',{unlocked:false}),...Array.from({length:459},(_,i)=>leaf(i+7,`Synthetic ${i}`,'<p>unrequested</p>'))];
 const outline=()=>full().map(x=>({...x,content:null,steps:null,quiz_questions:null,oge_answer:null,is_lean:true}));
 page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',async r=>{const u=new URL(r.request().url()),q=u.pathname;if(u.origin!==origin)return r.abort();
  if(!q.startsWith('/api/')){const f=path.join(__dirname,'../dist',q.startsWith('/assets/')?q:'index.html');return fs.existsSync(f)?r.fulfill({path:f}):r.fulfill({status:404,body:''});}
  const reply=(json,status=200)=>r.fulfill({json,status});requests.push([q,u.search]);
  if(q.endsWith('/auth/me'))return reply({id:9,role:'student',full_name:'TEST',groups:[],directions:[]});
  if(q.endsWith('/tree')){assert.equal(u.search,'?lean=true');if(treeMode==='pending'){await new Promise(ok=>releaseTree=ok);return reply(outline());}if(treeMode==='error')return reply({detail:'tree offline'},503);if(treeMode==='empty')return reply([]);return reply(outline());}
  if(q.endsWith('/preview-tree'))return reply(full());
  const match=q.match(/\/items\/(\d+)\/student$/);if(match){const id=Number(match[1]);if(id===slowId){await new Promise(ok=>releaseDetail=ok);try{return await reply(full().find(x=>x.id===id));}catch{return;}}if(detailError&&id===2)return reply({detail:'material offline'},503);return reply(full().find(x=>x.id===id));}
  if(q.endsWith('/last-position')){positions.push(r.request().postDataJSON().item_id);return reply({});}
  if(q.endsWith('/complete')){complete.add(Number(q.match(/items\/(\d+)/)[1]));return reply({});}
  if(q.endsWith('/interactive/state'))return reply({});
  if(q.includes('/interactive'))return reply({learner_id:9,revision:'',course_version_id:1,generation:0,version:0,state:null});
  if(q.includes('/project'))return reply({id:900,learning_item_id:5,attempt_number:1,status:'draft',submitted_at:null,reviewed_at:null,score:null,review_comment:null,due_at:null,is_overdue:false,files:[],history:[]});if(q.includes('/quiz'))return reply([]);return reply({});
 });
 await page.goto(origin+'/courses/1?item=1',{waitUntil:'domcontentloaded'});
 await page.getByText('Загружаем содержание курса…',{exact:true}).waitFor();while(!releaseTree)await page.waitForTimeout(20);treeMode='ready';releaseTree();
 const v=page.getByTestId('visual-lecture');await v.waitFor();assert.equal(await page.locator('.MuiDrawer-paper .MuiListItemButton-root').count(),465);assert.equal(requests.filter(([q])=>q.endsWith('/student')).length,1);assert.equal(requests.filter(([q])=>q.endsWith('/tree')).length,1);
 await page.getByRole('button',{name:'Дальше',exact:true}).click();await page.getByText('Second body',{exact:true}).waitFor();assert(complete.has(1));assert.equal(requests.filter(([q])=>q.endsWith('/tree')).length,2);
 const sidebar=page.locator('.MuiDrawer-paper');await sidebar.getByText('Visual lesson',{exact:true}).click();await v.waitFor();assert.equal(requests.filter(([q])=>q.endsWith('/tree')).length,2);
 detailError=true;await sidebar.getByText('Second lesson',{exact:true}).click();await page.getByText('material offline',{exact:true}).waitFor();detailError=false;await page.getByRole('button',{name:'Повторить',exact:true}).click();await page.getByText('Second body',{exact:true}).waitFor();
 slowId=1;await sidebar.getByText('Visual lesson',{exact:true}).click();await page.getByText('Загружаем материал…',{exact:true}).waitFor();while(!releaseDetail)await page.waitForTimeout(20);await sidebar.getByText('Second lesson',{exact:true}).click();await page.getByText('Second body',{exact:true}).waitFor();releaseDetail();await page.waitForTimeout(200);assert(await page.getByText('Second body',{exact:true}).isVisible());slowId=0;
 assert.equal(await sidebar.getByText('Locked',{exact:true}).locator('..').locator('..').getAttribute('aria-disabled'),'true');
 await sidebar.getByText('Quiz material',{exact:true}).click();await page.getByText('1. Quiz question',{exact:true}).waitFor();
 await sidebar.getByText('Project material',{exact:true}).click();await page.getByText('Project instructions',{exact:true}).waitFor();
 await sidebar.getByText('Interactive lesson',{exact:true}).click();await page.getByTestId('files-workshop-project').waitFor();
 treeMode='error';await page.goto(origin+'/courses/1');await page.getByText('tree offline',{exact:true}).waitFor();treeMode='empty';await page.getByRole('button',{name:'Повторить',exact:true}).click();await page.getByText(/В курсе пока нет доступных опубликованных материалов/).waitFor();treeMode='ready';await page.getByRole('button',{name:'Проверить снова',exact:true}).click();await v.waitFor();
 const previousDetails=requests.filter(([q])=>q.endsWith('/student')).length;const previousPositions=positions.length;await page.goto(origin+'/courses/1/preview?item=1');await v.waitFor();assert.equal(requests.filter(([q])=>q.endsWith('/student')).length,previousDetails);assert.equal(positions.length,previousPositions);assert.deepEqual(errors,[]);
 console.log('PASS lean outline 465 nodes; one detail on initial; no tree on ordinary click; loading, empty, retry, race, completion, quiz, project, interactive, legacy preview');
}finally{await browser.close()}})().catch(e=>{console.error(e);process.exit(1)});
