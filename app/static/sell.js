const I=JSON.parse($('#init').textContent),WALKIN='900001';let cust=I.customer,rows=[],method=I.edit?'':'cash',split=false,splits=[],total=0,saved=false,busy=false;
const token=crypto.randomUUID?.()||String(Date.now())+Math.random();
const setCust=c=>{cust=c;const w=c.code===WALKIN;$('#cust').replaceChildren(el('b',{textContent:w?'ลูกค้าทั่วไป (ไม่ระบุชื่อ)':c.name}),...(w?[]:[el('div',{className:'mut sm',textContent:'รหัส '+c.code+(c.address?' · '+c.address:'')})]));
  $('#walk').hidden=!w;$('#custlink').hidden=w;$('#custlink').href='/customers/'+c.id;draw()};
const bind=(o,k,p={})=>{const i=el('input',{value:o[k]??'',...p});i.oninput=()=>{o[k]=i.value;calc()};return i};
const field=(t,...k)=>el('label',{className:'f'},t,...k);
const toCode=e=>{if(e.key==='Enter'&&e.target.tagName==='INPUT'){e.preventDefault();$('#code').focus()}};
function add(p,o={}){
  const lot=p.lots.find(l=>l.bal>0&&!l.lot)||p.lots.find(l=>l.bal>0)||p.lots[0];
  const same=!o.special&&rows.find(r=>r.p.id===p.id&&r.lot_id===lot.id);  // ยิงบาร์โค้ดเดิมซ้ำ = เพิ่มจำนวน
  if(same){same.qty=Number(same.qty)+1;draw();return toast(p.name+' เพิ่มเป็น '+same.qty+' ชิ้น')}
  rows.push({p,lot_id:lot.id,description:p.name,price:num(p.list_price),qty:1,discount:'',box:'',note:'',customer_code:'',...o});draw();
  const t=$$('.line').at(-1);$(o.focus||'.price',t)?.select()}
function lineEl(r,i){
  const sp=!r.p.track_stock,multi=$('#multi').checked;
  const qty=bind(r,'qty',{type:'number',step:1,ariaLabel:'จำนวน'}),step=n=>{let q=(Number(r.qty)||0)+n;if(!q)q=n;if(q<0&&Number(r.qty)>0)q=1;r.qty=qty.value=q;calc()};
  const b=(t,n,a)=>el('button',{type:'button',textContent:t,ariaLabel:a,onclick:()=>step(n)});
  const head=el('div',{className:'lh'},sp?bind(r,'description',{className:'desc',ariaLabel:'รายละเอียด'}):el('b',{textContent:r.description}),el('button',{type:'button',className:'btn s',textContent:'เอาออก',onclick:()=>{rows.splice(i,1);draw()}}));
  const f=el('div',{className:'lf'},el('div',{},el('div',{className:'mut sm',textContent:'จำนวน'}),el('span',{className:'qty'},b('−',-1,'ลดจำนวน'),qty,b('+',1,'เพิ่มจำนวน'))),field('ราคาต่อชิ้น',bind(r,'price',{className:'n price',inputMode:'decimal'})),field('ส่วนลด (บาท หรือ %)',bind(r,'discount',{className:'n disc'})),el('div',{},el('div',{className:'mut sm',style:'text-align:right',textContent:'รวม'}),el('div',{className:'net'})));
  const meta=el('div',{className:'lm mut'},el('span',{className:'st'}));
  if(!sp&&r.p.last_price&&r.p.last_price!==r.p.list_price)meta.append(el('button',{type:'button',className:'link',textContent:`ครั้งก่อนขาย ${baht(r.p.last_price)} กดเพื่อใช้ราคานี้`,onclick:()=>{r.price=num(r.p.last_price);draw()}}));
  if(r.note&&!r.open)meta.append(el('span',{textContent:'หมายเหตุ: '+r.note}));
  if(r.box&&!r.open)meta.append(el('span',{textContent:'กล่อง '+r.box}));
  meta.append(el('button',{type:'button',className:'link',textContent:r.open?'ซ่อนรายละเอียด':'หมายเหตุ / รายละเอียดเพิ่ม',onclick:()=>{r.open=!r.open;draw()}}));
  const t=el('div',{className:'line'},head,f,meta);
  if(r.open){const g=el('div',{className:'lx grid'});if(!sp){
      const s=el('select',{},...r.p.lots.map(l=>el('option',{value:l.id,textContent:`${l.lot||'ไม่ระบุ'} (เหลือ ${l.bal})`,selected:l.id===r.lot_id})));s.onchange=()=>{r.lot_id=+s.value;calc()};
      g.append(field('ชื่อที่พิมพ์ในบิล',bind(r,'description')),field('ล็อตสินค้า (Lot)',s),field('เลขกล่อง',bind(r,'box')))}
    g.append(field('หมายเหตุ',bind(r,'note',{placeholder:'เช่น เลนส์สั่ง, พี่บอยวัด'})));t.append(g)}
  if(multi)t.append(field('รหัสลูกค้าของรายการนี้',bind(r,'customer_code',{placeholder:cust?.code})));
  t.addEventListener('keydown',toCode);return t}
