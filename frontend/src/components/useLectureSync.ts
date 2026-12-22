import { useEffect, useRef, useState } from 'react';
import type { Answer } from '../utils/interactiveLectureFormat';

// A student's working state, not an official grade or completion. The server
// derives correctness from its own lesson definition before reporting it.
export type Progress = {
  answers: Record<string, Answer>; attempts: Record<string, number>; hints: Record<string, number>;
  checkedAnswers?: Record<string, Answer>; mistakes?: Record<string, Answer>;
  passed: Record<string, boolean>; examVariant: number; examScore: number | null;
  examMiss: string[]; examFinished: boolean; history: {variant:number;score:number}[];
  projectDraft: string; rubric:number[]; studio?:unknown;
  studioAttempts?:Record<string,number>; studioMistakes?:Record<string,unknown>;
};
export const emptyProgress = (): Progress => ({answers:{},attempts:{},hints:{},passed:{},checkedAnswers:{},mistakes:{},examVariant:0,examScore:null,examMiss:[],examFinished:false,history:[],projectDraft:'',rubric:[],studio:null,studioAttempts:{},studioMistakes:{}});
export type SyncStatus = 'loading' | 'saving' | 'saved' | 'offline' | 'conflict' | 'rejected' | 'local' | 'preview';
type Base = {revision:string;generation:number};
type Cache = {state:Progress;base:Base|null;dirty:boolean;legacy?:boolean};
type Remote = {learner_id:number;revision:string;course_version_id:number;generation:number;updated_at:string|null;state:Progress|null};
const MAX=195_000;
const object=(v:unknown):v is Record<string,unknown>=>!!v&&typeof v==='object'&&!Array.isArray(v);
function progress(v:unknown):Progress|null {
  if(!object(v)||!object(v.answers)||!object(v.attempts)||!object(v.hints)||!object(v.passed)||!Array.isArray(v.history)||!Array.isArray(v.rubric)||typeof v.projectDraft!=='string')return null;
  return {...emptyProgress(),...v} as Progress;
}
function cacheRead(key:string|null):Cache {
  if(key)try {
    const raw=localStorage.getItem(key+':sync');
    if(raw&&raw.length<210000){const c=JSON.parse(raw);const state=progress(c.state);if(state&&typeof c.dirty==='boolean'&&(c.base===null||(typeof c.base?.revision==='string'&&Number.isInteger(c.base?.generation)&&c.base.generation>=0)))return {state,base:c.base,dirty:c.dirty};}
    const old=localStorage.getItem(key);if(old&&old.length<210000){const state=progress(JSON.parse(old));if(state)return {state,base:null,dirty:true,legacy:true};}
  }catch{/* malformed/inaccessible old cache */}
  return {state:emptyProgress(),base:null,dirty:false};
}
function cacheWrite(key:string|null,cache:Cache):boolean {
  if(!key)return true;
  try {const raw=JSON.stringify(cache);if(raw.length>210000)return false;localStorage.setItem(key+':sync',raw);return true;}catch{return false;}
}
function canonical(v:unknown):unknown {
  if(Array.isArray(v))return v.map(canonical);
  if(object(v))return Object.fromEntries(Object.keys(v).sort().map(k=>[k,canonical(v[k])]));
  return v;
}
const same=(a:Progress,b:Progress)=>JSON.stringify(canonical(a))===JSON.stringify(canonical(b));
async function sha256(content:string) {
  const bytes=new TextEncoder().encode(content);
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  return Array.from(new Uint8Array(hash),b=>b.toString(16).padStart(2,'0')).join('');
}
class SyncError extends Error {constructor(readonly status:number){super(String(status));}}
async function call(itemId:number,signal:AbortSignal,body?:object):Promise<Remote> {
  const request=new AbortController();const onAbort=()=>request.abort();
  if(signal.aborted)request.abort();else signal.addEventListener('abort',onAbort,{once:true});
  const timeout=setTimeout(()=>request.abort(),15000);
  try {
    const encoded=body?JSON.stringify(body):undefined;
    const response=await fetch(`/api/courses/interactive/${itemId}/progress`,{credentials:'include',signal:request.signal,cache:'no-store',...body?{method:'PUT',headers:{'Content-Type':'application/json'},body:encoded,keepalive:new TextEncoder().encode(encoded!).length<60000}:{}});
    if(!response.ok)throw new SyncError(response.status);
    const data=await response.json() as Remote;
    if(!data||typeof data.revision!=='string'||!Number.isInteger(data.generation)||data.generation<0||!Number.isInteger(data.learner_id)||!Number.isInteger(data.course_version_id)||(data.state!==null&&!progress(data.state)))throw new SyncError(502);
    return data;
  }finally{clearTimeout(timeout);signal.removeEventListener('abort',onAbort);}
}

