import { $, $$, icon, button, esc, num, date, rich } from './ui.js'

const token = $('meta[name=session]').content
const size = 30, windowSize = 36
const labels = {chats:'Our history',saved:'Bookmarks',media:'Media',memory:'Memory review'}
const narrow = matchMedia('(max-width: 800px)')
let route = {}, snapshots = [], snapshot, thread, rows = []
let generation = 0, listing = 0, queryTimer, toastTimer, pollTimer
let filters = {}, offset = 0, importGeneration = -1
const objects = new Set()

async function api(name, args={}, demo=!!route.demo) {
  const res = await fetch('/api/'+name, {
    method:'POST', headers:{'Content-Type':'application/json','X-Archive':token},
    body:JSON.stringify({...args,demo})
  })
  if (res.status === 403) throw Error('This session ended. Reload the page to reconnect.')
  if (!res.ok) throw Error((await res.json()).error || 'Could not open this item.')
  return name === 'asset' ? res.blob() : res.json()
}
function toast(text) {
  clearTimeout(toastTimer)
  $('#toast').textContent = text
  $('#toast').hidden = false
  toastTimer = setTimeout(()=>$('#toast').hidden=true, 3200)
}
function detail(title, html) {
  $('#detail h2').textContent = title
  $('#detail .content').innerHTML = html
  $('#detail').showModal()
  return $('#detail .content')
}
async function copy(text, confirm='Copied') {
  try { await navigator.clipboard.writeText(text); toast(confirm) }
  catch { detail('Copy text',`<textarea readonly>${esc(text)}</textarea>`).querySelector('textarea').select() }
}
function download(blob, name) {
  const a=document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = name
  a.click()
  setTimeout(()=>URL.revokeObjectURL(a.href),30000)
}
function downloadJSON(value,name) {
  download(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}), name)
}
const empty = (title,desc='',name='stars') => `<div class="empty">${icon(name)}<h3>${esc(title)}</h3><p>${esc(desc)}</p></div>`
const locator = (node=route.node) => ({snapshot:route.s,chat:route.chat,node})
const plural = (n,word) => num(n)+' '+word+(n===1?'':word.endsWith('ch')?'es':'s')
function params(data) {
  return new URLSearchParams(Object.entries(data).filter(([,v])=>v!=='' && v!=null && v!==false)).toString()
}
function link(data) {
  return location.origin+location.pathname+'#'+params(data)
}
function write(data,replace=false) {
  // Search changes the list only. Preserve even the original form of a source URL.
  const url=data ? link(data) : location.href
  history[replace?'replaceState':'pushState']({filters,query:$('#query').value,scope:$('#scope').value,offset},'',url)
}
function go(data,replace=false) {
  write(data,replace)
  render()
}
function resetQuery() {
  clearTimeout(queryTimer)
  filters = {}
  offset = 0
  $('#query').value=''
  $('#scope').value='chats'
}
function switchTab(tab) {
  resetQuery()
  go({demo:route.demo,s:route.s,tab})
}
function openChat(chat,node='',leaf='',page=0) {
  go({s:route.s,demo:route.demo,tab:route.tab==='saved'?'saved':'chats',chat,node,leaf,page:page||''})
}
function clearObjects() {
  observer.disconnect()
  for(const u of objects) URL.revokeObjectURL(u)
  objects.clear()
}
function searchPlaceholder() {
  $('#query').placeholder=narrow.matches ? 'Search archive…':'Search conversations and messages…'
}
narrow.addEventListener('change',searchPlaceholder)
searchPlaceholder()
function updateNav() {
  $('#start').hidden = !!snapshot
  $('#workspace').hidden = !snapshot
  $('nav').hidden = !snapshot
  $('.snapshot').hidden = !snapshots.length
  $('#snapName').textContent = snapshot?.label || 'Choose archive'
  $('#snap').replaceChildren(...snapshots.map(s=>new Option(s.label+' · '+s.id.slice(0,6),s.id)))
  if (route.demo) $('#snap').add(new Option('Exit sample','exit'))
  $('#snap').value=route.s || ''
  for (const el of $$('[data-tab]')) el.setAttribute('aria-current',String(route.tab===el.dataset.tab))
  document.body.classList.toggle('reading',Boolean(route.chat&&['saved','chats'].includes(route.tab)))
  if(!route.chat||!snapshot||narrow.matches) document.body.classList.remove('focused')
  if (!snapshot) return
  const tab=route.tab
  $('#heading').textContent=labels[tab]
  $('#stats').textContent=[
    plural(snapshot.chats,'conversation'),plural(snapshot.messages,'message'),plural(snapshot.assets,'attachment')
  ].join('   ·   ')
  $('#find').hidden=tab!=='chats'
  $('#columns').hidden=tab==='media'||tab==='memory'
  $('#wide').hidden=!$('#columns').hidden
  $('#scopeLabel').hidden=tab!=='chats'
  if(tab==='saved') $('#stats').textContent='Messages saved for a closer look, available to the archive MCP.'
  if(tab==='media') $('#stats').textContent='Open an attachment to find the conversation it came from.'
  if(tab==='memory') $('#stats').textContent='Follow the archive review and trace a memory back to its source.'
}
function failed(msg) {
  document.body.classList.remove('focused','reading')
  $('#workspace').hidden=false
  $('#start').hidden=true
  $('#hero').hidden=$('#columns').hidden=true
  $('#wide').hidden=false
  $('#wide').innerHTML=empty('This link could not be opened',msg,'link')+'<button class="glass center" id="restart">Return to archive</button>'
  $('#restart').onclick=()=>{ resetQuery();go({demo:route.demo},true) }
}
async function render() {
  const current=++generation
  media=[]
  ++listing
  clearTimeout(queryTimer)
  clearObjects()
  thread=null
  $('#reader').replaceChildren()
  $('#wide').replaceChildren()
  $('#hero').hidden=false
  const previous=route
  route=Object.fromEntries(new URLSearchParams(location.hash.slice(1)))
  if(route.demo!=='1') delete route.demo
  if(!Object.hasOwn(labels,route.tab)) route.tab='chats'
  if(route.s!==previous.s || route.demo!==previous.demo || route.tab!==previous.tab) {
    rows=[]
    $('#list').replaceChildren()
    $('#count').textContent='Loading…'
    $('#paging').hidden=true
    $('#snap').disabled=true
  }
  if($('#detail').open) $('#detail').close()
  try {
    const all = await api('snapshots')
    if(current!==generation) return
    $('#snap').disabled=false
    snapshots=all
    if(!route.s && !route.chat && !route.node && all.length) {
      route.s=all[0].id
      write(route,true)
    }
    snapshot=all.find(s=>s.id===route.s)
    updateNav()
    if(route.s && !snapshot) return failed('Import the original backup to open this exact source.')
    if((route.node && !route.chat)||(route.chat && !route.s)) return failed('This source link is incomplete.')
    if(!snapshot) return
    if(route.tab==='memory') return await memoryPage(current)
    if(route.tab==='media') return await mediaPage(current)
    const explicit=!!route.chat
    if(explicit) readThread(current)
    else $('#reader').innerHTML=empty('Choose a conversation')
    const fresh=await loadList()
    if(!fresh || current!==generation || explicit || !rows.length || narrow.matches) return
    route.chat=rows[0].chat
    route.node=rows[0].node
    write(route,true)
    updateNav()
    highlight()
    await readThread(current)
  } catch(e) { if(current===generation) failed(e.message) }
}
function pager(total,pageSize) {
  if(total<=pageSize) return ''
  return `<button class="icon" aria-label="Previous page" data-move="-1" ${offset===0?'disabled':''}>${icon('left')}</button>
    <span>${num(offset+1)}–${num(Math.min(total,offset+pageSize))} of ${num(total)}</span>
    <button class="icon" aria-label="Next page" data-move="1" ${offset+pageSize>=total?'disabled':''}>${icon('right')}</button>`
}
function highlight() {
  let matched=false
  for (const b of $$('#list [data-row]')) {
    const r=rows[Number(b.dataset.row)]
    const active = r.chat===route.chat && (!r.node||r.node===route.node)
    b.classList.toggle('active',active)
    if(active) { b.setAttribute('aria-current','true');matched=true }
    else b.removeAttribute('aria-current')
  }
  const badge=$('#outside')
  if(badge) badge.hidden=matched||!route.chat
}
async function loadList() {
  const ticket=++listing
  const saved=route.tab==='saved'
  const messages=!saved && $('#scope').value==='messages'
  const args={snapshot:route.s,offset,limit:size}
  const filterSize=Object.values(filters).filter(Boolean).length
  $('#filterCount').hidden=!filterSize
  $('#filterCount').textContent=filterSize
  $('#scopeLabel span').textContent=messages?'Messages':'Chats'
  const query=$('#query').value.trim()
  if(!saved) Object.assign(args,filters,{query})
  $('#list').setAttribute('aria-busy','true')
  try {
    const data=await api(saved?'bookmarks':messages?'search':'browse',args)
    if(ticket!==listing) return
    if(data.total && data.total<=offset){offset=0;return loadList()}
    rows=data.items.map(r=>({...r,chat:r.chat||r.id,node:saved?r.node:messages?r.id:r.match}))
    $('#count').textContent=saved?plural(data.total,'bookmark'):query||filterSize?num(data.total)+' results':messages?'All messages':'Recent conversations'
    $('#paging').innerHTML=pager(data.total,size)
    $('#paging').hidden=data.total<=size
    const oldPosition=$('#list').scrollTop
    $('#list').innerHTML=rows.map((r,i)=>{
      const when=r.updated??r.created
      const detail=saved||messages?`${r.role==='user'?'You':'Assistant'}${r.selected===0?' · Alternate':''}`:
        `${plural(r.messages,'message')}${r.branches>1?' <span>·</span> '+icon('branch')+' '+r.branches:''}`
      return `<button class="row" data-row="${i}">
        <span class="rowtitle">${esc(r.title)}</span>
        <span class="snippet">${esc(r.note || r.preview || 'Attachment')}</span>
        <span class="meta">${date(when)} <span>·</span> ${detail}</span>
      </button>`
    }).join('') || (saved?empty('No bookmarks yet','Use the bookmark icon next to a message to save it here.','bookmark'):
      empty('No results','Try a different phrase or clear the filters.','search'))
    $('#list').scrollTop=oldPosition
    highlight()
    return true
  } catch(e) {
    if(ticket===listing) {
      rows=[]
      $('#count').textContent='Search unavailable'
      $('#list').innerHTML=empty('Search unavailable',e.message)
      $('#paging').hidden=true
    }
  } finally { if(ticket===listing) $('#list').removeAttribute('aria-busy') }
}
function search() {
  offset=0
  $('#list').scrollTop=0
  write(null,true)
  loadList()
}
function showFilters() {
  const form=$('#choices')
  const ticket=generation
  api('models',{snapshot:route.s}).then(models=>{
    if(ticket!==generation) return
    form.elements.model.replaceChildren(new Option('All models',''),...models.map(m=>new Option(m,m)))
    for(const k of ['model','role','after','before']) form.elements[k].value=filters[k]||''
    form.elements.all_branches.checked=!!filters.all_branches
    $('#filters').showModal()
  }).catch(e=>toast(e.message))
}
function attachment(item,i) {
  return `<button class="asset" data-asset="${i}" title="${esc(item.name)}">${icon('file')}<span>${esc(item.name)}</span></button>`
}
let media=[]
const observer = new IntersectionObserver(entries=>{
  for(const {target,isIntersecting} of entries) {
    if(!isIntersecting) continue
    observer.unobserve(target)
    if(!target.isConnected) continue
    const item=media[Number(target.dataset.asset)]
    if(!item || item.size>8*1024*1024) continue
    assetBlob(item).then(blob=>{
      if(!target.isConnected||!blob.type.startsWith('image/'))return
      const img=new Image()
      img.alt=item.name
      img.onload=()=>{ if(target.isConnected) target.replaceChildren(img) }
      img.src=item.url
    }).catch(()=>target.classList.add('missing'))
  }
},{rootMargin:'80px'})
function assetBlob(item) {
  if(!item.loading) {
    const ticket=generation
    item.loading=api('asset',{snapshot:route.s,asset:item.id}).then(blob=>{
      if(ticket!==generation) throw Error('This conversation has changed.')
      objects.add(item.url=URL.createObjectURL(blob))
      return blob
    })
  }
  return item.loading
}
async function previewAsset(item) {
  const content=detail('Attachment',`<p>${esc(item.name)}</p><div class="preview">Opening…</div><footer></footer>`)
  const footer=$('footer',content)
  if(item.chat) {
    footer.innerHTML='<button class="glass">Go to message</button>'
    $('button',footer).onclick=()=>{offset=0;resetQuery();openChat(item.chat,item.node)}
  }
  const view=$('.preview',content)
  try {
    const blob=await assetBlob(item)
    if(blob.type.startsWith('image/')) {
      const img=new Image()
      img.onerror=()=>view.textContent='This format can be downloaded and opened on your computer.'
      img.alt=item.name
      img.src=item.url
      view.replaceChildren(img)
    } else if(blob.type.startsWith('audio/')) {
      const audio=new Audio(item.url)
      audio.controls=true
      view.replaceChildren(audio)
    } else view.textContent='Download the file to view it.'
    const b=document.createElement('button')
    b.className='primary'
    b.textContent='Download'
    b.onclick=()=>download(blob,item.name)
    footer.append(b)
  } catch(e) {view.textContent=e.message}
}