function draw(){$('#lines').replaceChildren(...rows.map(lineEl));$('#empty').hidden=!!rows.length;$('#multiwrap').hidden=rows.length<2&&!$('#multi').checked;calc()}
const disc=(r,g)=>{const v=String(r.discount).trim();return v.endsWith('%')?Math.round(g*Number(v.slice(0,-1))/100):sat(v)};
function calc(){total=0;let gross=0,dis=0;const used={},E=$$('.line');
  rows.forEach((r,i)=>{const t=E[i];if(!t)return;const g=sat(r.price)*Number(r.qty),d=disc(r,g);$('.net',t).textContent=Number.isFinite(g-d)?baht(g-d):'?';total+=g-d;gross+=g;dis+=d;
    used[r.p.id]=(used[r.p.id]||0)+Number(r.qty);const s=$('.st',t);
    if(r.p.track_stock&&!I.edit){const low=used[r.p.id]>r.p.stock;s.textContent=low?`ในระบบเหลือ ${r.p.stock} ชิ้น (ยังขายได้)`:`เหลือในร้าน ${r.p.stock} ชิ้น`;s.className='st'+(low?' neg':'')}});
  $('#gross').textContent=baht(gross||0);$('#dis').textContent=baht(dis||0);$('#sums').hidden=!dis;$('#total').textContent=Number.isFinite(total)?baht(total):'?';pays()}
/* บอกเป็นภาษาคนว่ายังขาดอะไร */
function needs(){const n=[];if(!cust)n.push('เลือกลูกค้า');if(!rows.length)return[...n,'เพิ่มสินค้าอย่างน้อย 1 รายการ'];
  rows.forEach(r=>{const g=sat(r.price)*Number(r.qty),d=disc(r,g),w=r.description||r.p.name;
    if(!Number.isInteger(Number(r.qty))||!Number(r.qty))n.push(`${w}: ใส่จำนวนให้ถูกต้อง`);else if(!Number.isFinite(g)||sat(r.price)<0)n.push(`${w}: ใส่ราคาเป็นตัวเลข`);else if(!Number.isFinite(d)||d<0||d>Math.max(g,0))n.push(`${w}: ส่วนลดต้องไม่เกินราคา`)});
  if(n.length||!Number.isFinite(total))return n;
  const c4=v=>/^\d{4}$/.test(v||'');
  if(split){const left=total-splits.reduce((a,s)=>a+(sat(s.amount)||0),0);if(left)n.push(left>0?`ยังรับเงินไม่ครบ ขาดอีก ${baht(left)} บาท`:`ใส่ยอดรับเงินเกินไป ${baht(-left)} บาท`);if(splits.some(s=>s.method==='card'&&sat(s.amount)&&!c4(s.card_last4)))n.push('ใส่เลขบัตร 4 ตัวท้าย')}
  else if(total){if(!method)n.push('เลือกว่าลูกค้าจ่ายด้วยอะไร');if(method==='card'&&!c4($('#card4').value))n.push('ใส่เลขบัตร 4 ตัวท้าย');const got=sat($('#got').value);if(method==='cash'&&$('#got').value&&!(got>=total))n.push('เงินที่รับมาน้อยกว่ายอดที่ต้องจ่าย')}
  return n}
