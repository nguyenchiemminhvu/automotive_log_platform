import React,{useEffect,useMemo,useState} from 'react';
import {Activity,Upload,Plus,RefreshCw,Play,Save,Download,Sun,Moon,Trash2,Clock,Table2,LineChart as LineIcon,AlertCircle,CheckCircle2,Pencil,GripVertical,SlidersHorizontal,LayoutGrid} from 'lucide-react';
import {LineChart,Line,AreaChart,Area,ScatterChart,Scatter,XAxis,YAxis,CartesianGrid,Tooltip,Legend,ResponsiveContainer,BarChart,Bar} from 'recharts';
import GeoMap, { type GeoPoint } from './GeoMap';
const API=(import.meta as any).env.VITE_API_BASE||'/api';
function formatBytes(bytes:number){
 if(!Number.isFinite(bytes)||bytes<0)return '—';
 if(bytes<1024)return `${bytes} B`;
 if(bytes<1024**2)return `${(bytes/1024).toFixed(1)} KB`;
 if(bytes<1024**3)return `${(bytes/1024**2).toFixed(1)} MB`;
 return `${(bytes/1024**3).toFixed(2)} GB`;
}
function uploadChunkWithProgress(uploadId:string,offset:number,chunk:Blob,onProgress:(loaded:number)=>void):Promise<any>{
 return new Promise((resolve,reject)=>{
  const xhr=new XMLHttpRequest();
  xhr.open('PUT',`${API}/uploads/${uploadId}/chunk?offset=${offset}`);
  xhr.upload.addEventListener('progress',event=>{if(event.lengthComputable)onProgress(event.loaded);});
  xhr.addEventListener('load',()=>{
   if(xhr.status>=200&&xhr.status<300){try{resolve(JSON.parse(xhr.responseText));}catch{resolve(xhr.responseText);}}
   else reject(new Error(xhr.responseText||`Upload failed (${xhr.status})`));
  });
  xhr.addEventListener('error',()=>reject(new Error('Network error during file upload')));
  xhr.addEventListener('abort',()=>reject(new Error('File upload was aborted')));
  const form=new FormData();form.append('chunk',chunk);xhr.send(form);
 });
}
type Rec={id:number;line_no:number;file_id:string;values:Record<string,any>;data_json?:string;text?:string;event?:number};
type CriterionOperator='contains'|'whole_word'|'not_contains'|'starts_with'|'ends_with'|'exact_line';
type MatchCriterion={id:string;text:string;operator:CriterionOperator};
type FieldRule={id:string;sourceLabel:string;fieldName:string;valueType:'number'|'number_list'|'text'};
type Panel={id:string;title:string;regex:string;flags:string;matchMode:'simple'|'regex';criteriaMode:'all'|'any';criteria:MatchCriterion[];caseSensitive:boolean;fieldRules:FieldRule[];includeDltTimestamp:boolean;generatedRegex:string;generatedFlags:string;profileId:string;sourceFileId:string;status:string;fields:string[];selected:string[];timestampField:string;latField:string;lonField:string;altitudeField:string;chart:string;sortField:string;direction:string;records:Rec[];total:number;};
const makeCriterion=(text='',operator:CriterionOperator='contains'):MatchCriterion=>({id:crypto.randomUUID(),text,operator});
const makeFieldRule=(sourceLabel='',fieldName='',valueType:FieldRule['valueType']='number'):FieldRule=>({id:crypto.randomUUID(),sourceLabel,fieldName,valueType});
const emptyPanel=():Panel=>({id:crypto.randomUUID(),title:'Analysis window',sourceFileId:'',regex:String.raw`(?P<timestamp>(?:\d{4}-\d{2}-\d{2}T[\d:.]+Z|\d{10,})).*?\[GNSS\].*?lat\s*[:=]\s*(?P<lat>[-+]?\d+(?:\.\d+)?).*?lon\s*[:=]\s*(?P<lon>[-+]?\d+(?:\.\d+)?)`,flags:'i',matchMode:'simple',criteriaMode:'all',criteria:[],caseSensitive:false,fieldRules:[],includeDltTimestamp:false,generatedRegex:'',generatedFlags:'',profileId:'',status:'idle',fields:[],selected:['lat','lon'],timestampField:'timestamp',latField:'lat',lonField:'lon',altitudeField:'',chart:'table',sortField:'',direction:'asc',records:[],total:0});

