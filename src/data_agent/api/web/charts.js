export const $ = selector => document.querySelector(selector)
export function el(tag, cls='', text='') {
  const node = document.createElement(tag)
  node.className = cls
  node.textContent = text
  return node
}
const paths = {
  plus:'M12 4v16M4 12h16', search:'M17 17l5 5M19 10.5a8.5 8.5 0 1 1-17 0 8.5 8.5 0 0 1 17 0',
  send:'M12 20V4m-7 7 7-7 7 7', download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  panel:'M3 4h18v16H3zM9 4v16', chat:'M4 4h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H9l-6 3V5a1 1 0 0 1 1-1z',
  gear:'M4 6h5m4 0h7M4 18h10m4 0h2M9 4h4v4H9zM14 16h4v4h-4zM4 12h2m4 0h10M6 10h4v4H6z',
  database:'M3 6c0-5 18-5 18 0s-18 5-18 0v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0',
  line:'M3 3v18h18M6 15l5-6 4 3 6-8', bar:'M4 20V10h3v10zm7 0V4h3v16zm7 0V8h3v12z',
  pie:'M10 3a9 9 0 1 0 11 11H10zM14 2v8h8a9 9 0 0 0-8-8z',
  scatter:'M3 3v18h18M7 15h1m1-5h1m4 3h1m-2-6h1m4-2h1m-1 5h1',
  table:'M3 4h18v16H3zM3 10h18M3 15h18M10 10v10',
  code:'M7 6l-6 6 6 6m10-12 6 6-6 6M14 3l-4 18', arrow:'M5 19 19 5M6 5h13v13',
  stop:'M6 6h12v12H6z'
}
function svg(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg',tag)
  for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,v)
  return node
}
export function icon(name) {
  const node = svg('svg',{class:'icon',viewBox:'0 0 24 24',fill:'none',stroke:'currentColor',
    'stroke-width':1.8,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true})
  node.append(svg('path',{d:paths[name]}))
  return node
}
export function button(text, click, image) {
  const node=el('button','',text)
  node.type='button'
  node.onclick=click
  if(image) node.prepend(icon(image))
  return node
}
function table(rows, keys) {
  const box=el('div','sheet'), grid=el('table')
  const header=grid.insertRow()
  for(const k of keys) header.append(el('th','',k))
  for(const row of rows) {
    const tr=grid.insertRow()
    for(const k of keys) tr.insertCell().textContent=row[k] ?? 'NULL'
  }
  box.append(grid)
  return box
}
const format = n => n.toLocaleString('zh-CN',{maximumSignificantDigits:10})
const numeric = x => (typeof x==='number'||typeof x==='string' && x.trim()!=='') && Number.isFinite(+x)
const types={line:'折线图',bar:'柱状图',pie:'饼图',scatter:'散点图',table:'数据表'}
const colors=['#6554e8','#18b4a0','#ffad49','#4a8df4','#ed7189','#9665ce','#73b549','#c87d46','#498493','#927986']
function ring(root, labels, values, tip, w, h) {
  const total=values.reduce((a,b)=>a+b,0)
  const compact=w<470, size=compact?160:Math.min(h, w*.46)
  const cx=compact?w/2:w*.24,cy=size/2,r=size*.345
  const percent=v=>(v/total*100).toFixed(1)+'%'
  const text=(x,y,value,anchor='start',weight=400)=>{
    const t=svg('text',{x,y,'text-anchor':anchor,'font-weight':weight})
    t.textContent=value
    root.append(t)
    return t
  }
  const summary=text(cx,cy-5,'分组合计','middle')
  const amount=text(cx,cy+16,format(total),'middle',650)
  amount.style.fill='#24243c'
  let start=0
  labels.forEach((label,i)=>{
    const value=values[i],fraction=value/total, color=colors[i]
    const point=f=>[cx+r*Math.sin(2*Math.PI*f),cy-r*Math.cos(2*Math.PI*f)].join(' ')
    const stroke={fill:'none',stroke:color,'stroke-width':size*.142}
    const arc=fraction===1?svg('circle',{cx,cy,r,...stroke}):svg('path',{
      ...stroke,d:'M '+point(start)+' A '+r+' '+r+' 0 '+(fraction>.5?1:0)+' 1 '+point(start+fraction)
    })
    start+=fraction
    if(value)root.append(arc)
    const x=compact?10:w*.51,y=(compact?size+17:(h-labels.length*25)/2+15)+i*25
    root.append(svg('circle',{cx:x,cy:y-4,r:5,fill:color}))
    const max=Math.max(3,Math.floor((w-x-158)/13))
    text(x+14,y,label.length>max?label.slice(0,max)+'…':label)
    text(w-73,y,format(value),'end',550)
    text(w-6,y,percent(value),'end')
    const row=svg('rect',{x:x-8,y:y-17,width:w-x+8,height:24,fill:'transparent'})
    root.append(row)
    for(const target of [arc,row]){
      target.onpointerenter=()=>{
        arc.setAttribute('stroke-width',size*.17)
        summary.textContent=percent(value)
        amount.textContent=format(value)
        tip.textContent=label+' · '+format(value)+' · '+percent(value)
        tip.style.left='50%';tip.style.top='0';tip.hidden=false
      }
      target.onpointerleave=()=>{
        arc.setAttribute('stroke-width',size*.142)
        summary.textContent='分组合计';amount.textContent=format(total);tip.hidden=true
      }
    }
  })
}
function download(box,title,caption){
  const plot=box.querySelector('svg')
  if(!plot)return
  const w=box.clientWidth,h=box.clientHeight
  const root=svg('svg',{width:w+40,height:h+92,viewBox:'0 0 '+(w+40)+' '+(h+92)})
  root.append(svg('rect',{width:'100%',height:'100%',fill:'white'}))
  for(const [y,size,content] of [[29,16,title],[51,13,caption]]){
    const t=svg('text',{x:20,y,'font-size':size,'font-family':'sans-serif',fill:'#252943'})
    t.textContent=content
    root.append(t)
  }
  const copy=plot.cloneNode(true)
  copy.setAttribute('x',20);copy.setAttribute('y',66)
  copy.setAttribute('width',w);copy.setAttribute('height',h)
  copy.setAttribute('font-family','sans-serif');copy.setAttribute('font-size',12)
  copy.setAttribute('fill','#666f83')
  root.append(copy)
  const link=el('a')
  link.download=title.replace(/[^一-龥\w.-]/g,'_')+'.svg'
  link.href=URL.createObjectURL(new Blob([new XMLSerializer().serializeToString(root)],{type:'image/svg+xml'}))
  link.click()
  setTimeout(()=>URL.revokeObjectURL(link.href),1500)
}