const change=()=>{const c=sat($('#got').value);return !split&&method==='cash'&&c>total?'เงินทอน '+baht(c-total)+' บาท':''};
function pays(){
  $$('.seg [data-m]').forEach(b=>{const on=!split&&b.dataset.m===method;b.classList.toggle('on',on);b.ariaPressed=on});$('#split').classList.toggle('on',split);$('#split').ariaPressed=split;
  $('#cardbox').hidden=split||method!=='card';$('#cashbox').hidden=split||method!=='cash';$('#splitbox').hidden=!split;$('#change').textContent=change();
  const g=total>0?[total,...[10000,50000,100000].map(x=>Math.ceil(total/x)*x)].filter((x,i,a)=>a.indexOf(x)===i):[];
  $('#give').replaceChildren(...g.map((x,i)=>el('button',{type:'button',className:'btn s',textContent:i?(x/100).toLocaleString():'พอดี',onclick:()=>{$('#got').value=x/100;pays()}})));
  if(split){const l=total-splits.reduce((a,s)=>a+(sat(s.amount)||0),0);$('#left').textContent=l?'':'ครบแล้ว'}
  const n=needs();$('#need').replaceChildren(...(rows.length?n:[]).map(x=>el('li',{textContent:x})));$('#save').disabled=busy||!!n.length}
function drawSplit(){$('#splitrows').replaceChildren(...splits.map((s,i)=>{const m=$('#msel').content.firstElementChild.cloneNode(true);m.value=s.method;m.onchange=()=>{s.method=m.value;drawSplit()};
  const r=el('div',{className:'payrow'},m,bind(s,'amount',{className:'n',inputMode:'decimal',placeholder:'บาท',ariaLabel:'จำนวนเงิน'}),el('button',{type:'button',className:'btn s',textContent:'×',ariaLabel:'ลบวิธีนี้',onclick:()=>{splits.splice(i,1);drawSplit()}}));
  if(s.method==='card')r.append(bind(s,'card_last4',{className:'card4',maxLength:4,placeholder:'เลขบัตร 4 ตัวท้าย',inputMode:'numeric'}));return r}));pays()}