function message(m,i) {
  const user=m.role==='user'
  const saved=m.bookmark!==null
  const name=user?'You':'Assistant'
  const prior=i?thread.items[i-1].created:thread.created
  const newDay=date(prior)!==date(m.created)
  return `${newDay?'<div class="day">'+date(m.created)+'</div>':''}<article data-msg="${i}" class="${user?'user':'assistant'} ${route.node===m.id?'target':''}">
    <div class="avatar">${user?icon('person'):'<img src="/nova.svg" alt="">'}</div>
    <div class="entry">
      <div class="byline"><strong>${name}</strong>
        ${m.model?`<span class="model" title="${esc(m.model)}">${esc(m.model)}</span>`:''}
        <time title="${date(m.created)}">${date(m.created,{hour:'numeric',minute:'2-digit'})}</time>
        <div class="tools">
          ${button('copy','Copy text','data-do="copy"')}
          ${button('quote','Citation and export','data-do="cite"')}
          ${button('bookmark',saved?'Edit bookmark':'Bookmark message',`data-do="save" aria-pressed="${saved}"`)}
        </div>
      </div>
      <div class="prose">${rich(m.body,$('#query').value)}</div>
      ${m.assets.map(a=>attachment(a,media.push(a)-1)).join('')}
      ${m.bookmark?`<button class="note" data-do="save">${icon('bookmark')}${esc(m.bookmark)}</button>`:''}
    </div>
  </article>`
}
async function readThread(ticket) {
  const reader=$('#reader')
  const page=Number(route.page||0)
  try {
    const data=await api('thread',{...locator(),leaf:route.leaf||'',offset:page,limit:windowSize})
    if(ticket!==generation)return
    thread=data
    media=[]
    const options=data.leaves.map((l,i)=>`<option value="${i}" ${l.id===data.leaf?'selected':''}>${l.selected?'Selected branch':'Alternate '+i} · ${esc(l.preview)}</option>`)
    const next=data.offset+data.items.length
    const index=data.leaves.findIndex(l=>l.id===data.leaf)
    reader.innerHTML=`<div id="threadhead">
      ${button('left','Back to results','id="back"')}
      <div class="name"><h2>${esc(data.title)}</h2>
        <div class="meta">${date(data.created)} <span>·</span> ${plural(data.total,'message')}
          ${options.length>1?`<span>·</span><label class="branch">${icon('branch')}${index?'Alternate '+index:plural(options.length,'branch')} ${icon('down')}<select id="branch" aria-label="Choose branch">${options.join('')}</select></label>`:''}
        </div>
      </div>
      <div class="tools">
        ${button('link','Copy conversation link','id="permalink"')}
        ${button('code','Download raw conversation','id="raw"')}
        ${button(document.body.classList.contains('focused')?'collapse':'expand','Toggle focus mode','id="focus"')}
      </div>
    </div>
    <div class="scroll" id="turns">
      <div id="outside" hidden>This conversation is outside the current results.</div>
      ${data.offset?`<button class="glass center" data-page="${Math.max(0,data.offset-windowSize)}">Earlier messages</button>`:''}
      ${data.items.map(message).join('')||empty('No visible messages','Choose another branch or download the raw conversation.')}
      ${next<data.total?`<button class="glass center" data-page="${next}">Later messages · ${num(data.total-next)} remaining</button>`:''}
    </div>`
    if($('#branch')) $('#branch').onchange=e=>openChat(data.id,'',data.leaves[+e.target.value].id)
    $('#back').onclick=()=>go({s:route.s,tab:route.tab,demo:route.demo})
    $('#focus').onclick=e=>{
      e.currentTarget.innerHTML=icon(document.body.classList.toggle('focused')?'collapse':'expand')
    }
    $('#permalink').onclick=()=>copy(link({demo:route.demo,s:route.s,chat:route.chat,leaf:data.leaf}),'Conversation link copied')
    $('#raw').onclick=async()=>{
      try {downloadJSON(await api('raw',{snapshot:route.s,chat:route.chat}),'conversation.json')}
      catch(e){toast(e.message)}
    }
    highlight()
    for(const a of $$('.asset',reader)) observer.observe(a)
    const target=$('.target',reader)
    if(target) {
      const scroller=$('#turns')
      scroller.scrollTop=target.getBoundingClientRect().top-scroller.getBoundingClientRect().top-36
    }
  } catch(e) {
    if(ticket!==generation) return
    reader.innerHTML=empty('Source unavailable',e.message,'link')+'<button id="return" class="glass center">Back to results</button>'
    $('#return').onclick=()=>switchTab(route.tab)
  }
}
function editBookmark(m) {
  const keys=locator(m.id)
  const saved=m.bookmark!==null
  const content=detail(saved?'Edit bookmark':'Bookmark message',`<blockquote>${esc(m.body.slice(0,300)||'Attachment')}</blockquote>
    <label>Note <span>(optional)</span><textarea maxlength="1000" placeholder="What do you want to remember?">${esc(m.bookmark)}</textarea></label>
    <small>${route.demo?'Sample bookmarks last until the server closes.':'Saved locally for review through the archive MCP.'}</small>
    <footer>${saved?'<button id="remove">Remove</button>':''}<button class="primary" id="save">Save bookmark</button></footer>`)
  $('textarea',content).focus()
  const save=async remove=>{
    const note=$('textarea',content).value.trim()
    try {
      await api('bookmark',{...keys,note,remove})
      $('#detail').close()
      m.bookmark=remove?null:note
      const i=thread?.items.indexOf(m)??-1
      if(i>=0) {
        const item=$(`article[data-msg="${i}"]`)
        const b=$('[data-do="save"]',item)
        b.setAttribute('aria-pressed',String(!remove))
        b.title=remove?'Bookmark message':'Edit bookmark'
        b.setAttribute('aria-label',b.title)
        $('.note',item)?.remove()
        if(!remove && note) $('.entry',item).insertAdjacentHTML('beforeend',`<button class="note" data-do="save">${icon('bookmark')}${esc(note)}</button>`)
      }
      toast(remove?'Bookmark removed':'Bookmark saved')
      if(route.tab==='saved') await loadList()
    } catch(e){toast(e.message)}
  }
  $('#save').onclick=()=>save(false)
  if(saved) $('#remove').onclick=()=>save(true)
}
async function citation(m) {
  const keys=locator(m.id), leaf=thread.leaf, ticket=generation
  try {
    const c=await api('citation',keys)
    if(ticket!==generation)return
    const box=detail('Message source',`<blockquote>${esc(m.body.slice(0,320)||'Attachment')}</blockquote>
      <small class="source">${esc(c.source)}</small>
      <footer><button id="copySource" class="glass">${icon('copy')} Copy citation</button><button class="glass" id="copyURL">${icon('link')} Copy link</button></footer>
      <h3>Export for chat</h3>
      <p>Download this message with up to two messages on each side from the same branch. The JSON includes full text and citations. Check it before sharing it with a chat that has Nova Memory connected.</p>
      <button class="primary" id="packet">${icon('download')} Export for chat</button>`)
    $('#copySource',box).onclick=()=>copy(c.source,'Citation copied')
    $('#copyURL',box).onclick=()=>copy(link({demo:route.demo,s:route.s,chat:route.chat,node:m.id,leaf}),'Message link copied')
    $('#packet',box).onclick=async()=>{
      try {downloadJSON(await api('packet',{...keys,leaf}),'archive-exchange.json')}
      catch(e) { toast(e.message) }
    }
  } catch(e){toast(e.message)}
}
async function mediaPage(ticket) {
  const result=await api('gallery',{snapshot:route.s,offset,limit:size})
  if(ticket!==generation)return
  media=result.items
  $('#wide').innerHTML=media.length?`<div class="grid">${media.map(attachment).join('')}</div>
    <div class="pager">${pager(result.total,size)}</div>`:empty('No linked files','Import a backup folder or ZIP to browse its attachments.','image')
  $('#wide').scrollTop=0
  for(const el of $$('.asset')) observer.observe(el)
}
async function memoryPage(ticket) {
  const d=await api('activity',{snapshot:route.s})
  if(ticket!==generation)return
  $('#wide').innerHTML=`<div class="memory">
    <div>
      <div class="overline">Branch review</div>
      <h2>${num(d.done)} of ${num(d.branches)} branches complete</h2>
      <progress value="${d.done}" max="${d.branches||1}"></progress>
      <p>${plural(d.gaps,'deferred branch')} · ${plural(d.bookmarks,'bookmark')}</p>
      <button class="glass" data-tab="saved">${icon('bookmark')} Open bookmarks</button>
      <h3>Recent checkpoints</h3>
      ${d.items.map((r,i)=>`<button class="reviewRow" data-history="${i}"><strong>${esc(r.title)}</strong><span>${esc(r.gap|| (r.done?'Complete':'In progress'))} ${icon('right')}</span></button>`).join('')||'<p>No checkpoints yet. The archive MCP records progress here after each reviewed batch.</p>'}
    </div>
    <div>
      <div class="overline">Nova Memory</div>
      <h2>Trace a memory</h2>
      <p>Paste a citation or its archive URI to reopen the exact message, even on another branch.</p>
      <form id="resolve"><input required aria-label="Archive citation" placeholder="nova-archive://…"><button class="primary">Open</button></form>
      <p class="error" id="resolveError"></p>
      <h3>Review with MCP</h3>
      <p>The local archive server supplies search, sources, and checkpoints. A client with access to both servers can save selected memories through Nova Memory.</p>
      <button id="config" class="glass">${icon('code')} Connection details</button>
    </div>
  </div>`
  $('#config').onclick=()=>detail('Local MCP connection',`<p>Start the archive tools from a local MCP client with Python 3.11 or newer and the project folder as its working directory.</p>
    <pre>python -m pip install -r requirements-mcp.txt</pre>
    <pre>python -m archive.mcp_server</pre>
    <p>See docs/MCP.md for client configuration. The sample is isolated from MCP. Hosted chats can use <strong>Export for chat</strong> from a message’s citation menu.</p>
    <small>Selected snapshot</small><div class="source">${esc(route.s)}</div>`)
  $('#resolve').onsubmit=e=>{
    e.preventDefault()
    try {
      const match=$('#resolve input').value.match(/nova-archive:\/\/([^/\s]+)\/([^/\s]+)\/([^/\s]+)/)
      if(!match) throw Error('Paste a complete Nova Archive source.')
      const [s,chat,node]=match.slice(1).map(decodeURIComponent)
      if(!snapshots.some(x=>x.id===s)) throw Error('This snapshot is unavailable. Import its original export.')
      resetQuery()
      go({s,chat,node,demo:route.demo})
    } catch(err){ $('#resolveError').textContent=err.message }
  }
  for(const el of $$('[data-history]')) el.onclick=()=>{
    const r=d.items[+el.dataset.history]
    openChat(r.chat,r.last_node,r.leaf)
  }
}