let serial=0
function draw(box, labels, values, mode) {
  const w=box.clientWidth
  if(!w) return
  box.style.height=mode==='pie'?(w<470?178+25*values.length:Math.max(220,25*values.length+24))+'px':''
  const h=box.clientHeight
  const root=svg('svg',{role:'img','aria-label':types[mode]})
  const tip=el('div','tip')
  tip.hidden=true
  box.replaceChildren(root,tip)
  const add=(tag,attrs,text)=>{
    const node=svg(tag,attrs)
    if(text!==undefined) node.textContent=text
    root.append(node)
    return node
  }
  if(mode==='pie')return ring(root,labels,values,tip,w,h)
  const low=Math.min(0,...values),high=Math.max(0,...values)
  const rough=(high-low || 1)/4, power=10**Math.floor(Math.log10(rough))
  const step=[1,2,2.5,3,4,5,10].find(x=>x*power>=rough)*power
  const bottom=Math.floor(low/step)*step,top=Math.ceil(high/step)*step || (low?0:step)
  const left=Math.min(w*.29,Math.max(format(top).length,format(bottom).length)*7+15)
  const width=w-left-23, n=values.length, band=width/n
  const scatter=mode==='scatter'
  const xs=scatter?labels.map(Number):[]
  const min=Math.min(...xs),max=Math.max(...xs)
  const x=i=>scatter?left+width*(max===min ? 0.5 : (xs[i]-min)/(max-min)):
    left+(mode==='bar'?band*(i+.5):width*i/(n-1))
  const y=v=>12+(h-43)*(top-v)/(top-bottom)
  for(let i=0;i<=Math.round((top-bottom)/step);i++){
    const v=bottom+step*i
    add('line',{x1:left,x2:w-23,y1:y(v),y2:y(v),stroke:'#e4e6ef','stroke-dasharray':v?'4 4':'0'})
    add('text',{x:left-10,y:y(v)+4,'text-anchor':'end'},format(v))
  }
  const color='#6356ed'
  if(mode==='line'){
    const id='fade'+(++serial), gradient=add('linearGradient',{id,x1:0,x2:0,y1:0,y2:1})
    for(const [offset,opacity] of [[0,.22],[1,.01]]) gradient.append(svg('stop',{offset,'stop-color':color,'stop-opacity':opacity}))
    const points=values.map((v,i)=>x(i)+','+y(v)).join(' ')
    add('polygon',{points:x(0)+','+y(0)+' '+points+' '+x(n-1)+','+y(0),fill:'url(#'+id+')'})
    add('polyline',{points,stroke:color,'stroke-width':2.7,'stroke-linejoin':'round',fill:'none'})
  }
  if(scatter){
    const ticks=w<450?2:4
    for(let i=0;i<=ticks;i++){
      if(max===min && i!==ticks/2)continue
      const value=min+(max-min)*i/ticks
      add('text',{x:left+width*i/ticks,y:h-7,'text-anchor':'middle'},format(+value.toPrecision(5)))
    }
  }
  const stride=Math.ceil(n*65/width)
  values.forEach((v,i)=>{
    if(mode==='bar'){
      const size=Math.min(band*.58,68)
      add('rect',{x:x(i)-size/2,y:Math.min(y(v),y(0)),width:size,height:Math.abs(y(0)-y(v)),rx:3,fill:color})
    }else if(scatter){
      add('circle',{cx:x(i),cy:y(v),r:5,fill:color,opacity:.7})
    }else if(n<=60) add('circle',{cx:x(i),cy:y(v),r:4,fill:'white',stroke:color,'stroke-width':2.3})
    if(!scatter && i%stride===0){
      const label=labels[i].replace(/^\d{4}-(\d\d-\d\d)$/,'$1')
      add('text',{x:x(i),y:h-7,'text-anchor':'middle'},label.length>8?label.slice(0,6)+'…':label)
    }
  })
  const dot=add('circle',{r:5,fill:color,stroke:'white','stroke-width':2,visibility:'hidden'})
  root.onpointermove=e=>{
    const px=e.clientX-root.getBoundingClientRect().left-left
    const py=e.clientY-root.getBoundingClientRect().top
    const distance=j=>Math.hypot(px+left-x(j),py-y(values[j]))
    const i=scatter?values.reduce((best,_,j)=>distance(j)<distance(best)?j:best,0):
      Math.max(0,Math.min(n-1,mode==='bar'?Math.floor(px/band):Math.round(px*(n-1)/width)))
    dot.setAttribute('visibility','visible')
    dot.setAttribute('cx',x(i)); dot.setAttribute('cy',y(values[i]))
    tip.hidden=false
    tip.textContent=labels[i]+' · '+format(values[i])
    const half=tip.offsetWidth/2
    tip.style.left=Math.max(half,Math.min(w-half,x(i)))+'px'
    tip.style.top=(y(values[i])<42?y(values[i])+9:y(values[i])-40)+'px'
  }
  root.onpointerleave=()=>{tip.hidden=true; dot.setAttribute('visibility','hidden')}
}
const redraw=new ResizeObserver(entries=>entries.forEach(({target})=>target.paint()))
export function clearCharts(){redraw.disconnect()}
function selectField(fields,current,description,change){
  if(fields.length===1)return el('span','',current)
  const select=el('select')
  select.setAttribute('aria-label',description)
  fields.forEach(k=>select.add(new Option(k,k)))
  select.value=current
  select.onchange=()=>change(select.value)
  return select
}

