import { useMemo, useState } from 'react';
import { Alert, Box, Button, Checkbox, FormControlLabel, LinearProgress, Paper, Radio, Stack, TextField, Typography } from '@mui/material';
import createDOMPurify from 'dompurify';
import AudioStudioProject, { studioProgress } from './AudioStudioProject';

import { isInteractiveLecture, parseInteractiveLecture, type Answer, type Question, type Lesson } from '../utils/interactiveLectureFormat';
export {isInteractiveLecture, parseInteractiveLecture} from '../utils/interactiveLectureFormat';
type Progress = { answers: Record<string, Answer>; attempts: Record<string, number>; hints: Record<string, number>; passed: Record<string, boolean>; examVariant: number; examScore: number | null; examMiss: string[]; examFinished: boolean; history: {variant:number;score:number}[]; projectDraft: string; rubric:number[]; studio?:unknown };
const empty = (): Progress => ({answers:{},attempts:{},hints:{},passed:{},examVariant:0,examScore:null,examMiss:[],examFinished:false,history:[],projectDraft:'',rubric:[]});
const index=(n:unknown,size:number):n is number=>Number.isInteger(n) && Number(n)>=0 && Number(n)<size;
// Dedicated sanitizer instance: author-provided HTML cannot introduce executable
// elements, styles, external links, forms, or networked resources. Only raster
// data URLs (PNG/JPEG/WebP) are permitted. All interactive controls are trusted React.
const purifier=createDOMPurify(window);
purifier.addHook('uponSanitizeAttribute',(node,data)=>{
  if(data.attrName==='class'){data.attrValue=data.attrValue.split(/\s+/).filter(c=>['tile','grid','flow'].includes(c)).join(' ');if(!data.attrValue)data.keepAttr=false;}
  if(data.attrName==='src'&&(node.nodeName!=='IMG'||!/^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/=\r\n]+$/i.test(data.attrValue)))data.keepAttr=false;
});
const sanitize=(html:string)=>purifier.sanitize(html,{ALLOWED_TAGS:['article','section','h2','h3','h4','p','strong','b','em','i','small','ul','ol','li','div','span','aside','figure','figcaption','img','details','summary','br','hr','table','thead','tbody','tr','th','td','code','pre','blockquote'],ALLOWED_ATTR:['src','alt','class','aria-label','role','aria-hidden'],ALLOW_DATA_ATTR:false,ALLOW_ARIA_ATTR:false,FORBID_ATTR:['id','name','style','href']});
function valid(q:Question,v:Answer|undefined):boolean {
  if(q.type==='multi')return Array.isArray(v)&&v.length>0&&v.every(n=>index(n,q.options!.length))&&new Set(v).size===v.length;
  if(q.type==='match')return Array.isArray(v)&&v.length===q.prompts!.length&&v.every((n,i)=>index(n,(q.optionsByRow?.[i]||q.options!).length));
  if(q.type==='digits')return typeof v==='string'&&v.trim().length>0;
  return index(v,q.options!.length);
}
function correct(q:Question,v:Answer|undefined):boolean {
  if(!valid(q,v)) return false;
  if(q.type==='multi')return JSON.stringify([...(v as number[])].sort((a,b)=>a-b))===JSON.stringify([...(q.answer as number[])].sort((a,b)=>a-b));
  if(q.type==='match')return JSON.stringify(v)===JSON.stringify(q.answer);
  if(q.type==='digits')return (v as string).trim()===q.answer;
  return v===q.answer;
}
// Hash for progress version segregation only, not a security or authentication token.
function contentRevision(s:string){let h=2166136261;for(let i=0;i<s.length;i++)h=Math.imul(h^s.charCodeAt(i),16777619);return (h>>>0).toString(16);}
export function lectureStorageKey(userId:number|null,itemId:number,content:string,preview:boolean){
  return preview||!Number.isInteger(userId)||Number(userId)<=0?null:'codelab:interactive:v1:'+userId+':'+itemId+':'+contentRevision(content);
}
function readProgress(key:string|null):Progress {
  if(!key)return empty();
  try{const raw=localStorage.getItem(key);if(!raw||raw.length>200_000)return empty();const p=JSON.parse(raw);if(!p||typeof p.answers!=='object'||!Array.isArray(p.history)||!Array.isArray(p.rubric)||typeof p.projectDraft!=='string')return empty();return {...empty(),...p};}catch{return empty();}
}
function QuestionView({q,value,onChange,disabled=false}: {q:Question;value:Answer|undefined;onChange:(v:Answer)=>void;disabled?:boolean}){
  if(q.type==='digits')return <><ol>{q.options!.map((o,i)=><li key={i}>{o}</li>)}</ol><TextField fullWidth label="Номера по возрастанию без пробелов" inputProps={{inputMode:'numeric',maxLength:40}} value={typeof value==='string'?value:''} onChange={e=>onChange(e.target.value)} disabled={disabled}/></>;
  if(q.type==='match')return <Stack spacing={1.5}>{q.prompts!.map((prompt,i)=><label key={i} style={{display:'grid',gap:4}}>{prompt}<Box component="select" aria-label={prompt} value={Array.isArray(value)?value[i]??'':''} disabled={disabled} onChange={(e:any)=>{const a=Array.isArray(value)?[...value]:q.prompts!.map(()=>null);a[i]=e.target.value===''?null:Number(e.target.value);onChange(a);}} sx={{font:'inherit',p:1,borderRadius:1,maxWidth:'100%'}}><option value="">Выбери вариант</option>{(q.optionsByRow?.[i]||q.options!).map((o,j)=><option value={j} key={j}>{o}</option>)}</Box></label>)}</Stack>;
  return <Stack>{q.options!.map((option,i)=><FormControlLabel key={i} label={option} disabled={disabled} control={q.type==='multi'?<Checkbox checked={Array.isArray(value)&&value.includes(i)} onChange={(_,checked)=>{const a=Array.isArray(value)?value.filter(n=>n!==i):[];onChange(checked?[...a,i]:a);}}/>:<Radio checked={value===i} name={q.id} onChange={()=>onChange(i)}/>}/>)}</Stack>;
}
function Runtime({lesson,storageKey}:{lesson:Lesson;storageKey:string|null}){
  const [p,setP]=useState(()=>readProgress(storageKey));const [feedback,setFeedback]=useState<Record<string,string>>({});const [saveOK,setSaveOK]=useState(true);
  const staticHtml=useMemo(()=>({theory:sanitize(lesson.theory),guided:sanitize(lesson.guided),projectIntro:sanitize(lesson.projectIntro)}),[lesson]);
  const persist=(next:Progress)=>{setP(next);if(storageKey)try{const raw=JSON.stringify(next);if(raw.length>200_000)throw new Error('size');localStorage.setItem(storageKey,raw);setSaveOK(true);}catch{setSaveOK(false);}};
  const change=(q:Question,v:Answer,exam=false)=>{persist({...p,answers:{...p.answers,[q.id]:v},passed:exam?p.passed:{...p.passed,[q.id]:false}});setFeedback(f=>({...f,[q.id]:''}));};
  const hint=(q:Question,base=p)=>{const list=q.hints||[];if(!list.length)return;const n=Math.min((base.hints[q.id]||0)+1,list.length);persist({...base,hints:{...base.hints,[q.id]:n}});setFeedback(f=>({...f,[q.id]:'Подсказка '+n+' из '+list.length+': '+list[n-1]}));};
  const check=(q:Question)=>{const v=p.answers[q.id];if(!valid(q,v)){setFeedback(f=>({...f,[q.id]:'Сначала ответь на все части задания.'}));return;}const good=correct(q,v);const n=(p.attempts[q.id]||0)+1;const next={...p,attempts:{...p.attempts,[q.id]:n},passed:{...p.passed,[q.id]:good}};if(!good&&n>=2&&q.hints?.length){hint(q,next);return;}persist(next);setFeedback(f=>({...f,[q.id]:good?'Верно! '+(q.explain||''):'Пока неверно. Сверь условие или открой подсказку.'}));};
  const variant=lesson.exams.length&&Number.isInteger(p.examVariant)&&p.examVariant>=0?p.examVariant%lesson.exams.length:0;const exam=lesson.exams[variant]||[];const done=lesson.practice.filter(q=>p.passed[q.id]).length,projectDone=lesson.project.filter(q=>p.passed[q.id]).length;
  const submitExam=()=>{if(!exam.length||p.examFinished)return;if(exam.some(q=>!valid(q,p.answers[q.id]))){setFeedback(f=>({...f,exam:'Ответь на все задания.'}));return;}const missed=exam.filter(q=>!correct(q,p.answers[q.id]));const score=exam.length-missed.length;persist({...p,examScore:score,examMiss:missed.map(q=>q.topic||'Материал урока'),examFinished:true,history:[...p.history.slice(-99),{variant,score}]});setFeedback(f=>({...f,exam:''}));};
  const newExam=()=>{if(!lesson.exams.length)return;const nextVariant=(variant+1)%lesson.exams.length;const answers={...p.answers};lesson.exams[nextVariant].forEach(q=>delete answers[q.id]);persist({...p,answers,examVariant:nextVariant,examScore:null,examMiss:[],examFinished:false});};
  const practiceView=(q:Question)=><Paper key={q.id} component="fieldset" data-question={q.id} variant="outlined" sx={{p:2,m:0,minWidth:0}}><Typography component="legend" fontWeight={700}>{q.title}</Typography><QuestionView q={q} value={p.answers[q.id]} onChange={v=>change(q,v)}/><Stack direction="row" flexWrap="wrap" spacing={1} sx={{mt:1}}><Button variant="contained" onClick={()=>check(q)}>Проверить</Button>{!!q.hints?.length&&<Button onClick={()=>hint(q)}>Подсказка</Button>}</Stack><Typography role="status" color={p.passed[q.id]?'success.main':'text.secondary'} sx={{mt:1}}>{feedback[q.id]||(p.passed[q.id]?'Освоено. '+(q.explain||''):'')}</Typography></Paper>;
  return <Stack spacing={2} className="interactive-lecture">
    <Paper sx={{p:2,background:'linear-gradient(120deg,#211249,#5730a2,#2367a6)',color:'white'}}><Typography variant="caption">TirSkix Academy • интерактивный урок</Typography><Typography variant="h4">{lesson.title}</Typography></Paper>
    <Paper variant="outlined" sx={{p:2}}><Typography role="status">{lesson.practice.length>0&&<>Практика: {done} из {lesson.practice.length}. </>}{lesson.simulation?<>Лаборатория: {studioProgress(lesson.simulation,p.studio)} из 4. {lesson.project.length>0&&`Проект: ${projectDone} из ${lesson.project.length}.`}</>:<>Проект: {projectDone} из {lesson.project.length}.</>} {exam.length>0&&<>Контроль: {p.examFinished?p.examScore+' из '+exam.length:'не завершён'}.</>}</Typography>{lesson.practice.length>0&&<LinearProgress variant="determinate" value={100*done/lesson.practice.length}/>}<Typography variant="caption">{storageKey?(saveOK?'Ответы сохраняются в этом браузере для вашего аккаунта. Не влияют на официальную оценку.':'Не удалось сохранить ответы; они останутся только на открытой странице.'):'Предпросмотр или не подтверждён аккаунт: ответы не сохраняются.'}</Typography></Paper>
    <Paper variant="outlined" sx={{p:{xs:1.5,md:3},overflowWrap:'anywhere','& img':{maxWidth:'100%',height:'auto',display:'block',margin:'auto'},'& figure':{m:1},'& h2':{color:'#5730a2'},'& .flow':{display:'flex',flexWrap:'wrap',gap:1},'& .tile':{border:'1px solid #e2d9f6',borderRadius:2,p:1.5,flex:'1 1 144px'},'& aside':{bgcolor:'#f4efff',borderLeft:'4px solid #7045c9',p:1.5,color:'#29203f'}}}><div dangerouslySetInnerHTML={{__html:staticHtml.theory}}/><div dangerouslySetInnerHTML={{__html:staticHtml.guided}}/></Paper>
    {lesson.practice.length>0&&<><Typography variant="h5">Практика</Typography>{lesson.practice.map(practiceView)}{done===lesson.practice.length&&<Alert severity="success">Все практические задачи освоены!</Alert>}</>}
    <Typography variant="h5">Инженерный проект</Typography><Box dangerouslySetInnerHTML={{__html:staticHtml.projectIntro}}/>{lesson.simulation&&<AudioStudioProject config={lesson.simulation} value={p.studio} onChange={studio=>persist({...p,studio})}/>} {lesson.project.map(practiceView)}
    <TextField multiline minRows={3} label="Объясни своё решение (проверяет преподаватель)" value={p.projectDraft} inputProps={{maxLength:10000}} onChange={e=>persist({...p,projectDraft:e.target.value})}/>{lesson.rubric.map((r,i)=><FormControlLabel key={i} label={r} control={<Checkbox checked={p.rubric.includes(i)} onChange={(_,checked)=>persist({...p,rubric:checked?[...p.rubric,i]:p.rubric.filter(n=>n!==i)})}/>}/>)}
    {exam.length>0&&<><Typography variant="h5">Самостоятельный контроль</Typography><Typography>Новые задания без подсказок. После завершения — общий результат и темы для повторения; это не официальная оценка.</Typography>
    {exam.map(q=><Paper component="fieldset" data-question={q.id} variant="outlined" key={q.id} sx={{p:2,m:0,minWidth:0}}><Typography component="legend" fontWeight={700}>{q.title}</Typography><QuestionView q={q} value={p.answers[q.id]} disabled={p.examFinished} onChange={v=>!p.examFinished&&change(q,v,true)}/></Paper>)}
    {!p.examFinished?<Button variant="contained" onClick={submitExam}>Завершить попытку</Button>:<><Alert severity={p.examScore===exam.length?'success':'info'}>Результат: {p.examScore} из {exam.length}. {p.examMiss.length?'Повтори темы: '+[...new Set(p.examMiss)].join('; '):'Все задания решены верно!'}</Alert><Button onClick={newExam}>Новая попытка</Button></>}
    <Typography role="status">{feedback.exam||''}</Typography></>}<Button color="warning" onClick={()=>{if(window.confirm('Сбросить ответы этого урока?')){setFeedback({});persist(empty());}}}>Сбросить прогресс этого урока</Button>
  </Stack>;
}
export default function InteractiveLecture({content,itemId,userId=null,preview=false}:{content:string;itemId:number;userId?:number|null;preview?:boolean}){
  const parsed=useMemo(()=>{try{return {lesson:parseInteractiveLecture(content)}}catch(e){return {error:e instanceof Error?e.message:'Неверный формат'}}},[content]);
  const key=useMemo(()=>lectureStorageKey(userId,itemId,content,preview),[userId,itemId,content,preview]);
  if(!parsed.lesson)return <Alert severity="error">{parsed.error}</Alert>;
  // No anonymous/shared progress bucket. Wait for the authenticated identity.
  if(!preview&&!key)return <Alert severity="info">Загрузка профиля ученика…</Alert>;
  return <Runtime key={key||'preview:'+itemId+':'+contentRevision(content)} lesson={parsed.lesson} storageKey={key}/>;
}