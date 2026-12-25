import {$,el,button,icon,card,clearCharts} from './charts.js'

const examples=[
  ['一季度营收趋势分析','2026 年第一季度的营收情况如何？按支付时间展示订单金额走势。',
   '第一季度已支付订单共 **9 笔**，总营收 **35,750 元**。2 月营收降至 8,000 元，3 月回升至 **15,250 元**，为本季度最高。','订单金额走势','支付日期','单笔金额（元）',
   ['01-03','01-12','02-02','02-10','02-19','03-01','03-08','03-13','03-20'],
   [10000,2500,5000,2500,500,10000,3750,1000,500],
   'SELECT paid_at, amount FROM orders WHERE status = \'paid\' ORDER BY paid_at'],
  ['各区域营收对比','第一季度哪个区域营收最高？','华东与华北并列第一，各贡献 **12,500 元**。','区域营收排名','区域','营收（元）',
   ['华东','华北','华南','西南'],[12500,12500,6000,4750],
   "SELECT region, SUM(amount) AS revenue FROM orders WHERE status = 'paid' GROUP BY region ORDER BY revenue DESC"],
  ['商品品类销售分布','各商品品类的销售额占比是多少？','电脑品类销售额最高，达到 **25,000 元**。','品类销售额','品类','营收（元）',
   ['电脑','显示设备','外设'],[25000,8750,2000],
   "SELECT category, SUM(amount) AS revenue FROM orders WHERE status = 'paid' GROUP BY category ORDER BY revenue DESC"]
].map(([title,q,answer,name,x,y,labels,values,sql])=>({
  title,sample:true,turns:[{q,logs:[],report:{answer,evidence:{E1:{tool:'query_sql',name,
    data:{rows:labels.map((label,i)=>({[x]:label,[y]:values[i]})),sql}}}}}]
}))
const saved=[],sessions=[],feed=$('#feed'),scroll=$('#scroll'),input=$('textarea'),dialog=$('dialog')
let current=examples[0],token='',pending=false,controller=null,timer
for(const node of document.querySelectorAll('[data-icon]')) node.prepend(icon(node.dataset.icon))
function toast(text){
  $('#toast').textContent=text;$('#toast').hidden=false
  clearTimeout(timer);timer=setTimeout(()=>$('#toast').hidden=true,2800)
}
function navigation(){
  const nav=$('nav'),filter=$('#filter').value.trim().toLowerCase()
  nav.replaceChildren()
  for(const [title,items] of [['当前会话',sessions],['已保存的会话',saved],['示例分析',examples]]){
    const matches=items.filter(s=>s.title.toLowerCase().includes(filter))
    if(!matches.length)continue
    nav.append(el('h4','',title))
    for(const s of matches){
      const b=button('',()=>openSession(s),'chat')
      b.append(el('span','',s.title))
      b.classList.toggle('active',current===s)
      nav.append(b)
    }
  }
  if(!nav.children.length)nav.append(el('h4','','没有匹配的对话'))
}
function rich(text){
  const node=el('div','answer')
  text.split(/(\*\*[^*]+\*\*)/g).forEach((part,i)=>node.append(i%2?el('b','',part.slice(2,-2)):part))
  return node
}
function details(label,image='code'){
  const box=el('details'),title=el('summary','',label)
  title.prepend(icon(image));box.append(title)
  return box
}
function reportView(turn,reply){
  const r=turn.report
  reply.append(rich(r.answer))
  const evidence=details(current.sample?'查看示例 SQL 与数据来源':'查看 SQL 与查询证据')
  if(current.sample)evidence.append(el('p','','来自 compose.yaml 固定样例，未连接实时数据库。'))
  const entries=Object.entries(r.evidence||{})
  // Preserve evidence order and IDs so the user can verify the exact filters.
  const specs=new Map(entries.filter(([,item])=>item.tool==='charts')
    .map(([,item])=>[item.data.source,item.data]))
  const periods=new Map()
  for(const [key,{tool,data,arguments:args}] of entries){
    if(tool!=='query_sql'||!args?.period_text||!args.metric_name||data.truncated||data.rows.length!==1)continue
    const metric=args.metric_name
    if(data.rows[0][metric]==null)continue
    if(!periods.has(metric))periods.set(metric,[])
    periods.get(metric).push({'周期':args.period_text+' '+key,[metric]:data.rows[0][metric]})
  }
  for(const [metric,rows] of periods){
    if(rows.length>1)reply.append(card(metric+' · 各期结果（按查询顺序）',rows,{kind:/趋势|折线/.test(turn.q)?'line':'bar'}))
  }
  for(const [key,{tool,data,name,arguments:args}] of entries){
    const title=name||[key,args?.period_text,args?.metric_name||tool].filter(Boolean).join(' · ')
    if(tool==='query_sql'){
      const spec=specs.get(key)
      const kind=/饼图|环形图|占比|构成|分布/.test(turn.q)?'pie':
        /散点|相关性/.test(turn.q)?'scatter':/折线/.test(turn.q)?'line':/柱状/.test(turn.q)?'bar':undefined
      reply.append(card(spec?key+' · '+spec.title:title,data.rows,spec||{kind},data.truncated))
    }
    if(tool==='contribution') reply.append(card(key+' · 变化贡献',data.parts.map(p=>({'分组':p.name,'变化量':p.change,'贡献率（%）':p.percent}))))
    if(tool==='calculate')reply.append(el('p','',key+' · '+data.operation+' = '+data.value+data.unit))
    evidence.append(el('strong','',key+' · '+tool),el('pre','',data.executed_sql||data.sql||JSON.stringify(data,null,2)))
  }
  if(entries.length)reply.append(evidence)
  for(const warning of r.warnings||[])reply.append(el('p','warn',warning))
  if(turn.restored){
    reply.append(el('small','','从记忆库恢复的问答 · 原始查询结果和图表未保存'))
  }else if(!current.sample){
    const log=details('执行过程 · '+r.tool_calls+' 次工具调用 · '+(r.elapsed_ms/1000).toFixed(1)+' 秒','panel')
    for(const task of r.tasks)log.append(el('p','',task.status+' · '+task.description))
    for(const t of r.trace)log.append(el('div','',[t.ok?'✓':'×',t.tool,t.evidence_id,t.error_code,t.elapsed_ms+' ms'].filter(Boolean).join('  ')))
    if(turn.logs.length)log.append(el('pre','',turn.logs.join('\n')))
    reply.append(log)
  }
}
function showTurn(turn){
  const article=el('article'),author=el('div','author'),logo=el('img'),reply=el('div','reply')
  logo.src='logo.svg';logo.alt=''
  author.append(logo,'DataAgent')
  if(current.sample)author.append(el('span','','示例数据'))
  article.append(el('div','user',turn.q),author,reply)
  feed.append(article)
  if(turn.report)reportView(turn,reply)
  else if(turn.error){
    reply.append(el('p','warn',turn.error))
    if(turn.run && !turn.done)reply.append(button(turn.paused?'继续执行':'重新连接',()=>follow(turn,turn.paused)))
    else reply.append(button('重新编辑',()=>fill(turn.q)))
    if(turn.logs.length)reply.append(el('pre','',turn.logs.join('\n')))
  }else{
    const progress=details('正在分析…','line')
    progress.open=true
    progress.append(el('pre','',turn.logs.join('\n')||'正在连接服务…'))
    reply.append(progress)
  }
}
function render(){
  navigation()
  $('#title').textContent=current.title
  $('#badge').hidden=!current.sample
  $('#export').disabled=!current.turns.some(t=>t.report)
  clearCharts();feed.replaceChildren()
  if(!current.turns.length){
    const welcome=el('div','welcome'),image=el('img')
    image.src='logo.svg';image.alt=''
    welcome.append(image,el('h2','','今天想分析什么？'),el('p','','可以询问指标、比较趋势，或拆解营收变化。'))
    feed.append(welcome)
  }
  current.turns.forEach(showTurn)
  const suggestions=$('#suggestions')
  suggestions.replaceChildren()
  const prompts=current.sample||!current.turns.length?
    ['2026年第一季度营收是多少？','按区域对比营收','分析2026年2月营收下降原因']:
    ['按月展示趋势','按区域拆解','说明指标计算口径']
  prompts.forEach(q=>suggestions.append(button(q,()=>fill(q),'arrow')))
}
async function readMemory(path){
  const res=await fetch('/agent/'+path,{cache:'no-store',headers:{Authorization:'Bearer '+token}})
  if(res.status===401){throw Error('访问令牌无效，请重新设置')}
  if(!res.ok)throw Error('读取历史会话失败')
  return res.json()
}
async function loadSaved(){
  try{
    const list=await readMemory('threads')
    saved.splice(0,saved.length,...list.filter(item=>!sessions.some(s=>s.id===item.id)))
    navigation()
    return true
  }catch(error){toast(error.message);return false}
}
let loading=null
async function openSession(s){
  if(controller)return toast('请先停止接收或等待本轮完成')
  loading=s
  if(!s.turns){
    try{
      const messages=await readMemory('history?thread_id='+encodeURIComponent(s.id))
      if(loading!==s||controller||s.turns)return
      s.turns=[]
      for(let i=0;i+1<messages.length;i+=2){
        s.turns.push({q:messages[i].content,logs:[],restored:true,
                      report:{answer:messages[i+1].content}})
      }
      const index=saved.indexOf(s)
      if(index!==-1)saved.splice(index,1)
      sessions.unshift(s)
    }catch(error){toast(error.message);return}
  }
  current.draft=input.value
  current=s
  if(matchMedia('(max-width:760px)').matches)document.body.classList.remove('fold')
  render();input.value=s.draft||'';resize()
  scroll.scrollTop=current.sample?0:scroll.scrollHeight
}
function newSession(){
  if(controller)return toast('请先停止接收或等待本轮完成')
  const s={title:'新对话',id:crypto.randomUUID(),turns:[]}
  sessions.unshift(s);$('#filter').value='';openSession(s);input.focus()
}
function resize(){
  input.style.height='auto';input.style.height=input.scrollHeight+'px'
}
function fill(text){input.value=text;resize();input.focus()}
function auth(submit=false){
  pending=submit
  $('#token').value=''
  $('#hint').textContent=submit?'保存后将发送当前问题。示例内容不会发送给模型。':''
  $('#save').textContent=submit?'保存并发送':'保存'
  dialog.showModal()
}
async function* events(stream){
  const reader=stream.pipeThrough(new TextDecoderStream()).getReader()
  let buffer=''
  try{
    while(true){
      const {value,done}=await reader.read()
      if(done)break
      buffer+=value
      const blocks=buffer.split(/\r?\n\r?\n/)
      buffer=blocks.pop()
      for(const block of blocks){
        const name=block.match(/^event: (.+)$/m)?.[1]
        if(name)yield [name,JSON.parse(block.match(/^data: (.+)$/m)[1]),block.match(/^id: (.+)$/m)?.[1]]
      }
    }
  }finally{reader.releaseLock()}
}
async function submit(){
  if(controller){
    if(!controller.run)return toast('正在创建任务')
    try{
      await requestRun('/'+controller.run+'/stop',{})
      toast('已请求暂停，等待当前步骤结束')
    }catch(e){toast(e.message)}
    return
  }
  if(current.turns.at(-1)?.paused)return toast('请先继续执行已暂停的任务')
  const q=input.value.trim()
  if(!q)return
  if(!token)return auth(true)
  input.value='';resize()
  if(current.sample)newSession()
  if(!current.turns.length)current.title=q.slice(0,45)
  const turn={q,logs:[]}
  current.turns.push(turn)
  await follow(turn)
}