function normalizeFieldRule(rule:any):FieldRule{
 const sourceLabel=String(rule.sourceLabel??rule.source_label??rule.label??'');
 return {id:rule.id||crypto.randomUUID(),sourceLabel,fieldName:String(rule.fieldName??rule.field_name??rule.label??sourceLabel),valueType:(rule.valueType??rule.value_type??'number') as FieldRule['valueType']};
}
function normalizeCriterion(item:any):MatchCriterion{
 const legacyMap:Record<string,CriterionOperator>={contains:'contains',whole:'whole_word',exact:'exact_line',starts:'starts_with',ends:'ends_with',not_contains:'not_contains'};
 const operator=(legacyMap[item.operator]||item.operator||'contains') as CriterionOperator;
 return {id:item.id||crypto.randomUUID(),text:String(item.text||''),operator};
}
function legacyGuidedConfig(config:any){
 const rawFieldRules=config.fieldRules??config.field_rules;
 const fieldRules=Array.isArray(rawFieldRules)?rawFieldRules.map(normalizeFieldRule):[];
 let criteria:MatchCriterion[]=Array.isArray(config.criteria)?config.criteria.map(normalizeCriterion):[];
 if(!criteria.length&&config.matchType&&config.matchType!=='extract_fields'&&String(config.matchText||'').trim()){
  criteria=[makeCriterion(String(config.matchText),normalizeCriterion({operator:config.matchType}).operator)];
 }
 return {criteria,criteriaMode:(config.criteriaMode||config.criteria_mode||'all') as 'all'|'any',fieldRules,caseSensitive:Boolean(config.caseSensitive??config.case_sensitive),includeDltTimestamp:config.includeDltTimestamp??config.include_dlt_timestamp};
}
function buildMatcher(panel:Panel):{regex?:string;flags?:string;matcher_config?:any}{
 if(panel.matchMode==='regex'){
  if(!panel.regex.trim())throw new Error('Enter a regular expression first.');
  return {regex:panel.regex,flags:panel.flags};
 }
 const criteria=panel.criteria.filter(rule=>rule.text.trim()).map(rule=>({text:rule.text.trim(),operator:rule.operator}));
 const fieldRules=panel.fieldRules.filter(rule=>rule.sourceLabel.trim()&&rule.fieldName.trim()).map(rule=>({source_label:rule.sourceLabel.trim(),field_name:rule.fieldName.trim(),value_type:rule.valueType}));
 if(!criteria.length&&!fieldRules.length&&!panel.includeDltTimestamp)throw new Error('Add at least one line criterion, extraction field, or DLT timestamp.');
 return {matcher_config:{mode:'guided',criteria_mode:panel.criteriaMode,case_sensitive:panel.caseSensitive,include_dlt_timestamp:panel.includeDltTimestamp,criteria,field_rules:fieldRules}};
}

function findField(fields:string[],aliases:string[]):string{
 const normalized=new Set(aliases.map(x=>x.toLowerCase().replace(/[^a-z0-9]/g,'')));
 return fields.find(field=>normalized.has(field.toLowerCase().replace(/[^a-z0-9]/g,'')))||'';
}

