export const INTERACTIVE_MARKER = '<!-- codelab-interactive:v1 -->';
export const isInteractiveLecture = (content?: string | null) => !!content?.startsWith(INTERACTIVE_MARKER);
export type Answer = number | string | (number | null)[] | null;
export type Question = { id: string; title: string; type: 'multi' | 'single' | 'digits' | 'match'; options?: string[]; prompts?: string[]; optionsByRow?: string[][]; answer: Answer; hints?: string[]; explain?: string; topic?: string };
export type Lesson = { title: string; theory: string; guided: string; projectIntro: string; practice: Question[]; project: Question[]; exams: Question[][]; rubric: string[] };
const strings = (v: unknown, limit=30): v is string[] => Array.isArray(v) && v.length <= limit && v.every(x=>typeof x==='string' && x.length <= 4000);
const string = (v:unknown, limit=4000):v is string=>typeof v==='string' && v.length<=limit;
const index = (n: unknown, size:number): n is number=>Number.isInteger(n) && Number(n)>=0 && Number(n)<size;
function question(q: any): q is Question {
  if (!q || typeof q.id !== 'string' || !/^[a-zA-Z0-9_-]{1,50}$/.test(q.id) || !string(q.title) || (q.hints!==undefined && !strings(q.hints,5)) || (q.explain!==undefined && !string(q.explain)) || (q.topic!==undefined && !string(q.topic))) return false;
  if(q.type==='match') {
    if(!strings(q.prompts,20)||!q.prompts.length||!(q.optionsByRow===undefined?strings(q.options,20):(Array.isArray(q.optionsByRow)&&q.optionsByRow.length===q.prompts.length&&q.optionsByRow.every((a:unknown)=>strings(a,20)))))return false;
    return Array.isArray(q.answer)&&q.answer.length===q.prompts.length&&q.answer.every((n:unknown,i:number)=>index(n,(q.optionsByRow?.[i]||q.options).length));
  }
  if(!strings(q.options,20)||q.options.length<2)return false;
  if(q.type==='single')return index(q.answer,q.options.length);
  if(q.type==='multi')return Array.isArray(q.answer)&&q.answer.length>0&&new Set(q.answer).size===q.answer.length&&q.answer.every((n:unknown)=>index(n,q.options.length));
  return q.type==='digits'&&q.options.length<=9&&typeof q.answer==='string'&&/^[1-9]{1,9}$/.test(q.answer)&&[...q.answer].every(c=>Number(c)<=q.options.length)&&[...q.answer].join('')===[...new Set(q.answer)].sort().join('');
}
export function parseInteractiveLecture(content:string):Lesson {
  if(!isInteractiveLecture(content)||content.length>8_000_000)throw new Error('Неверный формат или файл больше допустимого размера (8 МБ).');
  const data=JSON.parse(content.slice(INTERACTIVE_MARKER.length)) as Lesson;
  if(!data||!string(data.title)||!string(data.theory,7_500_000)||!string(data.guided,100_000)||!string(data.projectIntro,10_000)||!strings(data.rubric,20)||!Array.isArray(data.practice)||!data.practice.length||data.practice.length>60||!Array.isArray(data.project)||data.project.length>30||!Array.isArray(data.exams)||!data.exams.length||data.exams.length>10||data.exams.some(e=>!Array.isArray(e)||!e.length||e.length>40)) throw new Error('Проверьте структуру интерактивного урока.');
  const all=[...data.practice,...data.project,...data.exams.flat()];
  if(!all.every(question)||new Set(all.map(q=>q.id)).size!==all.length)throw new Error('Неверные вопросы или повторяющиеся идентификаторы.');
  return data;
}