async function requestRun(path,body){
  const response=await fetch('/agent/runs'+path,{
    method:body?'POST':'GET',body:JSON.stringify(body),
    headers:{Authorization:'Bearer '+token,'Content-Type':'application/json'}})
  if(response.status===404)sessionStorage.removeItem('dataagent.run.'+path.split('/')[1])
  if(!response.ok)throw Error((await response.json()).detail||'任务请求失败')
  return response.json()
}

async function restoreRuns(){
  for(const key of Object.keys(sessionStorage).filter(k=>k.startsWith('dataagent.run.'))){
    const run=key.slice('dataagent.run.'.length)
    if(!/^[a-f0-9]{32}$/.test(run))continue
    try{
      const data=await requestRun('/'+run)
      if(sessions.some(s=>s.turns.some(t=>t.run===run)))continue
      const turn={q:data.question,run,logs:[],error:'任务可重新连接'}
      const savedIndex=saved.findIndex(s=>s.id===data.thread_id)
      if(savedIndex!==-1)saved.splice(savedIndex,1)
      const session={id:data.thread_id,title:turn.q.slice(0,45),turns:[turn]}
      sessions.unshift(session)
      if(!controller){await openSession(session);follow(turn)}
    }catch(e){toast(e.message)}
  }
}

async function follow(turn,resume=false){
  if(controller)return
  controller=turn
  turn.error=''
  $('#send').title='暂停执行';$('#send').replaceChildren(icon('stop'))
  input.required=false
  render();scroll.scrollTop=scroll.scrollHeight
  try{
    if(!turn.run){
      const data=await requestRun('',{question:turn.q,thread_id:current.id})
      turn.run=data.run_id
      sessionStorage.setItem('dataagent.run.'+turn.run,'1')
    }
    const path='/'+turn.run
    if(resume){
      await requestRun(path+'/resume',{})
      turn.paused=false
    }
    for(let attempt=0;!turn.done;attempt++){
      try{
        const res=await fetch('/agent/runs'+path+'/stream',{
          headers:{Authorization:'Bearer '+token,'Last-Event-ID':turn.cursor||'0-0'}})
        if(!res.ok)throw Error('连接失败，HTTP '+res.status)
        for await(const [name,data,id] of events(res.body)){
          if(name==='progress'){
            const stick=scroll.scrollHeight-scroll.scrollTop-scroll.clientHeight<80
            turn.logs.push(data.message)
            const pre=feed.lastChild.querySelector('pre')
            if(pre){pre.textContent=turn.logs.join('\n');pre.scrollTop=pre.scrollHeight}
            if(stick)scroll.scrollTop=scroll.scrollHeight
          }
          if(name==='report')turn.report=data
          if(name==='error')turn.error=data.message
          if(name==='done')turn.done=true
          turn.cursor=id
          attempt=0
        }
        if(!turn.done){
          const state=await requestRun(path)
          if(state.status==='paused'||state.status==='interrupted'){
            turn.paused=true
            turn.error=state.status==='paused'?'已暂停，执行进度已保存。':'执行节点已离线，可尝试从最近的检查点继续。'
            return
          }
          throw Error('事件连接中断')
        }
      }catch(e){
        if(attempt>=5)throw e
        await new Promise(resolve=>setTimeout(resolve,Math.min(500*2**attempt,5000)))
      }
    }
    sessionStorage.removeItem('dataagent.run.'+turn.run)
  }catch(e){
    turn.error=e.message
  }finally{
    controller=null;input.required=true
    $('#send').title='发送问题';$('#send').replaceChildren(icon('send'))
    render();feed.lastChild.scrollIntoView({block:'start'})
  }
}
$('#auth').onsubmit=async e=>{
  e.preventDefault()
  const value=$('#token').value.trim()
  if(!/^[\x21-\x7e]+$/.test(value)){ $('#hint').textContent='请检查令牌是否包含空格或非 ASCII 字符';return }
  if(token && value!==token){
    if(controller)return toast('请等待当前任务结束或暂停后再切换用户')
    sessions.length=saved.length=0
    current=examples[0];input.value='';loading=null;pending=false
    render()
  }
  token=value;dialog.close()
  if(pending){
    submit()
    await loadSaved()
  }else if(await loadSaved()){await restoreRuns();navigation();toast('已连接，历史会话已更新')}
}
dialog.onclose=()=>$('#token').value=''
$('#cancel').onclick=()=>dialog.close()
$('#connection').onclick=$('#settings').onclick=()=>auth()
$('#connection').title='设置服务访问令牌'
$('#new').onclick=newSession
$('#menu').onclick=$('#shade').onclick=()=>document.body.classList.toggle('fold')
$('#filter').oninput=navigation
$('#composer').onsubmit=e=>{e.preventDefault();submit()}
input.oninput=resize
input.onkeydown=e=>{
  if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){
    e.preventDefault();if(!controller)submit()
  }
}
$('#export').onclick=()=>{
  const reports=current.turns.filter(t=>t.report).map(t=>({question:t.q,...t.report}))
  const blob=new Blob([JSON.stringify({sample:!!current.sample,reports},null,2)],{type:'application/json'})
  const link=el('a')
  link.href=URL.createObjectURL(blob);link.download='DataAgent-'+current.title+'.json'
  link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000)
}
render()