$$('.seg [data-m]').forEach(b=>b.onclick=()=>{method=b.dataset.m;split=false;pays();if(method==='card')$('#card4').focus()});
$('#split').onclick=()=>{split=true;if(!splits.length)splits=[{method:'cash',amount:''},{method:'transfer',amount:''}];drawSplit()};
$('#addsplit').onclick=()=>{splits.push({method:'card',amount:''});drawSplit()};
$('#got').oninput=$('#card4').oninput=pays;$('#multi').onchange=draw;
suggest($('#code'),'/api/products?q=',drawProd,p=>add(p),q=>toast(`ไม่พบ "${q}" ลองพิมพ์ชื่อสั้นลง หรือเพิ่มสินค้าใหม่ที่ "สินค้าในร้าน"`,1));
suggest($('#csearch'),'/api/customers?q=',drawCust,setCust,q=>{const f=$('#newcust form');f.reset();/^\d[\d-]+$/.test(q)?f.phone.value=q:f.first_name.value=q;$('#newcust').showModal();toast('ไม่พบลูกค้านี้ เพิ่มเป็นลูกค้าใหม่ได้เลย')});
$('#bnew').onclick=()=>$('#newcust').showModal();
$('#newcust form').onsubmit=async e=>{e.preventDefault();const b=$('.p',e.target);b.disabled=true;try{setCust(await api('/api/customers',formData(e.target)));$('#newcust').close();e.target.reset()}catch(x){toast(x.message,1)}b.disabled=false};
const special=async(code,o)=>{try{const p=(await api('/api/products?q='+code)).find(x=>x.code.toLowerCase()===code);if(!p)throw Error('ไม่พบรหัสสินค้า "'+code+'"');add(p,{special:1,price:'',...o})}catch(x){toast(x.message,1)}};
$('#qown').onclick=()=>special('other',{description:'นำกรอบมาเอง',focus:'.desc'});
$('#qrx').onclick=async()=>{let d='ค่าสายตา R / L';try{const x=await api(`/api/customers/${cust.id}/rx`);const s=k=>[x[k],x[k+'_cyl']&&`(-)${x[k+'_cyl'].replace(/^-/,'')}`,x[k+'_ax']&&'AX'+x[k+'_ax'],x[k+'_add']&&'ADD+'+x[k+'_add'].replace(/^\+/,'')].filter(Boolean).join(' ');if(x.id)d=`ค่าสายตา R${s('r')} / L${s('l')}${x.pd?' PD'+x.pd:''}`}catch{}special('other',{description:d,focus:'.desc'})};
$('#qdep').onclick=()=>special('deposit',{});$('#qdep2').onclick=()=>special('deposit',{description:'หักเงินมัดจำ',qty:-1});
$('#save').onclick=async()=>{
  if(needs().length||busy)return;
  const zero=rows.filter(r=>r.p.track_stock&&!sat(r.price)&&Number(r.qty)>0);
  if(zero.length&&!await ask('ยังไม่ได้ใส่ราคา ใช่ของแถมไหม?',{text:zero.map(r=>r.description).join(', ')+' ราคา 0 บาท',ok:'ใช่ บันทึกเลย'}))return;
  const doc=$('[name=doc]:checked').value;
  const body={edit:I.edit,client_token:token,customer_id:cust.id,sale_date:I.edit&&$('#date').type==='hidden'?I.date:$('#date').value,receipt:doc==='receipt',tax:doc==='tax',
    lines:rows.map(r=>({lot_id:r.lot_id,description:r.description,price:r.price,qty:r.qty,discount:disc(r,sat(r.price)*Number(r.qty))/100,box:r.box,note:r.note,customer_code:$('#multi').checked?r.customer_code:''})),
    payments:split?splits:total?[{method,amount:total/100,card_last4:$('#card4').value}]:[]};
  busy=true;pays();
  try{const s=await api('/api/sales',body);saved=true;if(I.edit){location.href='/sales/'+s.id;return}
    $('#dno').textContent=s.doc_no;$('#dtot').textContent=baht(s.total)+' บาท';$('#dchange').textContent=change();
    $('#dl').replaceChildren(...[s.receipt_no&&['receipt','พิมพ์ใบเสร็จ'],s.tax_no&&['tax','พิมพ์ใบกำกับภาษีอย่างย่อ'],['sale','พิมพ์ใบขาย']].filter(Boolean).map(([k,t])=>el('a',{className:'btn',href:`/print/${k}/${s.id}`,target:'_blank',textContent:t})));
    $('#done').showModal()}catch(x){toast(x.message,1)}busy=saved;pays()};
$('#done').addEventListener('close',()=>location.href='/sell');
addEventListener('beforeunload',e=>{if(rows.length&&!saved&&!I.edit)e.preventDefault()});
addEventListener('keydown',e=>{if(document.querySelector('dialog[open]'))return;if(e.key==='F9'){e.preventDefault();if(!$('#save').disabled)$('#save').click()}if(e.key==='F2'){e.preventDefault();$('#code').focus()}});
if(I.edit){if($('#date').type!=='hidden')$('#date').value=I.date;if(I.lines.some(l=>l.customer_code))$('#multi').checked=true;
  rows=I.lines.map(l=>({p:l.product,lot_id:l.lot_id,description:l.description,price:num(l.price),qty:l.qty,discount:num(l.discount),box:l.box,note:l.note,customer_code:l.customer_code||''}));
  const P=I.payments;if(P.length===1){method=P[0].method;$('#card4').value=P[0].card_last4}else if(P.length>1){split=true;splits=P.map(p=>({...p,amount:num(p.amount)}))}}
if(cust)setCust(cust);else draw();if(split)drawSplit();$('#code').focus();