function MapVisualization({profileId,latField,lonField,altitudeField,timeField}:{profileId:string;latField:string;lonField:string;altitudeField:string;timeField:string}){
 const [points,setPoints]=useState<GeoPoint[]>([]);
 const [total,setTotal]=useState(0);
 const [sampled,setSampled]=useState(false);
 const [loading,setLoading]=useState(false);
 const [error,setError]=useState('');
 useEffect(()=>{
  if(!profileId||!latField||!lonField){setPoints([]);setTotal(0);setSampled(false);setLoading(false);setError('');return;}
  const controller=new AbortController();
  setLoading(true);setError('');
  const query=new URLSearchParams({lat_field:latField,lon_field:lonField,limit:'8000'});
  if(altitudeField)query.set('altitude_field',altitudeField);
  if(timeField)query.set('time_field',timeField);
  fetch(`${API}/profiles/${profileId}/geo?${query.toString()}`,{signal:controller.signal})
   .then(async response=>{if(!response.ok)throw new Error(await response.text());return response.json();})
   .then(data=>{setPoints(data.points||[]);setTotal(data.total||0);setSampled(Boolean(data.sampled));})
   .catch((reason:any)=>{if(reason.name!=='AbortError')setError(String(reason));})
   .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
  return ()=>controller.abort();
 },[profileId,latField,lonField,altitudeField,timeField]);
 if(!profileId)return <div className="map-message">Apply the regex first to generate extracted coordinate fields.</div>;
 if(!latField||!lonField)return <div className="map-message">Select a latitude and longitude field above.</div>;
 if(loading)return <div className="map-message">Loading GNSS coordinates…</div>;
 if(error)return <div className="map-message map-error">Could not load map data: {error}</div>;
 if(points.length===0)return <div className="map-message">No valid numeric coordinates found in <b>{latField}</b> / <b>{lonField}</b>. Check the selected fields and their extracted values.</div>;
 return <div className="geo-visual"><div className="geo-summary">{total.toLocaleString()} valid coordinate points{sampled?` · showing an ordered sample of ${points.length.toLocaleString()}`:''} · OpenStreetMap</div><GeoMap points={points}/></div>;
}
export default function App(){
 const [sessions,setSessions]=useState<any[]>([]),[session,setSession]=useState<any>(null),[files,setFiles]=useState<any[]>([]),[panels,setPanels]=useState<Panel[]>([emptyPanel()]),[patterns,setPatterns]=useState<any[]>([]),[theme,setTheme]=useState('dark'),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[uploadProgress,setUploadProgress]=useState<{fileName:string;uploaded:number;total:number}|null>(null),[gridColumns,setGridColumns]=useState('auto');
 const update=(id:string,patch:Partial<Panel>)=>setPanels(ps=>ps.map(p=>p.id===id?{...p,...patch}:p));
 async function request(path:string,opts:any={}){const r=await fetch(API+path,opts); if(!r.ok) throw new Error(await r.text()); const ct=r.headers.get('content-type')||''; return ct.includes('json')?r.json():r;}
 async function refreshSessions(){setSessions(await request('/sessions'));}
 useEffect(()=>{refreshSessions().catch(e=>setNotice(String(e)));},[]);
 const compileSignature=useMemo(()=>JSON.stringify(panels.map(panel=>{
  if(panel.matchMode!=='simple')return {id:panel.id,config:null};
  try{return {id:panel.id,config:buildMatcher(panel).matcher_config};}
  catch{return {id:panel.id,config:null};}
 })),[panels]);
 useEffect(()=>{
  let cancelled=false;
  const timer=window.setTimeout(()=>{
   const entries=JSON.parse(compileSignature) as {id:string;config:any}[];
   Promise.all(entries.map(async entry=>{
    if(!entry.config)return {id:entry.id,regex:'',flags:''};
    try{
     const result=await request('/matcher/compile',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({matcher_config:entry.config})});
     return {id:entry.id,regex:result.regex||'',flags:result.flags||''};
    }catch{return {id:entry.id,regex:'',flags:''};}
   })).then(results=>{
    if(cancelled)return;
    const byId=new Map(results.map(result=>[result.id,result]));
    setPanels(current=>current.map(panel=>{
     const result=byId.get(panel.id);
     if(!result||panel.matchMode!=='simple')return panel;
     return panel.generatedRegex===result.regex&&panel.generatedFlags===result.flags?panel:{...panel,generatedRegex:result.regex,generatedFlags:result.flags};
    }));
   });
  },180);
  return()=>{cancelled=true;window.clearTimeout(timer);};
 },[compileSignature]);
 async function openSession(s:any){
  setSession(s);
  const d=await request('/sessions/'+s.id);
  setGridColumns('auto');
  const sessionFiles=d.files||[];
  setFiles(sessionFiles);setPatterns(d.patterns||[]);
  const defaultSource=sessionFiles.find((f:any)=>f.status==='ready')?.id||sessionFiles[0]?.id||'';
  let restored:Panel[]=[];
  if(d.layout_json){
   try{
    const layout=JSON.parse(d.layout_json);
    if(['auto','1','2','3'].includes(String(layout.gridColumns||'')))setGridColumns(String(layout.gridColumns));
    if(layout.panels?.length)restored=layout.panels.map((stored:any)=>{
     const legacy=legacyGuidedConfig(stored);
     const sourceFileId=sessionFiles.some((f:any)=>f.id===stored.sourceFileId)?stored.sourceFileId:defaultSource;
     const selectedSource=sessionFiles.find((f:any)=>f.id===sourceFileId);
     const panel={...emptyPanel(),...stored,matchMode:stored.matchMode||'regex',criteriaMode:legacy.criteriaMode,criteria:legacy.criteria,caseSensitive:legacy.caseSensitive,fieldRules:legacy.fieldRules,includeDltTimestamp:stored.includeDltTimestamp??legacy.includeDltTimestamp??(selectedSource?.format==='DLT'),generatedRegex:'',generatedFlags:'',sourceFileId,records:[]} as Panel;
     return {...panel,
      latField:panel.fields.includes(panel.latField)?panel.latField:findField(panel.fields,['lat','latitude','gpslat','gnsslat']),
      lonField:panel.fields.includes(panel.lonField)?panel.lonField:findField(panel.fields,['lon','lng','longitude','gpslon','gnsslon']),
      altitudeField:panel.fields.includes(panel.altitudeField)?panel.altitudeField:findField(panel.fields,['alt','altm','altitude','hmsl']),
      timestampField:panel.fields.includes(panel.timestampField)?panel.timestampField:findField(panel.fields,['timestamp','time','timeutc','timestampiso'])||panel.fields.find((f:string)=>/time|timestamp/i.test(f))||''
     };
    });
   }catch{restored=[];}
  }
  setPanels(restored.length?restored:[{...emptyPanel(),sourceFileId:defaultSource,includeDltTimestamp:sessionFiles.find((f:any)=>f.id===defaultSource)?.format==='DLT'}]);
 }
 async function createSession(){const s=await request('/sessions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:'Vehicle analysis '+new Date().toLocaleString(),description:''})});await refreshSessions();openSession(s);}
 async function deleteSession(s:any){
  const confirmed=window.confirm(`Permanently delete session "${s.name}" and all its uploaded logs, extracted data, patterns, annotations and saved layout? This cannot be undone.`);
  if(!confirmed)return;
  try{
   const result=await request(`/sessions/${s.id}`,{method:'DELETE'});
   if(session?.id===s.id){setSession(null);setFiles([]);setPatterns([]);setPanels([emptyPanel()]);}
   try{await refreshSessions();}catch{setSessions(current=>current.filter(item=>item.id!==s.id));}
   setNotice(result.storage_cleanup==='completed'?'Session and its stored data were deleted.':'Session deleted, but some files could not be removed: '+(result.warning||'unknown storage error'));
  }catch(e){setNotice('Could not delete session: '+String(e));}
 }
 async function renameSession(s:any){
  const proposed=window.prompt('Rename analysis session',s.name||'');
  if(proposed===null)return;
  const name=proposed.trim();
  if(!name){setNotice('Session name cannot be empty.');return;}
  if(name.length>160){setNotice('Session name must be 160 characters or fewer.');return;}
  try{
   const updated=await request(`/sessions/${s.id}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})});
   setSessions(current=>current.map(item=>item.id===s.id?{...item,...updated}:item));
   if(session?.id===s.id)setSession(updated);
   setNotice('Session renamed.');
  }catch(err){setNotice('Could not rename session: '+String(err));}
 }
 async function upload(e:React.ChangeEvent<HTMLInputElement>){
  if(!session||!e.target.files?.length)return;
  const selected=Array.from(e.target.files);setBusy(true);
  try{
   for(const file of selected){
    setUploadProgress({fileName:file.name,uploaded:0,total:file.size});
    const start=await request(`/sessions/${session.id}/uploads/start`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:file.name,size_bytes:file.size})});
    const chunkSize=8*1024*1024;
    for(let offset=0;offset<file.size;offset+=chunkSize){
     const part=file.slice(offset,Math.min(file.size,offset+chunkSize));
     await uploadChunkWithProgress(start.upload_id,offset,part,loaded=>setUploadProgress({fileName:file.name,uploaded:Math.min(file.size,offset+loaded),total:file.size}));
    }
    setUploadProgress({fileName:file.name,uploaded:file.size,total:file.size});
    const fd=new FormData();
    await request(`/uploads/${start.upload_id}/complete`,{method:'POST',body:fd});
   }
   await openSession(session);setNotice('Upload complete; indexing started.');
  }catch(err){setNotice('Upload failed: '+String(err));}
  finally{setBusy(false);setUploadProgress(null);e.target.value='';}
 }
 async function preview(p:Panel){
  if(!p.sourceFileId){setNotice('Choose a source log file for this analysis window first.');return;}
  if(!files.some(f=>f.id===p.sourceFileId&&f.status==='ready')){setNotice('The selected log file is still being indexed. Wait until its status is ready.');return;}
  try{const matcher=buildMatcher(p);const d=await request(`/sessions/${session.id}/profiles/preview`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...matcher,file_ids:[p.sourceFileId],limit:30})});const matches=d.matches.map((m:any)=>({id:m.record_id,line_no:m.line_no,file_id:m.file_id,values:m.values,text:m.text}));const previewFields=Array.from(new Set(matches.flatMap((m:any)=>Object.keys(m.values||{})))) as string[];update(p.id,{profileId:'',fields:previewFields,selected:previewFields.slice(0,3),timestampField:findField(previewFields,['timestamp','time','timeutc','timestampiso']),records:matches,total:d.match_count_preview,status:'preview'});}catch(e){setNotice(String(e));}
 }
 async function apply(p:Panel){
  if(!p.sourceFileId){setNotice('Choose a source log file for this analysis window first.');return;}
  if(!files.some(f=>f.id===p.sourceFileId&&f.status==='ready')){setNotice('The selected log file is still being indexed. Wait until its status is ready.');return;}
  try{
   const matcher=buildMatcher(p);
   const d=await request(`/sessions/${session.id}/profiles`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:p.title,...matcher,file_ids:[p.sourceFileId],timestamp_field:p.timestampField})});
   update(p.id,{profileId:d.id,status:'pending',records:[],total:0});
   const poll=async()=>{for(let i=0;i<120;i++){await new Promise(r=>setTimeout(r,1000));const state=await request(`/profiles/${d.id}`);if(state.status==='ready'){const fields=state.fields as string[];update(p.id,{status:'ready',fields,selected:fields.slice(0,3),timestampField:findField(fields,['timestamp','time','timeutc','timestampiso'])||fields.find(f=>/time|timestamp/i.test(f))||'',latField:findField(fields,['lat','latitude','gpslat','gnsslat']),lonField:findField(fields,['lon','lng','longitude','gpslon','gnsslon']),altitudeField:findField(fields,['alt','altm','altitude','hmsl'])});await loadRows(p.id,d.id);return;}if(state.status==='error'){update(p.id,{status:'error'});setNotice(state.error);return;}}};poll();
  }catch(e){setNotice(String(e));}
 }
 async function loadRows(panelId:string,pid:string,sortField?:string,direction?:string){const p=panels.find(x=>x.id===panelId);const d=await request(`/profiles/${pid}/records?limit=2000&sort_field=${encodeURIComponent(sortField??p?.sortField??'')}&direction=${direction??p?.direction??'asc'}`);update(panelId,{records:d.records,total:d.total,status:d.status});}
 async function savePattern(p:Panel){try{const matcher=buildMatcher(p);const config=p.matchMode==='simple'?matcher.matcher_config:{mode:'regex'};await request(`/sessions/${session.id}/patterns`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:p.title,regex:matcher.regex||'',flags:matcher.flags||'',config})});const d=await request(`/sessions/${session.id}`);setPatterns(d.patterns);}catch(e){setNotice('Could not save pattern: '+String(e));}}
 async function saveLayout(){if(!session)return;const clean=panels.map(({records,total,generatedRegex,generatedFlags,...p})=>p);await request(`/sessions/${session.id}`,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify({layout:{panels:clean,gridColumns}})});setNotice('Workspace saved.');}
 function addPanel(){const panel=emptyPanel();panel.sourceFileId=files.find(f=>f.status==='ready')?.id||files[0]?.id||'';panel.includeDltTimestamp=files.find(f=>f.id===panel.sourceFileId)?.format==='DLT';setPanels(p=>[...p,panel]);}
 function isFileReady(fileId:string){return files.some(f=>f.id===fileId&&f.status==='ready');}
 function sourceFileName(fileId:string){return files.find(f=>f.id===fileId)?.name||'No source selected';}
 const uploadStatus=useMemo(()=>files.reduce((a,f)=>a+(f.status==='ready'?1:0),0),[files]);
 useEffect(()=>{
  if(!session?.id||!files.some(f=>!['ready','error'].includes(f.status)))return;
  let disposed=false;
  const refresh=async()=>{try{const d=await request(`/sessions/${session.id}`);if(!disposed&&d.id===session.id)setFiles(d.files||[]);}catch{}};
  const timer=window.setInterval(refresh,2000);
  return()=>{disposed=true;window.clearInterval(timer);};
 },[session?.id,files]);
 return <div className={theme==='dark'?'app dark':'app light'}>
  <header className="top"><div className="brand"><Activity/><div><b>Automotive Log Workbench</b><small>Trace analysis workspace</small></div></div><div className="topright"><span>{session?.name||'No session selected'}</span><button className="iconbtn" onClick={()=>setTheme(theme==='dark'?'light':'dark')}>{theme==='dark'?<Sun/>:<Moon/>}</button></div></header>
  <aside className="sidebar"><div className="sidehead">WORKSPACES <button onClick={createSession} title="New session"><Plus size={16}/></button></div>{sessions.map(s=><div className="sessionrow" key={s.id}><button className={'session '+(session?.id===s.id?'active':'')} onClick={()=>openSession(s)}><span>{s.name}</span><small>{new Date(s.last_activity).toLocaleDateString()}</small></button><button className="sessionrename" onClick={()=>renameSession(s)} title={`Rename ${s.name}`} aria-label={`Rename session ${s.name}`}><Pencil size={14}/></button><button className="sessiondelete" onClick={()=>deleteSession(s)} title={`Delete ${s.name}`} aria-label={`Delete session ${s.name}`}><Trash2 size={14}/></button></div>)}<div className="sidehead fileshead">LOG FILES <label className="uploadbtn"><Upload size={15}/><input type="file" multiple onChange={upload} disabled={!session||busy}/></label></div>{files.map(f=><div className="fileitem" key={f.id}><span className="filedot" data-state={f.status}/><div><b>{f.name}</b><small>{f.format} · {formatBytes(f.size_bytes)} · {f.status}</small></div></div>)}{uploadProgress&&<div className="upload-progress"><div><b>{uploadProgress.fileName}</b><small>{formatBytes(uploadProgress.uploaded)} / {formatBytes(uploadProgress.total)}</small></div><div className="progress-track"><span style={{width:`${uploadProgress.total?Math.min(100,(uploadProgress.uploaded/uploadProgress.total)*100):100}%`}}/></div></div>}{session&&<div className="sidefoot">{uploadStatus}/{files.length} indexed</div>}</aside>
  <main className="main">{!session?<div className="welcome"><Activity size={42}/><h1>Automotive Log Workbench</h1><p>Create a workspace to upload DLT, PCAP, CSV or text logs and begin analysis.</p><button className="primary" onClick={createSession}>Create analysis session</button></div>:<>
   <div className="toolbar"><div><h1>{session.name}</h1><p>Automotive trace analysis · independent, comparable views</p></div><div className="toolbar-right"><div className="layout-picker" aria-label="Analysis grid columns"><LayoutGrid size={14}/><span>Layout</span>{(['auto','1','2','3'] as const).map(value=><button key={value} className={gridColumns===value?'active':''} aria-pressed={gridColumns===value} onClick={()=>setGridColumns(value)}>{value==='auto'?'Auto':value}</button>)}</div><div className="actions"><button onClick={()=>renameSession(session)}><Pencil size={16}/> Rename</button><button onClick={saveLayout}><Save size={16}/> Save layout</button><button onClick={addPanel}><Plus size={16}/> Add window</button><button className="danger" onClick={()=>deleteSession(session)}><Trash2 size={16}/> Delete session</button></div></div></div>
   {notice&&<div className="notice" onClick={()=>setNotice('')}>{notice}<span>×</span></div>}
   <div className="panelgrid" style={gridColumns==='auto'?undefined:{gridTemplateColumns:`repeat(${Number(gridColumns)}, minmax(0, 1fr))`}}>{panels.map((p,idx)=><section className="panel" key={p.id} onDragOver={e=>e.preventDefault()} onDrop={e=>{const from=Number(e.dataTransfer.getData('panel'));setPanels(ps=>{const a=[...ps];const [item]=a.splice(from,1);a.splice(idx,0,item);return a;});}}>
    <div className="panelhead"><div className="panel-title"><span className="drag-handle" draggable title="Drag to reorder this analysis" onDragStart={e=>{e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('panel',String(idx));}}><GripVertical size={15}/></span><span className="panelnum">{String(idx+1).padStart(2,'0')}</span><input aria-label="Analysis window title" value={p.title} onChange={e=>update(p.id,{title:e.target.value})}/></div><div className="panel-head-actions"><span className={`panel-state state-${p.status}`}>{p.status==='ready'?'Ready':p.status==='pending'?'Indexing':p.status==='error'?'Error':p.status==='preview'?'Preview':'Idle'}</span><button className="iconbtn" onClick={()=>setPanels(ps=>ps.filter(x=>x.id!==p.id))} title="Close analysis window" aria-label="Close analysis window"><Trash2 size={15}/></button></div></div>
    <div className="source-row"><label htmlFor={`source-${p.id}`}>Source log file</label><select id={`source-${p.id}`} value={p.sourceFileId} onChange={e=>update(p.id,{sourceFileId:e.target.value,includeDltTimestamp:files.find((f:any)=>f.id===e.target.value)?.format==='DLT',profileId:'',status:'idle',fields:[],selected:[],records:[],total:0,sortField:'',timestampField:'',latField:'',lonField:'',altitudeField:''})}><option value="">Choose a log file…</option>{files.map((f:any)=><option key={f.id} value={f.id} disabled={f.status!=='ready'}>{f.name} · {f.format} · {f.status}</option>)}</select><span>{p.sourceFileId?`${sourceFileName(p.sourceFileId)} · ${files.find(f=>f.id===p.sourceFileId)?.status||'missing'}`:'This window must select one indexed file.'}</span></div>
    <details className="matcher-disclosure"><summary className="matcher-summary"><span className="matcher-summary-title"><SlidersHorizontal size={14}/> Filter & extraction</span><span className="matcher-summary-copy">{p.matchMode==='simple'?(p.criteria.map(item=>item.text.trim()).filter(Boolean).join(p.criteriaMode==='all'?' + ':' / ')||'No text criteria'):'Advanced regex'} · {p.fieldRules.length} fields{p.includeDltTimestamp?' · DLT time':''}</span><span className="matcher-summary-action">Configure</span></summary><div className="matcher-card">
     <div className="matcher-tabs"><button className={p.matchMode==='simple'?'active':''} onClick={()=>update(p.id,{matchMode:'simple'})}>Guided matching</button><button className={p.matchMode==='regex'?'active':''} onClick={()=>update(p.id,{matchMode:'regex'})}>Advanced regex</button></div>
     {p.matchMode==='simple'?<>
      <div className="matcher-intro"><b>Build matching and extraction rules without writing regex.</b><span>Line criteria decide which log messages match. Extraction fields decide which values become columns. These are configured independently.</span></div>
      <div className="guided-builder">
       <section className="rule-section">
        <div className="rule-section-head"><div><b>1. Line matching criteria</b><span>Example: the same line must contain both GNSS and FIX.</span></div><label>Combine<select value={p.criteriaMode} onChange={e=>update(p.id,{criteriaMode:e.target.value as 'all'|'any'})}><option value="all">Match ALL (AND)</option><option value="any">Match ANY (OR)</option></select></label></div>
        {p.criteria.map((criterion,index)=><div className="criteria-row" key={criterion.id}><span>{index+1}</span><select aria-label="Criterion operator" value={criterion.operator} onChange={e=>update(p.id,{criteria:p.criteria.map(x=>x.id===criterion.id?{...x,operator:e.target.value as CriterionOperator}:x)})}><option value="contains">Contains</option><option value="whole_word">Whole word</option><option value="not_contains">Does not contain</option><option value="starts_with">Starts with</option><option value="ends_with">Ends with</option><option value="exact_line">Exact line</option></select><input aria-label="Criterion text" value={criterion.text} onChange={e=>update(p.id,{criteria:p.criteria.map(x=>x.id===criterion.id?{...x,text:e.target.value}:x)})} placeholder="Text to find, e.g. GNSS"/><button className="remove-rule" onClick={()=>update(p.id,{criteria:p.criteria.filter(x=>x.id!==criterion.id)})} title="Remove criterion">×</button></div>)}
        <div className="builder-actions"><button onClick={()=>update(p.id,{criteria:[...p.criteria,makeCriterion()]})}><Plus size={13}/> Add criterion</button><button onClick={()=>update(p.id,{criteria:[makeCriterion('GNSS'),makeCriterion('FIX')],criteriaMode:'all'})}>GNSS AND FIX example</button>{p.criteria.length>0&&<button onClick={()=>update(p.id,{criteria:[]})}>Clear criteria</button>}</div>
        {!p.criteria.length&&<div className="rule-empty">No line criteria. All lines that contain the configured extraction fields can match.</div>}
       </section>
       <section className="rule-section">
        <div className="rule-section-head"><div><b>2. Extract fields (optional)</b><span>Choose the label in the log, the output column name, and the value type. No capture-group syntax needed.</span></div></div>
        {files.find((f:any)=>f.id===p.sourceFileId)?.format==='DLT'&&<label className="dlt-timestamp-toggle"><input type="checkbox" checked={p.includeDltTimestamp} onChange={e=>update(p.id,{includeDltTimestamp:e.target.checked})}/><span><b>Include DLT storage timestamp</b><small>Use the timestamp stored in the DLT message header. It will be extracted automatically as the <code>timestamp</code> column and can be used as a time axis.</small></span></label>}
        <div className="field-rule-head"><span>Log label</span><span>Output column</span><span>Value type</span><span/></div>
        {p.fieldRules.map((rule,index)=><div className="field-rule" key={rule.id}><span>{index+1}</span><input aria-label="Log field label" list={`common-log-labels-${p.id}`} value={rule.sourceLabel} placeholder="e.g. LAT" onChange={e=>update(p.id,{fieldRules:p.fieldRules.map(x=>x.id===rule.id?{...x,sourceLabel:e.target.value,fieldName:(!x.fieldName||x.fieldName===x.sourceLabel)?e.target.value:x.fieldName}:x)})}/><input aria-label="Output field name" value={rule.fieldName} placeholder="e.g. latitude" onChange={e=>update(p.id,{fieldRules:p.fieldRules.map(x=>x.id===rule.id?{...x,fieldName:e.target.value}:x)})}/><select aria-label="Value type" value={rule.valueType} onChange={e=>update(p.id,{fieldRules:p.fieldRules.map(x=>x.id===rule.id?{...x,valueType:e.target.value as FieldRule['valueType']}:x)})}><option value="number">Number</option><option value="number_list">Number list</option><option value="text">Text</option></select><button className="remove-rule" onClick={()=>update(p.id,{fieldRules:p.fieldRules.filter(x=>x.id!==rule.id)})} title="Remove field">×</button></div>)}
        <datalist id={`common-log-labels-${p.id}`}><option value="LAT"/><option value="LON"/><option value="ALT_M"/><option value="hMSL"/><option value="SPD_MPS"/><option value="SATS"/><option value="FIX"/><option value="cpu_of_threads"/><option value="state"/></datalist>
        <div className="builder-actions"><button onClick={()=>update(p.id,{fieldRules:[...p.fieldRules,makeFieldRule()]})}><Plus size={13}/> Add field</button><button onClick={()=>update(p.id,{fieldRules:[makeFieldRule('LAT','latitude'),makeFieldRule('LON','longitude'),makeFieldRule('ALT_M','altitude')]})}>GNSS position preset</button><button onClick={()=>update(p.id,{fieldRules:[makeFieldRule('cpu_of_threads','cpu_of_threads','number_list')]})}>CPU list preset</button>{p.fieldRules.length>0&&<button onClick={()=>update(p.id,{fieldRules:[]})}>Clear fields</button>}</div>
        {!p.fieldRules.length&&<div className="rule-empty">No extraction fields. Matching lines will appear as presence-only events.</div>}
       </section>
       <label className="case-toggle"><input type="checkbox" checked={p.caseSensitive} onChange={e=>update(p.id,{caseSensitive:e.target.checked})}/> Case sensitive matching</label>
       <details className="generated-regex"><summary>Generated advanced regex {p.generatedRegex?'(live)':'(add a rule to generate)'}</summary>{p.generatedRegex?<><textarea readOnly spellCheck={false} value={p.generatedRegex}/><div className="generated-regex-footer"><span>Flags: {p.generatedFlags||'(none)'} · Generated by the same backend compiler used for preview and indexing.</span><button onClick={()=>update(p.id,{regex:p.generatedRegex,flags:p.generatedFlags,matchMode:'regex'})}>Open in Advanced regex</button></div></>:<span className="rule-empty">Add a criterion, extraction field, or DLT timestamp to generate the equivalent Python regex.</span>}</details>
      </div>
     </>:<div className="regexrow advanced-regex"><textarea value={p.regex} onChange={e=>update(p.id,{regex:e.target.value})} spellCheck={false} placeholder="Use Python regular expression syntax, e.g. (?P<lat>...)"/><label>Flags <input value={p.flags} onChange={e=>update(p.id,{flags:e.target.value})} placeholder="ims"/></label></div>}
     <div className="matcher-actions"><span>{p.matchMode==='simple'?'Simple rules are converted automatically; matching runs server-side.':'Python regular expression syntax.'}</span><button onClick={()=>preview(p)} disabled={!isFileReady(p.sourceFileId)}><Play size={14}/> Preview</button><button className="primary" onClick={()=>apply(p)} disabled={!isFileReady(p.sourceFileId)}><Activity size={14}/> Apply & index</button></div>
    </div></details>
    <div className="smallrow"><span>{p.status==='ready'?<CheckCircle2 size={14}/>:p.status==='error'?<AlertCircle size={14}/>:<Clock size={14}/>} {p.total.toLocaleString()} matches</span><div className="righttools"><button onClick={()=>savePattern(p)}><Save size={13}/> Save pattern</button><select value={p.chart} onChange={e=>{const chart=e.target.value;update(p.id,{chart,latField:p.fields.includes(p.latField)?p.latField:findField(p.fields,['lat','latitude','gpslat','gnsslat']),lonField:p.fields.includes(p.lonField)?p.lonField:findField(p.fields,['lon','lng','longitude','gpslon','gnsslon']),altitudeField:p.fields.includes(p.altitudeField)?p.altitudeField:findField(p.fields,['alt','altm','altitude','hmsl'])});}}><option value="table">Table</option><option value="line">Time series</option><option value="area">Area</option><option value="scatter">Scatter</option><option value="histogram">Histogram</option><option value="timeline">Event timeline</option><option value="map">Map (lat/lon)</option></select></div></div>
    {patterns.length>0&&<div className="patternrow">Saved patterns: {patterns.map((pat:any)=><button key={pat.id} onClick={()=>{let config:any={};try{config=JSON.parse(pat.config_json||'{}');}catch{}if(config.mode==='guided'||config.mode==='simple'){const guided=legacyGuidedConfig(config);update(p.id,{title:pat.name,matchMode:'simple',criteria:guided.criteria,criteriaMode:guided.criteriaMode,caseSensitive:guided.caseSensitive,fieldRules:guided.fieldRules,includeDltTimestamp:guided.includeDltTimestamp??(files.find((f:any)=>f.id===p.sourceFileId)?.format==='DLT')});}else update(p.id,{regex:pat.regex,flags:pat.flags,title:pat.name,matchMode:'regex'});}}>{pat.name}</button>)}</div>}
    {p.fields.length>0&&<div className="fieldrow"><b>Fields</b>{p.fields.map(f=><label key={f}><input type="checkbox" checked={p.selected.includes(f)} onChange={e=>update(p.id,{selected:e.target.checked?[...p.selected,f]:p.selected.filter(x=>x!==f)})}/>{f}</label>)}{(p.chart==='line'||p.chart==='area')&&<label>Time axis<select value={p.timestampField} onChange={e=>update(p.id,{timestampField:e.target.value})}><option value="">Not selected</option>{p.fields.map(f=><option key={f}>{f}</option>)}</select></label>}{p.chart==='map'&&<><label>Latitude<select value={p.latField} onChange={e=>update(p.id,{latField:e.target.value})}><option value="">Select field</option>{p.fields.map(f=><option key={f}>{f}</option>)}</select></label><label>Longitude<select value={p.lonField} onChange={e=>update(p.id,{lonField:e.target.value})}><option value="">Select field</option>{p.fields.map(f=><option key={f}>{f}</option>)}</select></label><label>Altitude<select value={p.altitudeField} onChange={e=>update(p.id,{altitudeField:e.target.value})}><option value="">None</option>{p.fields.map(f=><option key={f}>{f}</option>)}</select></label></> }{p.chart!=='map'&&<><label>Sort<select value={p.sortField} onChange={e=>{update(p.id,{sortField:e.target.value});if(p.profileId)loadRows(p.id,p.profileId,e.target.value,p.direction)}}><option value="">Default order</option>{p.fields.map(f=><option key={f}>{f}</option>)}</select></label><button onClick={()=>{const direction=p.direction==='asc'?'desc':'asc';update(p.id,{direction});if(p.profileId)loadRows(p.id,p.profileId,p.sortField,direction)}}>{p.direction==='asc'?'↑':'↓'}</button></>}</div>}
    <div className={p.chart==='map'?'visual visual-map':'visual'}>{p.chart==='table'?<div className="tablewrap"><table><thead><tr><th>Line</th><th>Log message</th>{p.selected.map(f=><th key={f}>{f}</th>)}</tr></thead><tbody>{p.records.slice(0,300).map((r:any)=><tr key={r.id}><td>{r.line_no}</td><td className="rawline">{r.text||''}</td>{p.selected.map(f=><td key={f}>{Array.isArray(r.values?.[f])?r.values[f].join(', '):String(r.values?.[f]??'')}</td>)}</tr>)}</tbody></table>{p.records.length===0&&<div className="empty">Preview a pattern or apply it to extract records.</div>}</div>:p.chart==='timeline'?<div className="events">{p.records.slice(0,100).map((r:any)=><div className="event" key={r.id}><span/>Line {r.line_no} · {JSON.stringify(r.values)}</div>)}</div>:p.chart==='map'?<MapVisualization profileId={p.profileId} latField={p.latField} lonField={p.lonField} altitudeField={p.fields.includes(p.altitudeField)?p.altitudeField:''} timeField={p.fields.includes(p.timestampField)?p.timestampField:''}/>:<div className="chart"><ResponsiveContainer width="100%" height="100%">{p.chart==='scatter'?<ScatterChart><CartesianGrid strokeDasharray="3 3"/><XAxis dataKey={p.selected[0]} type="number"/><YAxis dataKey={p.selected[1]} type="number"/><Tooltip/><Scatter data={p.records.map((r:any)=>r.values)} fill="#57a6d8"/></ScatterChart>:p.chart==='histogram'?<BarChart data={p.records.map((r:any)=>r.values)}><CartesianGrid strokeDasharray="3 3"/><XAxis dataKey={p.selected[0]}/><YAxis/><Tooltip/><Bar dataKey={p.selected[1]||p.selected[0]} fill="#57a6d8"/></BarChart>:p.chart==='area'?<AreaChart data={p.records.map((r:any)=>r.values)}><CartesianGrid strokeDasharray="3 3"/><XAxis dataKey={p.timestampField||p.fields[0]}/><YAxis/><Tooltip/><Legend/>{p.selected.filter(f=>f!==p.timestampField).map(f=><Area key={f} type="monotone" dataKey={f} fill="#57a6d8" stroke="#57a6d8"/> )}</AreaChart>:<LineChart data={p.records.map((r:any)=>r.values)}><CartesianGrid strokeDasharray="3 3"/><XAxis dataKey={p.timestampField||p.fields[0]}/><YAxis/><Tooltip/><Legend/>{p.selected.filter(f=>f!==p.timestampField).map(f=><Line key={f} type="monotone" dataKey={f} dot={false}/>)}</LineChart>}</ResponsiveContainer></div>}</div>
    <div className="panelbottom"><span>{p.records.length} rows loaded · {p.total} matches · {sourceFileName(p.sourceFileId)}</span>{p.profileId&&<div><a href={`${API}/profiles/${p.profileId}/export?format=csv`}>Export CSV</a> · <a href={`${API}/profiles/${p.profileId}/export?format=json`}>Export JSON</a></div>}</div>
   </section>)}</div>
  </>}</main>
 </div>;
}