function importState(state) {
  clearTimeout(pollTimer)
  pollTimer=null
  const busy=state.status==='running'
  $('#load').hidden=busy
  $('#progress').hidden=!busy
  $('#progress p').textContent=state.detail || 'Opening backup'
  $('#loadError').textContent=state.status==='error'?state.detail:''
  if(busy) pollTimer=setTimeout(async()=>{
    try{importState(await api('status',{},false))}
    catch(err){importState({status:'error',detail:err.message})}
  },500)
  if(state.status==='ready'){
    const follow=$('#importer').open && generation===importGeneration
    $('#importer').close()
    $('#load').reset()
    if(follow) {
      resetQuery()
      go({s:state.snapshot})
    } else if(!route.demo) {
      // A background import must never replace a source opened in the meantime.
      const ticket=generation
      api('snapshots').then(all=>{
        if(ticket!==generation) return
        snapshots=all
        snapshot=all.find(s=>s.id===route.s)
        if(snapshot || !route.s) updateNav()
      }).catch(err=>toast(err.message))
    }
    toast(follow?'Archive ready':'Import complete. Choose the new archive when ready.')
  } else if(state.status==='error' && !$('#importer').open) toast(state.detail)
}
async function showImporter() {
  $('#importer').showModal()
  importGeneration=generation
  $('#load .primary').disabled=true
  try {
    const state=await api('status',{},false)
    if(state.status==='running') importState(state)
    else if(!pollTimer) importState({status:'idle'})
  } catch(e){$('#loadError').textContent=e.message}
  finally {$('#load .primary').disabled=false}
}
$('#load').onsubmit=async e=>{
  e.preventDefault()
  const args=Object.fromEntries(new FormData(e.target))
  $('#loadError').textContent=''
  $('#load .primary').disabled=true
  try {importState(await api('import',args,false))}
  catch(err){$('#loadError').textContent=err.message}
  finally {$('#load .primary').disabled=false}
}
for(const b of $$('[data-pick]')) b.onclick=async()=>{
  b.disabled=true
  try{
    const data=await api('pick',{kind:b.dataset.pick},false)
    if(data.source) $('#load [name=source]').value=data.source
  } catch(e){$('#loadError').textContent=e.message}
  finally {b.disabled=false}
}
$('#cancel').onclick=async()=>{
  try {await api('cancel',{},false)}
  catch(e){$('#loadError').textContent=e.message}
}
$('#choices').onsubmit=e=>{
  e.preventDefault()
  const form=e.target
  if(form.after.value && form.before.value && form.after.value>form.before.value)
    return toast('Choose an end date on or after the start date.')
  filters=Object.fromEntries(new FormData(form))
  filters.all_branches=form.elements.all_branches.checked
  $('#filters').close()
  search()
}
$('#filter').onclick=showFilters
$('#reset').onclick=()=>{filters={};$('#filters').close();search()}
$('#query').oninput=()=>{
  ++listing
  clearTimeout(queryTimer)
  queryTimer=setTimeout(search,260)
}
$('#query').onkeydown=e=>{
  if(e.key==='Enter'){clearTimeout(queryTimer);search()}
}
$('#scope').onchange=search
$('#example').onclick=()=>go({demo:'1'})
$('#home').onclick=()=>{resetQuery();go(route.demo?{}:{s:snapshot?.id})}
$('#snap').onchange=e=>{resetQuery();go(e.target.value==='exit'?{}:{s:e.target.value})}
$('#help').onclick=()=>detail('Nova Archive',`<p>A private reader for ChatGPT exports. Import a ZIP or folder, search across branches, and bookmark the moments you want to revisit.</p>
  <p>Press <kbd>/</kbd> to search, use quotation marks for a phrase, or choose Messages to see each match. The quote icon on a message opens its citation and export options.</p>
  <h3>What’s new in 2.0</h3><p>Local SQLite search, split export support, alternate branches, source citations and resumable MCP review.</p>
  <small>Text and raw records are stored in an unencrypted local database. Media stays in the original backup. The sample contains fictional conversations.</small>
  ${route.demo?'<footer><button class="glass" id="exit">Exit sample</button></footer>':''}`)