export function card(title, rows, spec={}, truncated=false) {
  const node=el('div','card'),head=el('div','toolbar'),tabs=el('div','tabs')
  head.append(el('strong','',title),tabs)
  node.append(head)
  if(!rows.length){node.append(el('p','','没有匹配记录'));return node}
  if(truncated)node.append(el('small','warn','仅显示查询预览，不能代表总体'))
  const keys=Object.keys(rows[0])
  const measures=keys.filter(k=>rows.every(r=>numeric(r[k])&&
    (+r[k]===0||Math.abs(+r[k])>=1e-100&&Math.abs(+r[k])<=1e100)))
  const axes=keys.filter(k=>rows.every(r=>r[k]!=null)&&measures.some(m=>m!==k))
  if(!axes.length||rows.length<2||rows.length>500){
    node.append(table(rows,keys))
    return node
  }
  const isTime=k=>/日期|时间|年月|月份|季度|周期|date|time|month|year|_at/i.test(k)
  let axis=axes.includes(spec.x)?spec.x:axes.find(isTime)||axes.find(k=>!measures.includes(k))||axes[0]
  let field=measures.includes(spec.y)&&axis!==spec.y?spec.y:measures.find(k=>k!==axis)
  let mode=spec.kind|| (isTime(axis)?'line':'bar')
  const label=el('div','legend'),box=el('div','plot')
  const save=button('',()=>download(box,title,axis+' / '+field+(truncated?' · 截断预览':'')),'download')
  save.title='下载 SVG 图表'
  node.append(label,box)
  box.paint=()=>{
    if(mode!=='table')draw(box,rows.map(r=>String(r[axis])),rows.map(r=>Number(r[field])),mode)
  }
  function update(){
    if(mode==='scatter'&&measures.length>=2&&!measures.includes(axis))axis=measures.find(k=>k!==field)
    const fields=measures.filter(k=>k!==axis)
    if(!fields.includes(field))field=fields[0]
    const labels=new Set(rows.map(r=>String(r[axis]).trim()))
    const pie=!truncated && rows.length<=10 && labels.size===rows.length && !labels.has('') &&
      rows.every(r=>+r[field]>=0) && rows.some(r=>+r[field]>0)
    const modes=['line','bar']
    if(pie)modes.push('pie')
    if(measures.length>=2)modes.push('scatter')
    modes.push('table')
    if(!modes.includes(mode))mode='bar'
    tabs.replaceChildren()
    for(const key of modes){
      const b=button('',()=>{mode=key;update()},key)
      b.title=types[key]
      b.setAttribute('aria-label',types[key])
      b.setAttribute('aria-pressed',String(key===mode))
      b.classList.toggle('active',key===mode)
      tabs.append(b)
    }
    label.hidden=mode==='table'
    box.className=label.hidden?'':'plot'
    if(label.hidden){
      box.style.height=''
      box.replaceChildren(table(rows,keys))
      return
    }
    tabs.append(save)
    label.replaceChildren(
      selectField(mode==='scatter'?measures:axes,axis,'选择横轴',next=>{
        if(next===field&&measures.includes(axis))field=axis
        axis=next;update()
      }),
      ' / ',selectField(measures.filter(k=>k!==axis),field,'选择指标',next=>{field=next;update()})
    )
    box.paint()
  }
  redraw.observe(box)
  update()
  return node
}
