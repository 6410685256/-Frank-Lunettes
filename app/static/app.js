const $=(s,e=document)=>e.querySelector(s),$$=(s,e=document)=>[...e.querySelectorAll(s)];
const el=(t,p={},...k)=>{const e=Object.assign(document.createElement(t),p);e.append(...k);return e};
const baht=s=>(s/100).toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2});
const num=s=>s?String(s/100):'';
const sat=v=>{const n=Number(String(v??'').replace(/,/g,''));return Number.isFinite(n)?Math.round(n*100+Math.sign(n)*1e-6):NaN};
function toast(m,bad){const t=$('#toast');t.textContent=m;t.className=bad?'bad':'';t.style.display='block';clearTimeout(t.h);t.h=setTimeout(()=>t.style.display='none',bad?8000:3000)}
async function api(url,body){
  let r;
  try{r=await fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})}
  catch{throw Error('ติดต่อเครื่องหลักไม่ได้ ตรวจอินเทอร์เน็ตแล้วลองใหม่ (ข้อมูลบนหน้าจอยังอยู่)')}
  const j=await r.json().catch(()=>({}));
  if(!r.ok){if(r.status===401&&location.pathname!=='/login')window.open('/login','_blank');throw Error(typeof j.error==='string'?j.error:'ทำรายการไม่สำเร็จ')}
  return j}
function after(j){if(j.open)window.open(j.open,'_blank');if(j.msg)toast(j.msg);if(j.go)location.href=j.go;else if(j.reload)setTimeout(()=>location.reload(),j.msg?1200:0)}
/* กล่องถามยืนยัน / กรอกค่า แทนหน้าต่างของเบราว์เซอร์ ; คืน null เมื่อไม่ทำต่อ */
function ask(title,{text='',ok='ใช่ ทำต่อ',label='',type='text',danger=false}={}){return new Promise(done=>{
  const d=$('#ask'),l=$('label',d),i=$('input',d);$('h2',d).textContent=title;$('p',d).textContent=text;$('p',d).hidden=!text;
  l.hidden=!label;$('span',l).textContent=label;i.type=type;i.value='';i.required=!!label;if(type==='number')i.min=0;else i.removeAttribute('min');
  const y=$('#askyes');y.textContent=ok;y.className='btn '+(danger?'d':'p');
  // ตอบกลับจากปุ่มโดยตรง ไม่รอเหตุการณ์ close เพราะเบราว์เซอร์อาจส่งช้าหรือไม่ส่งเมื่อหน้าต่างถูกบัง ; close/cancel เหลือไว้รับปุ่ม Esc
  const end=v=>{done(v);if(d.open)d.close()};
  $('form',d).onsubmit=e=>{e.preventDefault();end(label?i.value:true)};$('#askno').onclick=()=>end(null);d.oncancel=()=>done(null);d.onclose=()=>{if(!d.open)done(null)};d.showModal();(label?i:y).focus()})}
$('#helpbtn')?.addEventListener('click',()=>$('#help').showModal());
/* บนมือถือ แปลงตารางเป็นการ์ด โดยเอาหัวตารางมาเป็นป้ายหน้าแต่ละช่อง */
$$('table.stack').forEach(t=>{const h=$$('thead th',t).map(x=>x.textContent.trim());$$('tbody tr',t).forEach(r=>[...r.cells].forEach((c,i)=>{if(!c.colSpan||c.colSpan===1)c.dataset.l=h[i]||''}))});
const formData=f=>Object.fromEntries(new FormData(f));
document.addEventListener('submit',async e=>{const f=e.target;if(!f.dataset.api)return;e.preventDefault();
  const b=$$('button',f);if(f.dataset.confirm&&!await ask(f.dataset.confirm))return;b.forEach(x=>x.disabled=true);
  try{after(await api(f.dataset.api,formData(f)))}catch(x){toast(x.message,1)}b.forEach(x=>x.disabled=false)});
document.addEventListener('click',async e=>{const b=e.target.closest('[data-post]');if(!b)return;
  const d=JSON.parse(b.dataset.body||'{}');
  if(b.dataset.ask){const a=await ask(b.dataset.ask,{text:b.dataset.text,label:b.dataset.label||'กรอกข้อมูล',type:b.dataset.type,ok:b.dataset.ok,danger:'danger' in b.dataset});if(a===null||a==='')return;d[b.dataset.key]=a}
  if(b.dataset.confirm&&!await ask(b.dataset.confirm,{text:b.dataset.text,ok:b.dataset.ok,danger:'danger' in b.dataset}))return;b.disabled=true;
  try{after(await api(b.dataset.post,d))}catch(x){toast(x.message,1)}b.disabled=false});