for(const el of $$('[data-i]')) el.outerHTML=icon(el.dataset.i)
document.addEventListener('click',e=>{
  const b=e.target.closest('button')
  if(!b)return
  const d=b.dataset
  if('close' in d) return b.closest('dialog').close()
  if(b.id==='exit') { resetQuery();return go({}) }
  if('import' in d) return showImporter()
  if(d.tab) return switchTab(d.tab)
  if(d.row!==undefined){
    const r=rows[+d.row]
    if(!r || !b.isConnected) return
    return openChat(r.chat,r.node)
  }
  if(d.move){
    offset+=Number(d.move)*size
    if(route.tab==='media') return go(route)
    $('#list').scrollTop=0
    write(null,true)
    return loadList()
  }
  if('asset' in d) return previewAsset(media[+d.asset])
  if('page' in d) return openChat(route.chat,'',thread.leaf,Number(d.page))
  if(d.do){
    const m=thread.items[+b.closest('[data-msg]').dataset.msg]
    if(d.do==='copy')return copy(m.body)
    if(d.do==='save')return editBookmark(m)
    if(d.do==='cite')return citation(m)
  }
})
for(const modal of $$('dialog')) modal.addEventListener('click',e=>{
  if(e.target!==modal)return
  const b=modal.getBoundingClientRect()
  if(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom) modal.close()
})
$('#detail').onclose=()=>$('#detail .content').replaceChildren()
$('#importer').onclose=()=>{ if(importGeneration===generation) importGeneration=-1 }
document.addEventListener('keydown',e=>{
  if($('dialog[open]')||/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return
  if(e.key==='Escape'&&document.body.classList.contains('focused')) $('#focus')?.click()
  if(e.key==='/' && route.tab==='chats' && snapshot){
    e.preventDefault()
    if(narrow.matches && route.chat)go({s:route.s,demo:route.demo})
    document.body.classList.remove('focused')
    $('#query').focus()
  }
})
window.addEventListener('popstate',()=>{
  resetQuery()
  const s=history.state
  if(s){ filters=s.filters||{}; offset=s.offset||0; $('#scope').value=s.scope||'chats'; $('#query').value=s.query||'' }
  render()
})
render()
