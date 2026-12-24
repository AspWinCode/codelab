export type FilesWorkshopSimulation={kind:'files-workshop-v1'; title:string; goal:string; handsOn?:true};
export type WorkshopActions={trim:number; counts:(number|null)[]; totalChecked:boolean; rotation:number; imageSaved:boolean; keyboard:boolean; renameTested:boolean};
export const newActions=():WorkshopActions=>({trim:0,counts:[null,null,null],totalChecked:false,rotation:1,imageSaved:false,keyboard:false,renameTested:false});
export type FilesWorkshopState={kind:'files-workshop-v1';apps:Record<string,string>;sort:Record<string,string>;sortChecked:boolean;prediction:string;firstPrediction:string;conversion:'original'|'renamed'|'exported';opened:boolean;exported:boolean;outgoing:string[];packageChecked:boolean;actions?:WorkshopActions};
export const applications=[['text','Текстовый редактор'],['image','Редактор изображений'],['audio','Аудиоредактор'],['sheet','Табличный редактор'],['os','Операционная система']];
export const applicationTasks=[{id:'sound',action:'Убрать лишний звук из записи',correct:'audio',result:'Появилась звуковая дорожка. Теперь можно выделить и убрать лишний звук.'},{id:'plan',action:'Подготовить таблицу выступлений',correct:'sheet',result:'Появились строки и столбцы для расписания.'},{id:'device',action:'Организовать работу подключённой клавиатуры и запуск приложений',correct:'os',result:'ОС распознаёт подключённое устройство и запускает приложения.'}];
export const imageTask={id:'poster',action:'Повернуть афишу в правильное положение',correct:'image',result:'Афиша открыта. Поверни её и сохрани.'};
export const workshopTasks=(handsOn=false)=>handsOn?[...applicationTasks,imageTask]:applicationTasks;
export const categories=[['text','Текст'],['image','Изображение'],['audio','Звук'],['sheet','Таблица'],['archive','Архив'],['video','Видео']];
export const sortFiles=[{id:'notice',name:'festival.final.docx',type:'text'},{id:'poster',name:'poster.jpg',type:'image'},{id:'intro',name:'intro.wav',type:'audio'},{id:'list',name:'participants.ods',type:'sheet'},{id:'backup',name:'backup.2026.zip',type:'archive'},{id:'video',name:'dance.mp4',type:'video'}];
export const festivalFiles=[{id:'notice',name:'notice.docx'},{id:'poster',name:'poster.png'},{id:'rehearsal',name:'rehearsal.wav'},{id:'schedule',name:'schedule.xlsx'},{id:'backup',name:'old_versions.zip'},{id:'notes',name:'notes.txt'},{id:'clip',name:'teaser.mp4'}];
export const exportedFile={id:'rehearsal-mp3',name:'rehearsal.mp3'};
export const requiredFiles=['notice','poster','schedule','rehearsal-mp3'];
export const newWorkshop=(handsOn=false):FilesWorkshopState=>({kind:'files-workshop-v1',apps:{},sort:{},sortChecked:false,prediction:'',firstPrediction:'',conversion:'original',opened:false,exported:false,outgoing:[],packageChecked:false,...handsOn?{actions:newActions()}:{} });
export const appOK=(p:FilesWorkshopState,handsOn=false)=>workshopTasks(handsOn).every(x=>p.apps[x.id]===x.correct)&&(!handsOn||!!p.actions&&p.actions.trim===3&&p.actions.totalChecked&&p.actions.counts.join(',')==='3,5,4'&&p.actions.imageSaved&&p.actions.rotation===0&&p.actions.keyboard);
export const sortOK=(p:FilesWorkshopState)=>sortFiles.every(x=>p.sort[x.id]===x.type);
export const packageOK=(p:FilesWorkshopState)=>p.exported&&p.outgoing.length===requiredFiles.length&&requiredFiles.every(x=>p.outgoing.includes(x));
export function restoreWorkshop(raw:unknown,handsOn=false):FilesWorkshopState{
 const p=newWorkshop(handsOn);if(!raw||typeof raw!=='object')return p;const s=raw as Partial<FilesWorkshopState>;if(s.kind!==p.kind)return p;
 for(const x of workshopTasks(handsOn)){const v=s.apps?.[x.id];if(v&&applications.some(a=>a[0]===v))p.apps[x.id]=v;}
 for(const x of sortFiles){const v=s.sort?.[x.id];if(v&&categories.some(a=>a[0]===v))p.sort[x.id]=v;}
 if(s.prediction==='rename'||s.prediction==='export')p.prediction=s.prediction;if(s.firstPrediction==='rename'||s.firstPrediction==='export')p.firstPrediction=s.firstPrediction;
 if(p.prediction&&p.firstPrediction&&(s.conversion==='renamed'||s.conversion==='exported'))p.conversion=s.conversion;
 if(handsOn&&s.actions&&typeof s.actions==='object'){const a=s.actions;const defaults=newActions();p.actions={trim:Number.isInteger(a.trim)&&a.trim>=0&&a.trim<=5?a.trim:0,counts:Array.isArray(a.counts)&&a.counts.length===3?a.counts.map(v=>Number.isInteger(v)&&Number(v)>=0&&Number(v)<=99?v:null):defaults.counts,totalChecked:a.totalChecked===true&&Array.isArray(a.counts)&&a.counts.join(',')==='3,5,4',rotation:Number.isInteger(a.rotation)&&a.rotation>=0&&a.rotation<=3?a.rotation:1,imageSaved:a.imageSaved===true&&a.rotation===0,keyboard:a.keyboard===true,renameTested:a.renameTested===true};}
 p.exported=s.exported===true;
 if(Array.isArray(s.outgoing))p.outgoing=[...new Set(s.outgoing.filter(x=>festivalFiles.some(f=>f.id===x)||(p.exported&&x===exportedFile.id)))];
 p.sortChecked=s.sortChecked===true&&sortOK(p);p.opened=s.opened===true&&p.conversion==='exported'&&(!handsOn||p.actions!.renameTested);p.packageChecked=s.packageChecked===true&&packageOK(p);
 return p;
}
export function workshopStages(raw:unknown,handsOn=false){const p=restoreWorkshop(raw,handsOn);return [appOK(p,handsOn),p.sortChecked,p.opened,p.packageChecked];}
export const workshopProgress=(raw:unknown,handsOn=false)=>workshopStages(raw,handsOn).filter(Boolean).length;
export const workshopReady=(raw:unknown,explanation:string)=>workshopProgress(raw,true)===4&&explanation.trim().length>=20;
