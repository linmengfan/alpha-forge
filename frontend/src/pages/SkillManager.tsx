import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { Puzzle, Plus, Save, Upload, Download } from 'lucide-react'
import { trendRequest, type SkillDefinition, type SkillEntry } from '@/lib/trendApi'

const empty:SkillDefinition={name:'',description:'',body:'',model_invocable:true,user_invocable:true,resources:{}}
const input='w-full rounded-lg border border-border bg-base px-3 py-2 text-sm outline-none focus:border-accent'
const button='rounded-lg border border-border px-3 py-2 text-xs hover:bg-elevated disabled:opacity-40'
export function SkillManager(){
  const [params]=useSearchParams(),[feedbackId,setFeedbackId]=useState<string|null>(null)
  const qc=useQueryClient(),[draft,setDraft]=useState<SkillDefinition>({...empty}),[expected,setExpected]=useState(0),[resource,setResource]=useState('{}'),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false)
  const list=useQuery({queryKey:['trend-skills'],queryFn:()=>trendRequest<{items:SkillEntry[]}>('/skills')})
  const source=params.get('feedback')
  useEffect(()=>{
    if(!source)return
    let active=true
    trendRequest<{id:string;definition:SkillDefinition;base_version:number;review_version:number;job_id:string;published_version:number|null}>(`/skill-feedback/${source}`).then(f=>{
      if(!active)return
      setDraft(f.definition);setResource(JSON.stringify(f.definition.resources,null,2));setExpected(f.base_version);setFeedbackId(f.id);setError('')
      setNotice(f.published_version?`此草稿已发布为 v${f.published_version}，仅供查看；需继续改进时请从复盘记录重新生成。`:`已载入复盘 v${f.review_version} 的改进草稿，基于 Skill v${f.base_version}。尚未发布，请核对证据和正文后保存。`)
    }).catch(e=>{if(active)setError((e as Error).message)})
    return ()=>{active=false}
  },[source])
  const versions=useQuery({queryKey:['skill-versions',draft.name,expected],queryFn:()=>trendRequest<{items:{version:number;digest:string;definition:SkillDefinition;created_at:string}[]}>(`/skills/${draft.name}/versions`),enabled:expected>0})
  const edit=(s:SkillEntry)=>{setFeedbackId(null);setDraft(s.definition);setExpected(s.version);setResource(JSON.stringify(s.definition.resources,null,2));setError('');setNotice('')}
  const reset=()=>{setFeedbackId(null);setDraft({...empty});setExpected(0);setResource('{}');setError('');setNotice('')}
  async function save(){setBusy(true);setError('');try{const resources=JSON.parse(resource);const result=await trendRequest<{version:number}>('/skills',{definition:{...draft,resources},expected_version:expected,feedback_id:feedbackId});setFeedbackId(null);setExpected(result.version);setNotice(`已发布 v${result.version}，仅影响后续新建任务`);qc.invalidateQueries({queryKey:['trend-skills']});qc.invalidateQueries({queryKey:['skill-versions']})}catch(e){setError((e as Error).message)}finally{setBusy(false)}}
  async function state(s:SkillEntry,version=s.version,enabled=!s.enabled){setError('');try{await trendRequest(`/skills/${s.name}/state`,{version,enabled,expected_version:s.version},'PUT');qc.invalidateQueries({queryKey:['trend-skills']});setNotice(enabled?`已启用 ${s.name} v${version}`:`已停用 ${s.name}`);if(draft.name===s.name){setExpected(version);const target=versions.data?.items.find(v=>v.version===version);if(target){setDraft(target.definition);setResource(JSON.stringify(target.definition.resources,null,2))}}}catch(e){setError((e as Error).message)}}
  async function imported(file?:File){if(!file)return;setFeedbackId(null);setError('');try{if(file.size>100000)throw new Error('文件最多100KB');const text=await file.text();const def=await trendRequest<SkillDefinition>('/skills/parse',{markdown:text});setDraft(def);setResource('{}');setExpected(list.data?.items.find(s=>s.name===def.name)?.version??0);setNotice('已导入编辑区，检查后保存发布')}catch(e){setError((e as Error).message)}}
  return <div className="mx-auto max-w-[1450px] p-5 space-y-5"><header className="flex justify-between gap-3 items-center"><div><h1 className="text-xl font-semibold flex gap-2 items-center"><Puzzle size={22} className="text-accent"/>Skill 管理</h1><p className="mt-1 text-xs text-muted">管理智能体的研究说明、资源与调用方式 · 每次保存生成不可变版本</p></div><Link className={button} to="/trend-chat">智能问答 →</Link></header>
    <div className="grid lg:grid-cols-[340px_minmax(0,1fr)] gap-5"><aside className="space-y-3"><div className="flex gap-2"><button className={button+' flex items-center gap-1'} onClick={reset}><Plus size={14}/>新建 Skill</button><label className={button+' flex items-center gap-1 cursor-pointer'}><Upload size={14}/>导入 SKILL.md<input type="file" accept=".md" className="hidden" aria-label="导入 Skill" onChange={e=>{imported(e.target.files?.[0]);e.target.value=''}}/></label></div>{list.error&&<p className="text-danger text-xs">{list.error.message}</p>}{list.data?.items.map(s=><article key={s.name} className={`rounded-xl border p-4 ${draft.name===s.name?'border-accent bg-accent/5':'border-border bg-surface'}`}><button onClick={()=>edit(s)} className="text-left w-full"><div className="font-medium text-sm break-all">{s.name}<span className="ml-2 text-xs text-muted">v{s.version}</span></div><p className="text-xs text-secondary mt-2 leading-5">{s.definition.description}</p></button><div className="flex justify-between items-center mt-3"><span className="text-[10px] text-muted">{s.definition.model_invocable?'模型可调用':'仅显式调用'} · {s.digest.slice(0,8)}</span><button className="text-xs text-accent" onClick={()=>state(s)}>{s.enabled?'停用':'启用'}</button></div></article>)}</aside>
    <main className="rounded-2xl border border-border bg-surface p-5 space-y-4"><div className="flex justify-between items-center"><h2 className="font-medium">{expected?`编辑 Skill · 当前 v${expected}`:'创建研究 Skill'}</h2>{expected>0&&<a href={`/api/trend-agent/skills/${draft.name}/export`} className={button}><Download size={13} className="inline mr-1"/>导出正文</a>}</div>
      <label className="block text-xs text-secondary">名称<input aria-label="Skill 名称" className={input+' mt-2'} placeholder="例如 risk-evidence-review" disabled={expected>0} value={draft.name} onChange={e=>setDraft({...draft,name:e.target.value})}/></label>
      <label className="block text-xs text-secondary">用途描述<textarea aria-label="Skill 描述" rows={2} className={input+' mt-2'} value={draft.description} onChange={e=>setDraft({...draft,description:e.target.value})}/></label>
      <div className="flex gap-5 text-xs"><label className="flex items-center gap-2"><input type="checkbox" checked={draft.model_invocable} onChange={e=>setDraft({...draft,model_invocable:e.target.checked})}/>允许模型按需调用</label><label className="flex items-center gap-2"><input type="checkbox" checked={draft.user_invocable} onChange={e=>setDraft({...draft,user_invocable:e.target.checked})}/>允许用户显式调用</label></div>
      <label className="block text-xs text-secondary">Skill 正文<textarea aria-label="Skill 正文" rows={13} className={input+' mt-2 font-mono leading-6'} value={draft.body} onChange={e=>setDraft({...draft,body:e.target.value})}/></label>
      <details className="text-xs text-secondary"><summary className="cursor-pointer">附属文本资源</summary><p className="my-2">JSON 格式：资源 ID 对应文本。智能体可按 ID 分页读取，单包资源最多两万字符。</p><textarea aria-label="Skill 资源" rows={5} className={input+' font-mono'} value={resource} onChange={e=>setResource(e.target.value)}/></details>
      <p className="text-xs text-muted">Skill 用于说明研究步骤和证据规范。股票范围、评分公式、工具权限与调用预算由程序控制，正文无法修改这些权限。</p>
      {error&&<p role="alert" className="text-sm text-danger">{error}</p>}{notice&&<p role="status" className="text-sm text-accent">{notice}</p>}
      <button className="rounded-lg bg-accent text-white px-4 py-2 text-sm disabled:opacity-40" disabled={busy} onClick={save}><Save size={14} className="inline mr-2"/>{busy?'正在保存…':'保存并发布新版本'}</button>
      {!!versions.data?.items.length&&<section className="border-t border-border pt-4"><h3 className="text-sm font-medium mb-3">版本历史 · 旧任务继续使用原绑定版本</h3><div className="space-y-2">{versions.data.items.map(v=><div key={v.version} className="flex justify-between gap-2 text-xs rounded-lg bg-base p-3"><span>v{v.version} · {v.digest.slice(0,12)} · {new Date(v.created_at).toLocaleString('zh-CN')}</span><div className="flex gap-3"><button className="text-accent" onClick={()=>{setDraft(v.definition);setResource(JSON.stringify(v.definition.resources,null,2));setNotice(`已载入 v${v.version} 的内容，保存将生成新版本`)}}>查看内容</button>{v.version!==expected&&<button className="text-accent" onClick={()=>{const active=list.data?.items.find(s=>s.name===draft.name);if(active)state(active,v.version,true)}}>启用此版本</button>}</div></div>)}</div></section>}
    </main></div></div>
}