// One mounted runtime is one authenticated learner / exact item / revision.
// Local writes precede network writes. Serialize CAS writes and never silently
// adopt a remote generation for a conflicting dirty local draft.
export function useLectureSync({key,itemId,userId,content,preview,enabled}:{key:string|null;itemId:number;userId:number|null;content:string;preview:boolean;enabled:boolean}) {
  const initial=useRef<Cache>(cacheRead(key));
  const [p,setP]=useState(initial.current.state);
  const [status,setStatus]=useState<SyncStatus>(preview?'preview':enabled?'loading':'local');
  const [localOK,setLocalOK]=useState(true);
  const cache=useRef(initial.current), active=useRef(false), busy=useRef(false), blocked=useRef(false);
  const timer=useRef<ReturnType<typeof setTimeout>|null>(null), abort=useRef<AbortController|null>(null), seq=useRef(0), epoch=useRef(0);
  const revision=useRef<string|null>(null), base=useRef<Base|null>(initial.current.base);
  const clear=()=>{if(timer.current){clearTimeout(timer.current);timer.current=null;}};
  const write=(state:Progress,dirty:boolean,nextBase=base.current)=>{
    cache.current={state,dirty,base:nextBase};setLocalOK(cacheWrite(key,cache.current));
  };
  const schedule=(delay=400)=>{if(!enabled||!active.current||blocked.current)return;clear();timer.current=setTimeout(()=>{timer.current=null;void flush();},delay);};
  const fail=(e:unknown)=>{if(!active.current)return;if(e instanceof SyncError&&[401,403,404,409].includes(e.status)){blocked.current=true;setStatus('conflict');}else if(e instanceof SyncError&&[413,422].includes(e.status)){blocked.current=true;setStatus('rejected');}else{blocked.current=true;setStatus('offline');}};
  const verify=(r:Remote)=>{if(r.learner_id!==userId||r.revision!==revision.current)throw new SyncError(409);};
  async function flush(){
    if(!enabled||!active.current||busy.current||blocked.current||!cache.current.dirty||!base.current)return;
    busy.current=true;clear();setStatus('saving');const n=seq.current,sent=cache.current.state;const b=base.current, run=epoch.current; // An already-sent CAS remains scoped to its exact authenticated learner/item. No new request is sent on unmount.
    const signal=new AbortController().signal;
    try {
      if(new TextEncoder().encode(JSON.stringify(sent)).length>MAX)throw new SyncError(413);
      const r=await call(itemId,signal,{...b,learner_id:userId,state:sent});
      if(!active.current||run!==epoch.current)return;verify(r);if(r.state===null||r.generation<=b.generation)throw new SyncError(502);
      const next=progress(r.state)!;base.current={revision:r.revision,generation:r.generation};
      if(seq.current===n){setP(next);write(next,false);setStatus('saved');}
      else{write(cache.current.state,true);setStatus('saving');}
    }catch(e){if(run===epoch.current)fail(e);}finally{if(run===epoch.current){busy.current=false;if(active.current&&!blocked.current&&cache.current.dirty)schedule(0);}}
  }
  async function load(discard=false){
    if(!enabled||!active.current||busy.current)return;busy.current=true;clear();blocked.current=true;setStatus('loading');const run=epoch.current, signal=abort.current!.signal;
    try{
      revision.current=await sha256(content);if(!active.current||run!==epoch.current)return;
      const r=await call(itemId,signal);if(!active.current||run!==epoch.current)return;verify(r);
      const nextBase={revision:r.revision,generation:r.generation};const current=cache.current,remote=progress(r.state);
      if(discard&&key&&current.dirty){try{localStorage.setItem(key+':conflict-backup',JSON.stringify(current));}catch{setLocalOK(false);setStatus('conflict');return;}}
      if(!discard&&current.dirty){
        const sameBase=current.base?.revision===r.revision&&current.base.generation===r.generation;
        if(remote&&same(current.state,remote)){base.current=nextBase;write(remote,false);setP(remote);}
        else if(sameBase||(!remote&&r.generation===0&&!current.base)) {base.current=nextBase;write(current.state,true);}
        else if(current.legacy&&remote&&seq.current===0){ // unversioned pre-sync cache: never replace saved server data
          if(key)try{localStorage.setItem(key+':conflict-backup',JSON.stringify(current));}catch{/* preserve original legacy key */}
          base.current=nextBase;write(remote,false);setP(remote);
        }
        else{setStatus('conflict');return;}
      }else{const next=remote||emptyProgress();base.current=nextBase;write(next,false);setP(next);}
      blocked.current=false;setStatus(cache.current.dirty?'saving':'saved');
    }catch(e){if(run===epoch.current)fail(e);}finally{if(run===epoch.current){busy.current=false;if(active.current&&!blocked.current&&cache.current.dirty)schedule(0);}}
  }
  useEffect(()=>{
    active.current=true;epoch.current++;busy.current=false;abort.current=new AbortController();if(enabled)void load();
    const retry=()=>{if(enabled&&blocked.current)void load();};
    window.addEventListener('online',retry);
    return ()=>{active.current=false;epoch.current++;clear();abort.current?.abort();window.removeEventListener('online',retry);};
    // Runtime has a key that includes the authenticated user/item/content.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[]);
  const persist=(next:Progress,immediate=false)=>{
    seq.current++;setP(next);write(next,true);if(!enabled)return;
    if(blocked.current)return;setStatus('saving');if(immediate){clear();void flush();}else schedule();
  };
  const download=()=>{
    const blob=new Blob([JSON.stringify(cache.current.state,null,2)],{type:'application/json'});const url=URL.createObjectURL(blob);
    const a=document.createElement('a');a.href=url;a.download=`codelab-practice-${itemId}.json`;a.click();URL.revokeObjectURL(url);
  };
  return {p,persist,status,localOK,saveNow:()=>{clear();void flush();},retry:()=>void load(),reload:()=>void load(true),download};
}
