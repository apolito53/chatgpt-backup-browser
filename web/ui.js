// No remote icon fonts, Markdown HTML, or third-party scripts.
const strokes = {
  chats:'M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-6 4V6a2 2 0 0 1 2-2ZM7 9h10M7 13h6',
  bookmark:'M6 4q0-1 1-1h10q1 0 1 1v17l-6-4-6 4Z',
  image:'M5 3h14q2 0 2 2v14q0 2-2 2H5q-2 0-2-2V5q0-2 2-2ZM3 17l5-5 4 4 4-5 5 5M10 8a1.5 1.5 0 1 1-3 0 1.5 1.5 0 0 1 3 0',
  network:'M15 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0M8 18a3 3 0 1 1-6 0 3 3 0 1 1 6 0m14 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0M6 15l5-7m2 0 5 7M8 18h8',
  database:'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0m0 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
  down:'m6 9 6 6 6-6',right:'m9 6 6 6-6 6',left:'m15 6-6 6 6 6',plus:'M12 5v14M5 12h14',
  info:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M12 11v5M12 8h.01',
  stars:'M10 3q0 8 9 9-9 1-9 10-1-9-9-10 8-1 9-9ZM19 2v6m-3-3h6m-2 11v4m-2-2h4',
  upload:'M12 16V3m-5 5 5-5 5 5M3 14v5q0 2 2 2h14q2 0 2-2v-5',
  lock:'M6 10h12q2 0 2 2v7q0 2-2 2H6q-2 0-2-2v-7q0-2 2-2Zm1 0V7a5 5 0 0 1 10 0v3M12 14v3',
  search:'M18 10.5a7.5 7.5 0 1 0-15 0 7.5 7.5 0 0 0 15 0ZM16 16l5 5',
  filter:'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0m6 10a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  close:'M6 6l12 12M18 6 6 18',
  file:'M6 3h8l5 5v13H5V3ZM14 3v6h5M9 13h6M9 17h6',
  folder:'M3 5h6l2 2h10v12H3Z',calendar:'M4 5h16v16H4ZM8 3v4m8-4v4M4 10h16',
  copy:'M9 9h12v12H9zM15 6V3H3v12h3',
  link:'M14 7l2-2a4 4 0 0 1 6 6l-4 4a4 4 0 0 1-6 0M10 17l-2 2a4 4 0 0 1-6-6l4-4a4 4 0 0 1 6 0m-4 7 8-8',
  branch:'M6 3v12m3 3a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM6 15c0-5 12-1 12-7m3-3a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  code:'m8 6-6 6 6 6m8-12 6 6-6 6m-2-14-4 16',quote:'M4 6h6v6l-4 6H4l3-6H4ZM14 6h6v6l-4 6h-2l3-6h-3Z',
  person:'M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21a8 6 0 0 1 16 0',
  expand:'M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5',
  collapse:'M3 8h5V3m8 0v5h5M8 21v-5H3m13 5v-5h5',
  download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
}
export const $ = (selector, scope=document) => scope.querySelector(selector)
export const $$ = (selector, scope=document) => [...scope.querySelectorAll(selector)]
export const esc = text => String(text ?? '').replace(/[&<>"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[x])
export const icon = name => `<svg class="ico" aria-hidden="true" viewBox="0 0 24 24"><path d="${strokes[name]}"/></svg>`
export const button = (name,title,attr) => `<button class="icon" aria-label="${title}" title="${title}" ${attr}>${icon(name)}</button>`
export const num = n => n.toLocaleString('en-US')
export const date = (seconds, opts={month:'short',day:'numeric',year:'numeric'}) => seconds==null ? 'Undated' : new Date(seconds*1000).toLocaleString('en-US',opts)
export function rich(text, query='') {
  // A conservative subset of Markdown. Escape every substring before adding tags.
  const terms=query.match(/[\p{L}\d]+/gu)?.slice(0,10) || []
  const re=terms.length ? new RegExp(terms.join('|'),'giu') : null
  const mark=t=> re ? esc(t).replace(re,x=>`<mark>${x}</mark>`) : esc(t)
  return text.split(/(```[^]*?```)/).map((chunk,i)=>{
    if(i%2) return '<pre><code>'+esc(chunk.slice(3,-3).replace(/^[\w-]*\n/,'').trimEnd())+'</code></pre>'
    return chunk.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`)/).map((part,k)=>{
      if(k%2) return part.startsWith('`')?'<code>'+esc(part.slice(1,-1))+'</code>':'<strong>'+mark(part.slice(2,-2))+'</strong>'
      return mark(part).replace(/^#{1,5} (.+)$/gm,'<strong>$1</strong>')
    }).join('')
  }).join('')
}