document.addEventListener('change',async e=>{const s=e.target;if(!s.dataset.change)return;
  try{after(await api(s.dataset.change,{[s.name]:s.value}))}catch(x){toast(x.message,1)}});
/* ช่องค้นหาแบบมีรายการให้เลือก ; กด Enter (หรือยิงบาร์โค้ด) เลือกตัวที่รหัสตรงทันที */
function suggest(inp,url,draw,pick,none){
  const box=el('span',{className:'sug',style:'display:block'});inp.replaceWith(box);box.append(inp);inp.autocomplete='off';
  let ul,rows=[],on=0,seq=0,h;
  const close=()=>{ul?.remove();ul=null};
  const choose=r=>{close();clearTimeout(h);seq++;inp.value='';pick(r)};
  const show=()=>{close();if(!rows.length)return;ul=el('ul');rows.forEach((r,i)=>{const li=el('li',{className:i===on?'on':''},...draw(r));li.onmousedown=e=>{e.preventDefault();choose(r)};ul.append(li)});box.append(ul)};
  const load=async()=>{const q=inp.value.trim(),my=++seq;if(!q){rows=[];close();return}
    const r=await api(url+encodeURIComponent(q));if(my!==seq)return null;rows=r;on=0;return r};
  inp.addEventListener('input',()=>{clearTimeout(h);h=setTimeout(()=>load().then(r=>r&&show()).catch(x=>toast(x.message,1)),180)});
  inp.addEventListener('blur',()=>setTimeout(close,150));
  inp.addEventListener('keydown',async e=>{
    if(e.key==='Escape')return close();
    if(ul&&(e.key==='ArrowDown'||e.key==='ArrowUp')){e.preventDefault();on=(on+(e.key==='ArrowDown'?1:-1)+rows.length)%rows.length;$$('li',ul).forEach((l,i)=>l.classList.toggle('on',i===on));$('.on',ul).scrollIntoView({block:'nearest'});return}
    if(e.key==='Enter'){e.preventDefault();const q=inp.value.trim();if(!q)return;
      if(ul&&on>0)return choose(rows[on]);
      clearTimeout(h);let r;try{r=await load()}catch(x){return toast(x.message,1)}if(!r)return;
      const hit=r.find(x=>x.code.toLowerCase()===q.toLowerCase());
      if(hit||r.length===1)choose(hit||r[0]);else if(r.length)show();else{none?none(q):toast('ไม่พบ "'+q+'"',1);inp.select()}}});
}
const drawCust=r=>[el('b',{textContent:r.code}),r.name,el('span',{className:'mut',textContent:r.phone?'  '+r.phone:''})];
const drawProd=r=>[el('b',{textContent:r.code}),r.name,el('div',{className:'mut sm',textContent:(r.track_stock?'คงเหลือ '+r.stock+' ชิ้น · ':'')+'ราคาป้าย '+baht(r.list_price)})];
/* รับของเข้า / ตัดของออก */
if($('#rcf')){const f=$('#rcf'),nw=$('#rcn');let kind;
  const look=async()=>{if(!nw)return;const q=f.code.value.trim();if(!q){nw.hidden=true;$('#rcs').textContent='';return}
    try{const p=(await api('/api/products?q='+encodeURIComponent(q))).find(x=>x.code.toLowerCase()===q.toLowerCase());
      nw.hidden=!!p||kind==='out';f.elements.name.required=!nw.hidden;$('#rcs').textContent=p?p.name+' · เหลือ '+p.stock+' ชิ้น':kind==='out'?'ไม่พบสินค้านี้ในระบบ':'ยังไม่มีสินค้านี้ในระบบ กรอกชื่อเพื่อเพิ่มใหม่'}catch(x){toast(x.message,1)}};
  const open=k=>{kind=k;f.elements.kind.value=k;$('#rct').textContent=k==='out'?'ตัดของออก':'รับของเข้าร้าน';$('#rcw').textContent=k==='out'?'ตัดออกเพราะอะไร':'หมายเหตุ';f.note.required=k==='out';$$('.rin',f).forEach(x=>x.hidden=k==='out');$('#rc').showModal();f.code.readOnly?f.qty.focus():f.code.focus();look()};
  if(nw){f.code.addEventListener('change',look);f.code.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();look().then(()=>(nw.hidden?f.qty:f.elements.name).focus())}})}
  $$('[data-rc]').forEach(b=>b.onclick=()=>open(b.dataset.rc));if(new URLSearchParams(location.search).get('do')==='receive')open('receive')}
