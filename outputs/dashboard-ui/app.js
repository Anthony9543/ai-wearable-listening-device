import { navigationMode, RAIL_BUBBLE_PX, syncAgeState } from '/dashboard-state.mjs';

const byId = id => document.getElementById(id);
const content = byId('content'), selector = byId('device'), notice = byId('notice');
document.querySelector('.skip').onclick=event=>{event.preventDefault();byId('heading').focus();};
const icons = {
  wave:'<path d="M3 10v4m4-8v12m5-16v20m5-15v10m4-7v4" stroke-width="2.5"/>',
  home:'<path d="m3 10 9-7 9 7v10h-6v-6H9v6H3z"/>',
  search:'<circle cx="10" cy="10" r="6.5"/><path d="m15 15 5 5"/>',
  sidebar:'<rect x="2.5" y="4" width="19" height="16" rx="3"/><path d="M9 4v16"/>',
  external:'<path d="M13 4h7v7m0-7L10 14m0-9H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>',
  mic:'<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2m-7 9v3m-4 0h8"/>',
  bookmark:'<path d="M6 21V5a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v16l-6-4z"/>',
  transcript:'<path d="M14 3H6v18h12V7zM14 3v5h4M9 12h6m-6 4h6"/>',
  queue:'<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
  inbox:'<path d="M3 12l3-7h12l3 7v7H3zM3 12h5l2 3h4l2-3h5"/>',
  next:'<path d="m9 6 6 6-6 6"/>',
  grid:'<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  layers:'<path d="m12 3 9 5-9 5-9-5 9-5zM3 12l9 5 9-5M3 16l9 5 9-5"/>',
  settings:'<path d="M5 3v9m0 4v5M12 3v3m0 4v11M19 3v12m0 4v2M2 12h6M9 6h6m1 9h6"/>',
  arrow:'<path d="M19 12H5m6-6-6 6 6 6"/>',
  device:'<rect x="7" y="3" width="10" height="18" rx="3"/><path d="M10 8h4m-3 8h2"/>',
  sync:'<path d="M20 8a8 8 0 0 0-14-2L3 9m0-5v5h5m-4 7a8 8 0 0 0 14 2l3-3m0 5v-5h-5"/>',
  theme:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5"/>',
};
const icon = key => '<svg aria-hidden="true" viewBox="0 0 24 24">'+icons[key]+'</svg>';
for (const node of document.querySelectorAll('[data-icon]')) node.innerHTML = icon(node.dataset.icon);
const navOverride=new URLSearchParams(location.search).get('nav');
const insetProbe=byId('inset-probe');
const root=document.documentElement;
root.style.setProperty('--bubble-size', RAIL_BUBBLE_PX+'px');
function navigationPreference() {
  return remember('phone-nav') || 'auto';
}
function syncPhoneNav(){
  // Read resolved lengths from ordinary CSS properties, including env() on Safari.
  const probe=getComputedStyle(insetProbe);
  const right=parseFloat(probe.width), left=parseFloat(probe.height);
  const override=navOverride==='right'||navOverride==='bottom'?navOverride:navigationPreference();
  root.dataset.phoneNav=navigationMode({override,width:innerWidth,height:innerHeight,right,left});
  root.toggleAttribute('data-nav-in-strip',right>=RAIL_BUBBLE_PX);
}
syncPhoneNav();
window.addEventListener('resize',syncPhoneNav);
window.visualViewport?.addEventListener('resize',syncPhoneNav);
const phoneNavObserver=new ResizeObserver(entries=>{
  if(entries.some(entry=>entry.target===insetProbe))syncPhoneNav();
  const rail=document.querySelector('.rail');
  root.style.setProperty('--phone-nav-height',rail.offsetHeight+'px');
});
phoneNavObserver.observe(insetProbe,{box:'border-box'});
phoneNavObserver.observe(document.querySelector('.rail'));
for(const dialog of document.querySelectorAll('dialog')){
  let onBackdrop=false;
  function outside(event){
    const box=dialog.getBoundingClientRect();
    return event.target===dialog&&(event.clientX<box.left||event.clientX>=box.right||
      event.clientY<box.top||event.clientY>=box.bottom);
  }
  dialog.addEventListener('pointerdown',event=>{onBackdrop=outside(event);});
  dialog.addEventListener('click',event=>{if(onBackdrop&&outside(event))dialog.close('cancel');onBackdrop=false;});
  dialog.addEventListener('cancel',event=>{event.preventDefault();dialog.close('cancel');});
}
document.addEventListener('keydown',event=>{
  if(event.key==='Escape')document.querySelector('dialog.transcript-pane[open]')?.close('cancel');
});
document.addEventListener('click',event=>{
  const pane=document.querySelector('dialog.transcript-pane[open]');
  if(pane&&!pane.contains(event.target)&&!event.target.closest('[data-transcript], [data-seek-source], [data-seek]'))
    pane.close('cancel');
});
const drawerHeader=document.querySelector('#diagnostics .drawer-title');
let drawerTouch=null;
drawerHeader.addEventListener('pointerdown',event=>{
  if(event.pointerType==='touch'&&!event.target.closest('button'))
    drawerTouch={pointer:event.pointerId,x:event.clientX,y:event.clientY};
});
drawerHeader.addEventListener('pointercancel',()=>{drawerTouch=null;});
drawerHeader.addEventListener('pointerup',event=>{
  const start=drawerTouch;
  drawerTouch=null;
  if(start?.pointer===event.pointerId&&event.clientY-start.y>=60&&Math.abs(event.clientX-start.x)<35)
    byId('diagnostics').close('cancel');
});
const compactRail = matchMedia('(max-width: 760px)');
let collapsed = document.documentElement.dataset.rail === 'compact', mobileExpanded = false;
function syncRail() {
  const compact = compactRail.matches ? !mobileExpanded : collapsed;
  document.documentElement.dataset.rail = compact ? 'compact' : 'full';
  const toggle = byId('rail-toggle');
  toggle.setAttribute('aria-expanded', String(!compact));
  toggle.title = compact ? 'Expand sidebar' : 'Collapse sidebar';
  toggle.setAttribute('aria-label', toggle.title);
}
byId('rail-toggle').onclick = () => {
  if (compactRail.matches) mobileExpanded = !mobileExpanded;
  else {
    collapsed = !collapsed;
    try { localStorage.setItem('wearable-rail', collapsed ? 'compact' : 'full'); } catch {}
  }
  syncRail();
};
compactRail.addEventListener('change', () => { mobileExpanded = false; syncRail(); });
byId('primary-nav').addEventListener('click', () => { mobileExpanded = false; syncRail(); });
function closeMobileRail() {
  if (!mobileExpanded) return;
  mobileExpanded = false;
  syncRail();
  byId('rail-toggle').focus();
}
document.addEventListener('keydown', event => { if(event.key === 'Escape') closeMobileRail(); });
byId('close-rail').onclick = closeMobileRail;
syncRail();
const escape = value => String(value ?? '—').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const clock = value => value == null ? '—' : new Date(value * 1000).toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
const dates = new Intl.DateTimeFormat(undefined,{weekday:'long',month:'long',day:'numeric',year:'numeric'});
const stamp = value => value == null ? '—' : new Date(value * 1000).toLocaleString([], {month:'short',day:'numeric',hour:'numeric',minute:'2-digit'});
const duration = seconds => Math.floor(seconds/60)+':'+String(Math.floor(seconds%60)).padStart(2,'0');
const badge = (label, style='') => '<span class="badge '+style+'">'+escape(label)+'</span>';
const number = (n, unit) => n == null ? '—' : n + unit;
const header = (label, glyph, extra='') => '<div class="panel-head"><div class="title">'+icon(glyph)+'<h2>'+label+'</h2></div>'+extra+'</div>';
const keyPath = (d,r) => '/api/recordings/'+encodeURIComponent(d)+'/'+encodeURIComponent(r);
const tx = [8,20,28,34,44,52,60,68,74,76,78];
const views = {
  home:['Your day','Home',''],
  recordings:['Recordings','Recordings','Listen to your recordings and review their transcripts.'],
  moments:['Moments','Moments','Review passages matched by your local keyword rules.'],
  inbox:['Review inbox','Review inbox','Read drafts and plans from a dock session or a time range.'],
  search:['Transcript search','Search','Find a passage and jump to that moment in the audio.'],
  settings:['Settings','Settings','Device changes apply on the next successful dock sync.'],
};
let data, selected;
let page=1, loadId=0;
const count=value=>value==null?'—':Number(value).toLocaleString();
async function api(path, method='GET', body) {
  const response = await fetch(path, {method,headers:method==='GET'?{}:{'Content-Type':'application/json','X-Wearable-Dashboard':'1'},body:body===undefined?undefined:JSON.stringify(body)});
  const value = await response.json();
  if (!response.ok) throw new Error(value.error?.message || 'Request failed ('+response.status+')');
  return value;
}
function showNotice(text, error=false) {
  notice.textContent = text;
  notice.hidden = !text;
  notice.classList.toggle('error', error);
}
async function refresh({waitForStatus=false}={}) {
  const id=++loadId;
  const next=await api('/api/overview'+(selected?'?device='+encodeURIComponent(selected):''));
  if(id!==loadId)return;
  data=next;
  if (!data.devices.some(d=>d.id===selected)) selected = data.devices[0]?.id;
  selector.innerHTML = data.devices.map(d=>'<option value="'+escape(d.id)+'"'+(d.id===selected?' selected':'')+'>'+escape(deviceName(d))+'</option>').join('');
  selector.hidden = data.devices.length === 0;
  dayCache.clear();
  render();
  const status=pollStatus();
  if(waitForStatus) return status;
}
function getDevice() {return data.devices.find(d=>d.id===selected);}
function remember(key, value) {
  try {
    if (value === undefined) return localStorage.getItem('wearable-'+key);
    localStorage.setItem('wearable-'+key, value);
  } catch {}
}
function ownerName(){ return remember('owner-name') || 'Anthony'; }
function deviceName(device) {
  return device ? remember('name-'+device.id) || 'Wearable' : 'Wearable';
}
function audioPlayer(rec, preload='none', query='') {
  const speed=Number(remember('playback-speed') || 1);
  return '<div class="player"><audio controls controlsList="nodownload noplaybackrate" preload="'+preload+
    '" src="'+escape(keyPath(rec.device_id,rec.recording_id)+'/audio'+query)+'" aria-label="Recording audio"></audio>'+
    '<label class="speed"><span class="sr-only">Playback speed</span><select data-speed>'+
    [.75,1,1.25,1.5,2].map(n=>'<option value="'+n+'"'+(n===speed?' selected':'')+'>'+n+'×</option>').join('')+
    '</select></label></div>';
}
document.addEventListener('loadedmetadata',event=>{
  if(event.target.matches('audio')) event.target.playbackRate=Number(remember('playback-speed')||1);
},true);
document.addEventListener('change',event=>{
  if(!event.target.matches('[data-speed]'))return;
  remember('playback-speed',event.target.value);
  document.querySelectorAll('audio').forEach(audio=>{audio.playbackRate=Number(event.target.value);});
  document.querySelectorAll('[data-speed]').forEach(select=>{select.value=event.target.value;});
});
let recordingFilter = ['all','speech','review'].includes(remember('recording-filter')) ? remember('recording-filter') : 'speech';
let recordingView = remember('recording-view')==='raw'?'raw':'conversations', recordingRequest=0;
function rawRow(rec, inline=false) {
  const id=escape(rec.recording_id);
  const label=rec.title || (rec.timestamp==null?'Recording · Time unknown':'Recording at '+clock(rec.timestamp));
  const speech={words:'With speech',no_words:'No words transcribed',no_speech:'No speech detected'}[rec.speech];
  const progress=rec.state==='failed'?'Needs attention':rec.processing?'Processing':rec.partial?'Partial transcript':null;
  return '<article class="source-row"><div class="source-head"><div><strong title="'+id+'">'+escape(inline?
    (rec.timestamp==null?'Source recording':clock(rec.timestamp)):label)+'</strong>'+
    '<div class="row-meta">'+(!inline&&rec.timestamp!=null?escape(stamp(rec.timestamp))+' · ':'')+lengthLabel(rec.seconds)+
    (rec.speakers?.length?' · '+escape(rec.speakers.join(', ')):'')+
    (speech?'</div>'+badge(speech):'</div>')+(progress?badge(progress,'warn'):'')+'</div>'+
    '<div class="source-actions"><button data-transcript="'+id+'">Transcript</button>'+
    '<details class="row-menu"><summary aria-label="Recording actions" title="Recording actions">···</summary><div>'+
    '<button '+(rec.pruned?'disabled ':'')+'data-rerun="'+id+'">Re-run speech filter</button>'+
    (rec.playable?'<a download href="'+escape(keyPath(rec.device_id,rec.recording_id)+'/audio')+'">Export WAV</a>':'')+
    '<button data-delete="'+id+'">Delete</button></div></details></div></div>'+
    (rec.playable?audioPlayer(rec):'<small class="hint">'+(rec.pruned?'Audio expired':'Audio not ready')+'</small>')+
    (inline?'<div class="inline-transcript" data-inline="'+id+'"><p class="hint">Loading transcript…</p></div>':
    '<details class="source-chunks"><summary>Source chunks</summary><div data-chunks="'+id+'"></div></details>')+'</article>';
}
function conversationRow(group) {
  const label=group.start==null?'Time unknown':stamp(group.start);
  return '<details class="conversation" data-conversation="'+escape(group.id)+'"><summary>'+
    '<span class="conversation-mark">'+icon('wave')+'</span><div class="conversation-copy"><strong>'+escape(group.title)+'</strong>'+
    '<span class="row-meta">'+escape(label)+' · '+lengthLabel(group.seconds)+' · '+escape(group.speakers.join(', '))+'</span></div>'+
    '<span class="conversation-meta">'+(group.speech?badge('With speech'):'')+(group.processing?badge('Processing','warn'):'')+(group.needs_review?badge('Needs review','warn'):'')+
    icon('next')+'</span></summary><div class="conversation-sources">'+group.recordings.map(rec=>rawRow(rec,true)).join('')+'</div></details>';
}
async function renderRecordings() {
  const generation=++recordingRequest, device=selected;
  content.innerHTML='<div class="recording-toolbar"><div class="segmented" aria-label="Recording filter">'+
    Object.entries({all:'All',speech:'With speech',review:'Needs review'}).map(([key,title])=>
      '<button data-recording-filter="'+key+'" aria-pressed="'+(key===recordingFilter)+'">'+title+'</button>').join('')+
    '</div><div class="segmented mode" aria-label="Recording view">'+
    Object.entries({conversations:'Conversations',raw:'Raw segments'}).map(([key,title])=>
      '<button data-recording-view="'+key+'" aria-pressed="'+(key===recordingView)+'">'+title+'</button>').join('')+
    '</div><div class="recording-date"><label for="recording-day">Recording day</label><input id="recording-day" type="date" value="'+escape(selectedDay)+'"></div>'+
    '</div><section class="panel recording-list" id="recording-list" aria-busy="true"><p class="hint">Loading recordings…</p></section>';
  byId('recording-day').onchange=event=>{
    if(event.target.value){selectedDay=event.target.value;page=1;renderRecordings();}
  };
  try {
    const result=device?await api('/api/conversations/'+encodeURIComponent(device)+'?view='+recordingView+
      '&filter='+recordingFilter+'&day='+encodeURIComponent(selectedDay)+'&page='+page):{items:[],has_more:false};
    if(generation!==recordingRequest||viewName()!=='recordings')return;
    const mount=byId('recording-list');
    mount.innerHTML=result.items.map(row=>recordingView==='raw'?rawRow(row):conversationRow(row)).join('')||
      '<p class="empty">'+(recordingFilter==='speech'?'No recordings with transcribed speech. Select All to see every recording.':
        recordingFilter==='review'?'No recordings need review.':'No recordings yet. Dock the wearable to sync.')+'</p>';
    if(page>1||result.has_more)mount.insertAdjacentHTML('beforeend',
      '<div class="pager"><button id="prev-recordings" '+(page<=1?'disabled':'')+'>Previous</button><span>Page '+count(page)+'</span>'+
      '<button id="next-recordings" '+(!result.has_more?'disabled':'')+'>Next</button></div>');
    mount.setAttribute('aria-busy','false');
  } catch(error) {
    if(generation===recordingRequest&&viewName()==='recordings'){
      byId('recording-list').innerHTML='<p class="empty">'+escape(error.message)+'</p>';
      byId('recording-list').setAttribute('aria-busy','false');
    }
  }
}
function chunkLinks(rec, id) {
  return rec.chunks?.length?rec.chunks.map(chunk=>'<li><button data-transcript="'+escape(id)+'" data-offset="'+
    Number(chunk.offset)+'">Chunk '+(chunk.sequence+1)+' · '+stampTime(chunk.offset)+'</button></li>').join(''):'';
}
content.addEventListener('toggle',async event=>{
  const detail=event.target;
  if(!detail.open||!detail.matches('.conversation, .source-chunks'))return;
  for(const node of detail.querySelectorAll('[data-inline], [data-chunks]')){
    if(node.dataset.loaded)continue;
    node.dataset.loaded='true';
    const id=node.dataset.inline||node.dataset.chunks;
    try {
      const result=await api(keyPath(selected,id)+'/transcript');
      if(!node.isConnected)continue;
      const spans=result.spans;
      node.innerHTML=node.dataset.inline?
        (result.provisional?'<p class="hint">Speech preview · Full transcript pending</p>':'')+
        (spans.length?spans.map(span=>'<div class="inline-span"><button data-seek-source="'+Number(span.start_s)+
        '" data-source="'+escape(id)+'">'+stampTime(span.start_s)+'</button><span><strong>'+
        escape(span.speaker)+'</strong> '+escape(span.text)+'</span></div>').join(''):
        '<p class="hint">No transcribed speech in this source.</p>'):
        (chunkLinks(result.recording,id)?'<ul>'+chunkLinks(result.recording,id)+'</ul>':'<p class="hint">No source chunks available.</p>');
    } catch(error) {
      node.innerHTML='<p class="hint">'+escape(error.message)+'</p>';
      delete node.dataset.loaded;
    }
  }
},true);
function interfaceSettings(device) {
  return '<section class="panel inset"><h2>Interface</h2><div class="setting-row"><label for="theme">Appearance</label>'+
    '<select id="theme">'+Object.entries({dark:'Dark',light:'Light',system:'System'}).map(([key,title])=>
    '<option value="'+key+'"'+(key===window.wearableTheme.preference()?' selected':'')+'>'+title+'</option>').join('')+
    '</select></div><div class="setting-row"><label for="phone-navigation">Phone navigation</label>'+
    '<select id="phone-navigation">'+Object.entries({auto:'Automatic',right:'Duo · Bottom right',bottom:'Bottom tabs'}).map(([key,title])=>
    '<option value="'+key+'"'+(key===navigationPreference()?' selected':'')+'>'+title+'</option>').join('')+
    '</select></div><form id="owner-name-form" class="setting-row"><label for="owner-name">Your display name</label>'+
    '<input id="owner-name" name="name" maxlength="40" required value="'+escape(ownerName())+'"><button>Save</button></form>'+(device?'<form id="display-name-form" class="setting-row"><label for="display-name">Device display name</label>'+
    '<input id="display-name" name="name" maxlength="40" required value="'+escape(deviceName(device))+'"><button>Save</button></form>':'')+'</section>';
}
function privacySettings() {
  return '<section class="panel inset"><h2>Privacy &amp; retention</h2>'+
    '<form id="retention-form" class="setting-row"><label for="retention-days">Keep audio (days)</label>'+
    '<input id="retention-days" name="days" type="number" min="0" max="3650" value="'+data.retention_days+'"><button>Save</button></form>'+
    '<p class="hint">0 disables expiry. Completed transcripts are kept.</p>'+
    (selected?'<div class="review-row"><button data-window="10">Delete last 10 min</button><button data-window="60">Delete last hour</button></div>':'')+'</section>';
}
function settings(device) {
  if (!device) return interfaceSettings(device)+privacySettings();
  const d=device.desired, a=device.applied;
  const field = (name,label,control,display,hint='') => '<div class="field"><label for="'+name+'">'+label+'</label>'+control+'<small class="hint">Applied '+escape(a?display(a[name]):'unknown')+'</small>'+(hint?'<small class="hint">'+hint+'</small>':'')+'</div>';
  const numeric=(key,lo,hi,value=d[key])=>'<input type="number" id="'+key+'" name="'+key+'" min="'+lo+'" max="'+hi+'" value="'+value+'" required>';
  const dbm=n=>n/4+' dBm';
  const sameRevision=a?.revision===d.revision;
  const agrees=sameRevision && Object.keys(d).every(key=>d[key]===a[key]);
  const sync=d.revision===0?badge('Device defaults',a?'good':'warn'):
    agrees?badge('Applied · r'+d.revision,'good'):badge((sameRevision?'Device differs · r':'Queued for next dock · r')+d.revision,'warn');
  return '<form id="settings-form" class="panel">'+header('Device configuration','settings',sync)+'<div class="fields">'
    +field('recording_enabled','Recording','<input type="checkbox" name="recording_enabled" id="recording_enabled" '+(d.recording_enabled?'checked':'')+'>',v=>v?'On':'Off')
    +field('tx_quarter_dbm','Wi-Fi TX power','<select id="tx_quarter_dbm" name="tx_quarter_dbm">'+tx.map(n=>'<option value="'+n+'" '+(n===d.tx_quarter_dbm?'selected':'')+'>'+dbm(n)+'</option>').join('')+'</select>',dbm,
      device.status?.tx_power_source==='bench_override'?'USB bench is currently using '+escape(dbm(device.status.effective_tx_quarter_dbm))+'.':'')
    +field('segment_seconds','Chunk length (seconds)',numeric('segment_seconds',15,300,d.revision?d.segment_seconds:''),v=>v+' s',
      d.revision?'':'Choose a length for the first saved revision. Production 1.3.0 defaults to 60 seconds.')
    +field('led_brightness','LED brightness (%)',numeric('led_brightness',0,100),v=>v?v+'%':'Off','0 turns the LED off, including fault indications.')
    +field('voice_sensitivity','Voice sensitivity',numeric('voice_sensitivity',0,100),String,'Higher values admit quieter speech. Applied per capture settings revision.')
    +'</div><div class="settings-foot"><button type="submit" class="primary">Queue settings</button><span class="hint">Applies after the device drains its upload queue.</span></div></form>'+privacySettings()+interfaceSettings(device);
}
function viewName() {
  const choice=location.hash.slice(1).split('?')[0];
  return Object.hasOwn(views,choice)?choice:'home';
}
let inboxWindow, inboxRequest=0;
const proposalKinds={note:'Highlight',decision:'Decision',question:'Open question',follow_up:'Follow-up',text:'Text draft',email:'Email draft',assignment:'Assignment plan'};
const handoffLabels={waiting:'Waiting locally',pending:'Pending in Hermes',held:'Held in Hermes',saved:'Saved in Hermes',declined:'Declined in Hermes'};
const inboxGroups=[
  ['What mattered',['note','decision','question']],
  ['What I said I’d do',['follow_up']],
  ['Ready to review',['text','email','assignment']],
];
function inboxItem(item) {
  return '<article class="inbox-card" data-item="'+escape(item.id)+'" data-version="'+item.version+'">'+
    '<div class="review-row">'+badge(proposalKinds[item.kind])+badge(({pending:'Pending',kept:'Kept',dismissed:'Dismissed'})[item.state])+
    (handoffLabels[item.handoff_state]?badge(handoffLabels[item.handoff_state]):'')+'</div>'+
    '<h3>'+escape(item.title)+'</h3>'+
    (item.evidence_changed?'<p class="inbox-uncertainty">Evidence changed after your decision.</p>':'')+
    (item.uncertainty?'<p class="inbox-uncertainty"><strong>Needs check</strong> '+escape(item.uncertainty)+'</p>':'')+
    '<p class="review-draft">'+escape(item.edited_text??item.detail)+'</p>'+
    '<details><summary>Evidence ('+item.sources.length+')</summary><ul class="inbox-evidence">'+item.sources.map(source=>
      '<li><button data-transcript="'+escape(source.recording)+'" data-offset="'+Number(source.start_s)+'"'+
       (source.playable?' data-citation="'+escape(source.citation)+'"':'')+'>'+
       (source.playable?'Open audio at ':'Open transcript at ')+escape(stampTime(source.start_s))+'</button> '+
       '<strong>'+escape(source.speaker)+'</strong><br><small>'+escape(source.text)+
       (source.segments.some(segment=>segment.time_uncertain)?' · Recording time estimated from upload':'')+'</small></li>'
    ).join('')+'</ul></details>'+
    '<div class="review-row"><button type="button" data-inbox-action="keep">Keep</button>'+
    '<button type="button" data-inbox-action="dismiss">Dismiss</button></div>'+
    '<details class="inbox-edit"><summary>Edit local text</summary><form class="inbox-edit-form">'+
    '<label>Draft or plan<textarea name="text" rows="5" maxlength="3000" required>'+escape(item.edited_text??item.detail)+'</textarea></label>'+
    '<button type="submit">Save edit</button></form></details></article>';
}
async function renderInbox() {
  const request=++inboxRequest, device=selected;
  if(!device){content.innerHTML='<section class="panel"><p class="empty">Connect a wearable to review its recordings.</p></section>';return;}
  try {
    const result=await api('/api/inbox/'+encodeURIComponent(device)+(inboxWindow?'?window='+encodeURIComponent(inboxWindow):''));
    if(request!==inboxRequest||viewName()!=='inbox'||device!==selected)return;
    inboxWindow=result.selected;
    const current=result.windows.find(window=>window.id===inboxWindow);
    const status=!current?'Waiting for two reported dock boundaries. You can review a time range now.':
      !current.rebuilt_at?'Queued for the local review worker.':
      result.items.length?'':'No suggestions from the completed recordings in this range.';
    content.innerHTML='<section class="panel inbox-panel">'+
      '<div class="review-row"><button id="handoff-toggle" type="button">'+
      (result.handoff_paused?'Resume Hermes handoff':'Pause Hermes handoff')+'</button>'+
      (!result.handoff_configured?'<span class="hint">Waiting for a compatible local Hermes adapter.</span>':'')+'</div>'+
      (result.windows.length?'<label>Review window <select id="inbox-window">'+result.windows.map(window=>
        '<option value="'+escape(window.id)+'"'+(window.id===inboxWindow?' selected':'')+'>'+
        (window.kind==='dock'?'Dock session':'Manual range')+' · '+escape(stamp(window.start))+' – '+escape(stamp(window.end))+'</option>').join('')+
        '</select></label>':'')+
      (current?'<p class="hint inbox-window-dates">'+escape(stamp(current.start)+' – '+stamp(current.end))+'</p>':'')+
      '<details class="inbox-range"><summary>Review a time range</summary><form id="inbox-range-form" class="review-row">'+
      '<label>Start <input name="start" type="datetime-local" required></label><label>End <input name="end" type="datetime-local" required></label>'+
      '<button type="submit">Queue review</button></form></details>'+
      (!getDevice()?.status?.bench&&getDevice()?.status?.dock_boundary_unknown?
        '<p class="hint">The board could not confirm this dock boundary. Review a time range if a session is missing.</p>':'')+
      (status?'<p class="hint">'+escape(status)+'</p>':'')+
      Object.entries(result.review_failures||{}).map(([recording,state])=>
        '<p class="hint">'+(state==='unavailable'?'Review unavailable':'Review retrying')+
        ' · '+escape(recording)+'</p>').join('')+
      inboxGroups.map(([title,kinds])=>{
        const items=result.items.filter(item=>kinds.includes(item.kind));
        return items.length?'<section><h2>'+escape(title)+'</h2><div class="inbox-list">'+
          items.map(inboxItem).join('')+'</div></section>':'';
      }).join('')+'</section>';
    if(byId('inbox-window'))byId('inbox-window').onchange=event=>{inboxWindow=event.target.value;renderInbox();};
    byId('handoff-toggle').onclick=()=>api('/api/hermes/task-handoff','PUT',{paused:!result.handoff_paused})
      .then(renderInbox).catch(error=>showNotice(error.message,true));
  } catch(error) {
    if(request===inboxRequest&&viewName()==='inbox')showNotice(error.message,true);
  }
}
async function inboxDecision(card, action, text) {
  const device=selected, window=card.dataset.windowId||inboxWindow;
  const controls=[...card.querySelectorAll('button')];
  controls.forEach(button=>{button.disabled=true;});
  try {
    await api('/api/inbox/'+encodeURIComponent(device)+'/'+encodeURIComponent(window)+'/'+encodeURIComponent(card.dataset.item),
      'PUT',{action,version:Number(card.dataset.version),...(text===undefined?{}:{text})});
    dayCache.clear();
    await pollStatus({refreshReview:false});
    if(viewName()==='inbox'&&selected===device&&inboxWindow===window)await renderInbox();
    if(viewName()==='home'&&selected===device)await renderDay();
    showNotice(action==='dismiss'?'Dismissed.':'Saved locally.');
  } catch(error) { showNotice(error.message,true); }
  finally { controls.forEach(button=>{button.disabled=false;}); }
}
let momentsPage = 1, momentsState = 'pending', momentsRequest = 0;
async function renderMoments() {
  const device = selected;
  const request = ++momentsRequest;
  const states = {pending:'Pending',kept:'Kept',dismissed:'Dismissed'};
  content.innerHTML = '<section class="panel" aria-busy="true">'+header('Review inbox','bookmark')+
    '<label for="moment-state">Show </label><select id="moment-state">'+Object.entries(states).map(([key, label])=>
    '<option value="'+key+'"'+(key===momentsState?' selected':'')+'>'+label+'</option>').join('')+'</select>'+
    '<div id="moments-list"><p class="hint">Loading moments…</p></div></section>';
  byId('moment-state').onchange = event => {
    momentsState = event.target.value;
    momentsPage = 1;
    renderMoments();
  };
  try {
    const result = device ? await api('/api/moments/'+encodeURIComponent(device)+'?state='+momentsState+'&page='+momentsPage)
                          : {items:[],has_more:false};
    if (request!==momentsRequest || viewName()!=='moments' || device!==selected) return;
    const rows = result.items.map(item => '<article class="moment-row" data-moment="'+escape(item.id)+'" data-recording="'+escape(item.recording_id)+'">'+
      '<button data-transcript="'+escape(item.recording_id)+'" data-offset="'+Number(item.start_s)+'">'+duration(item.start_s)+'</button>'+
      '<div><strong>'+escape(item.speaker||'Speaker unknown')+'</strong><p>'+escape(item.text)+'</p><small>'+escape(item.rules.join(', '))+'</small></div>'+
      '<div class="row-actions">'+(momentsState!=='kept'?'<button data-moment-state="kept">Keep</button>':'')+
      (momentsState!=='dismissed'?'<button data-moment-state="dismissed">Dismiss</button>':'')+
      (momentsState!=='pending'?'<button data-moment-state="pending">Restore</button>':'')+'</div></article>').join('');
    byId('moments-list').innerHTML = (rows||'<p class="empty">No '+momentsState+' moments on this page.</p>')+
      '<div class="pager"><button id="prev-moments" '+(momentsPage===1?'disabled':'')+'>Previous</button>'+
      '<span>Page '+count(momentsPage)+'</span><button id="next-moments" '+(!result.has_more?'disabled':'')+'>Next</button></div>';
    byId('prev-moments').onclick = () => { momentsPage--; renderMoments(); };
    byId('next-moments').onclick = () => { momentsPage++; renderMoments(); };
  } catch (error) {
    if (request===momentsRequest && viewName()==='moments')
      byId('moments-list').innerHTML = '<p class="empty">'+escape(error.message)+'</p>';
  } finally {
    if (request===momentsRequest && viewName()==='moments') content.firstElementChild?.setAttribute('aria-busy','false');
  }
}

function render() {
  if (!data) return;
  const view=viewName(), [title]=views[view];
  byId('heading').textContent=title;
  byId('page-description').textContent=dates.format(view==='home'?new Date(selectedDay+'T12:00:00'):new Date());
  byId('search-area').hidden=view!=='search';
  for (const node of document.querySelectorAll('[data-nav]')) {
    if (node.dataset.nav===view) node.setAttribute('aria-current','page');
    else node.removeAttribute('aria-current');
  }
  const device=getDevice();
  renderWorker(strip?.worker ?? data.worker);
  content.setAttribute('aria-busy','false');
  content.innerHTML=view==='home'?home(device):view==='settings'?settings(device):'';
  if(view==='home'){renderStatus();renderDay();}
  if(view==='moments')renderMoments();
  if(view==='inbox')renderInbox();
  if(view==='recordings')renderRecordings();
  if(view==='settings')byId('theme').onchange=event=>window.wearableTheme.set(event.target.value);
  renderStatus();
}
async function perform(action, message) {
  try { await action(); await refresh(); showNotice(message); }
  catch (error) { if (/Retry file removal/.test(error.message)) await refresh(); showNotice(error.message,true); }
}
byId('refresh').onclick=async event=>{
  const button=event.currentTarget;
  button.disabled=true;
  try {
    const updated=await refresh({waitForStatus:true});
    if(updated===true)showNotice('Updated.');
    else if(updated===false)showNotice('Sync status could not refresh.',true);
  } catch (error) { showNotice(error.message,true); }
  finally { button.disabled=false; }
};
selector.onchange=()=>{selected=selector.value;page=1;momentsPage=1;inboxWindow=null;strip=null;renderInboxBadge(0);byId('results').hidden=true;showNotice('');refresh().catch(e=>showNotice(e.message,true));};
let lastView=viewName();
window.addEventListener('hashchange',()=>{
  showNotice('');
  if(lastView!==viewName())page=1;
  lastView=viewName();
  render();
  pollStatus();
});
content.addEventListener('submit',event=>{
  if(event.target.id==='owner-name-form'){
    event.preventDefault();
    remember('owner-name',new FormData(event.target).get('name').trim()||'Anthony');
    render();
    showNotice('Display name saved.');
    return;
  }
  if(event.target.id==='display-name-form'){
    event.preventDefault();
    remember('name-'+selected,new FormData(event.target).get('name').trim()||'Wearable');
    render();
    showNotice('Display name saved.');
    return;
  }
  if(event.target.id==='inbox-range-form'){
    event.preventDefault();
    const fields=new FormData(event.target), device=selected;
    const start=new Date(fields.get('start')).getTime()/1000, end=new Date(fields.get('end')).getTime()/1000;
    if(!Number.isFinite(start)||!Number.isFinite(end)||end<=start||end-start>7*86400||end>Date.now()/1000+60){
      showNotice('Choose a past time range of up to seven days.',true);return;
    }
    api('/api/inbox/'+encodeURIComponent(device)+'/ranges','POST',{start,end}).then(result=>{
      if(viewName()!=='inbox'||device!==selected)return;
      inboxWindow=result.window;renderInbox();showNotice('Review queued.');
    }).catch(error=>showNotice(error.message,true));
    return;
  }
  if(event.target.matches('.inbox-edit-form')){
    event.preventDefault();
    inboxDecision(event.target.closest('[data-item]'),'edit',new FormData(event.target).get('text'));
    return;
  }
  if (event.target.id==='retention-form') {
    event.preventDefault();
    const retention_days=Number(new FormData(event.target).get('days'));
    perform(()=>api('/api/retention','PUT',{retention_days}),'Retention saved.');
    return;
  }
  if (event.target.id!=='settings-form') return;
  event.preventDefault();
  const fields=new FormData(event.target);
  const body={expected_revision:getDevice().desired.revision,recording_enabled:fields.has('recording_enabled')};
  for (const key of ['tx_quarter_dbm','segment_seconds','led_brightness','voice_sensitivity']) body[key]=Number(fields.get(key));
  perform(()=>api('/api/devices/'+encodeURIComponent(selected)+'/settings','PUT',body),'Settings saved.');
});
function workspaceClick(event){
  const inboxLink=event.target.closest('[data-inbox-window]');
  if(inboxLink)inboxWindow=inboxLink.dataset.inboxWindow;
  const button=event.target.closest('button');
  if (!button) return;
  if(button.dataset.inboxAction){
    inboxDecision(button.closest('[data-item]'),button.dataset.inboxAction);
    return;
  }
  if (button.dataset.momentState) {
    const {recording, moment}=button.closest('[data-moment]').dataset;
    button.disabled=true;
    api(keyPath(selected,recording)+'/moments/'+encodeURIComponent(moment),'PUT',{state:button.dataset.momentState})
      .then(()=>{if(viewName()==='moments')renderMoments();})
      .catch(error=>{button.disabled=false;showNotice(error.message,true);});
    return;
  }
  if(button.dataset.recordingFilter||button.dataset.recordingView){
    if(button.dataset.recordingFilter){
      recordingFilter=button.dataset.recordingFilter;remember('recording-filter',recordingFilter);
    }else{
      recordingView=button.dataset.recordingView;remember('recording-view',recordingView);
    }
    page=1;renderRecordings();return;
  }
  if(button.id==='prev-recordings'||button.id==='next-recordings'){
    page+=button.id==='prev-recordings'?-1:1;renderRecordings();return;
  }
  if(button.hasAttribute('data-diagnostics')){openDiagnostics();return;}
  if(button.dataset.dayDelta){moveDay(Number(button.dataset.dayDelta));return;}
  if(button.dataset.seekSource!==undefined){
    const audio=button.closest('.source-row').querySelector('audio');
    if(audio){ audio.currentTime=Number(button.dataset.seekSource);audio.play().catch(()=>{}); }
    else openTranscript(button.dataset.source,Number(button.dataset.seekSource)).catch(error=>showNotice(error.message,true));
    return;
  }
  if (button.dataset.mark!==undefined) {
    const audio=button.closest('article').querySelector('audio');
    audio.currentTime=Number(button.dataset.mark);
    audio.play().catch(error=>showNotice(error.message,true));
  } else if (button.id==='worker-control') {
    const paused=!(strip?.worker??data.worker).paused;
    perform(()=>api('/api/worker','POST',{paused}),paused?'Worker paused. Any current job can finish.':'Worker resumed.');
  } else if (button.dataset.transcript) {
    let offset=Number(button.dataset.offset||0);
    if(button.parts?.length>1 && event.detail>0){
      const rect=button.getBoundingClientRect();
      const time=button.parts[0].start + Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)) *
                 (button.parts.at(-1).end-button.parts[0].start);
      offset=(button.parts.find(part=>time<part.end) || button.parts.at(-1)).offset;
    }
    openTranscript(button.dataset.transcript,offset,button.hasAttribute('data-play'),button.dataset.citation).catch(error=>showNotice(error.message,true));
  } else if (button.dataset.window) {
    const minutes=Number(button.dataset.window), device=selected;
    confirmReview('Delete every recording overlapping the last '+minutes+' minutes for '+device+'? Later uploads with matching trusted timestamps will also be discarded.',()=>api('/api/privacy/'+encodeURIComponent(device),'POST',{minutes,confirm:true}));
  } else if (button.dataset.rerun) {
    perform(()=>api(keyPath(selected,button.dataset.rerun)+'/rerun','POST'),'Recording queued for processing.');
  } else if (button.dataset.delete || button.dataset.purge) {
    const dialog=byId('confirm'), recording=button.dataset.delete||button.dataset.purge;
    const device=button.dataset.device||selected;
    byId('delete-description').textContent='Delete '+recording+' and its audio, bookmarks, and local transcript from this PC?';
    dialog.returnValue='cancel';
    dialog.addEventListener('close',()=>{if(dialog.returnValue==='delete')perform(()=>api(keyPath(device,recording),'DELETE',{confirm:recording}),'Recording deleted.');},{once:true});
    dialog.showModal();
  }
}
content.addEventListener('click', workspaceClick);
byId('diagnostics').addEventListener('click',workspaceClick);

function confirmReview(description,action) {
  const dialog=byId('confirm'); byId('delete-description').textContent=description; dialog.returnValue='cancel';
  dialog.addEventListener('close',()=>{if(dialog.returnValue==='delete')perform(action,'Privacy window saved. Check Sync for files still pending removal.');},{once:true});
  dialog.showModal();
}
const speakerTone = span => {
  if (span.is_anthony) return 'speaker-mine';
  if (span.id === 'Unknown') return 'speaker-unknown';
  let hash = 0;
  for (const char of span.id) hash = (hash * 31 + char.codePointAt(0)) % 4;
  return 'speaker-tone-' + hash;
};
const speakerLabel = span => '<strong class="'+speakerTone(span)+'"'+
  (span.speaker_source==='owner_confirmed'?' title="Confirmed by you"':
    Number.isFinite(span.speaker_score)?' title="Anthony cosine score '+span.speaker_score.toFixed(3)+'"':'')+
  '>'+escape(span.speaker)+'</strong>';
async function openTranscript(recording, offset=0, play=false, citation=null, device=selected) {
  const dialog=byId('transcript-dialog'), detail=byId('transcript-detail');
  const query=citation?'?citation='+encodeURIComponent(citation):'';
  const {annotation,spans,gaps=[],speech_gaps=[],capture_warnings=[],recording:rec,provisional,speaker_feedback_stale}=await api(keyPath(device,recording)+'/transcript'+query);
  if(citation&&!rec?.playable)throw new Error('Source audio unavailable');
  const speakers=[...new Set(spans.map(s=>s.id))];
  const marks=rec?.bookmarks||[];
  const markButtons=marks.map((mark,index)=>'<button class="bookmark" data-time="'+mark+'" data-label="Bookmark '+(index+1)+'"><span aria-hidden="true">◆</span> '+stampTime(mark)+'</button>').join('');
  const lines=spans.map((span,index)=>{
    const attached=marks.filter(m=>m>=span.start_s-.5&&m<(spans[index+1]?.start_s??Infinity)-.5);
    const confirmed=span.speaker_source==='owner_confirmed', negative=span.speaker_source==='owner_negative';
    const feedback=!provisional&&span.text.trim()&&(rec?.playable||confirmed||negative)?
      '<div class="feedback-actions"><button type="button" class="speaker-feedback" data-feedback="'+index+
      '" data-kind="positive" aria-pressed="'+confirmed+'">'+(confirmed?'Undo confirmation':'This is me')+
      '</button><button type="button" class="speaker-feedback" data-feedback="'+index+
      '" data-kind="negative" aria-pressed="'+negative+'">'+(negative?'Undo Not me':'Not me')+'</button></div>':'';
    return '<div class="transcript-row" id="span-'+index+'" data-mine="'+Boolean(span.is_anthony)+'"><button data-time="'+Number(span.start_s)+'" aria-label="Play from '+stampTime(span.start_s)+'">'+stampTime(span.start_s)+'</button>'+speakerLabel(span)+'<div><p>'+escape(span.text)+(attached.length?'<small class="marked"><span aria-hidden="true">◆</span> Bookmark '+attached.map(stampTime).join(', ')+'</small>':'')+'</p>'+feedback+'</div></div>';
  }).join('');
  detail.innerHTML='<div class="transcript-top"><p class="context">TRANSCRIPT</p><h2 id="transcript-title">'+escape(recording)+'</h2><p class="hint">'+(rec?lengthLabel(rec.seconds)+' · ':'')+escape(annotation.tag||'No tag')+'</p></div>'+
    (provisional?'<p class="empty" role="status">Speech preview, full transcript pending</p>':'')+
    (speaker_feedback_stale?'<p class="hint">Speaker confirmations changed. Re-run this recording for updated automatic labels.</p>':'')+
    (capture_warnings.length?'<details class="transcript-edit"><summary>Capture warnings</summary><ul>'+capture_warnings.map(chunk=>{
      const facts=[];
      if(chunk.dropped_samples>0)facts.push(count(chunk.dropped_samples)+' dropped samples');
      if(chunk.segment_seconds!=null&&chunk.segment_seconds!==60)facts.push(chunk.segment_seconds+' s configured length');
      return '<li>Chunk '+count(chunk.segment_seq+1)+' · '+escape(facts.join(' · '))+'</li>';
    }).join('')+'</ul></details>':'')+
    (speech_gaps.length?'<details class="transcript-edit"><summary>No speech detected</summary><ul>'+speech_gaps.map(([start,end])=>
      '<li><button data-time="'+Number(start)+'">'+escape(stampTime(start))+'</button> · '+escape(lengthLabel(end-start))+' no speech</li>'
    ).join('')+'</ul></details>':'')+
    (gaps.length?'<div class="empty"><strong>Some audio segments are missing.</strong><ul>'+gaps.map(gap=>
      '<li>At '+escape(stampTime(gap.audio_offset_s))+': missing segment '+escape(gap.first_missing_seq)+
      (gap.first_missing_seq===gap.last_missing_seq?'':'–'+escape(gap.last_missing_seq))+'</li>').join('')+'</ul></div>':'')+
    (rec?.playable?audioPlayer({device_id:device,recording_id:recording},'metadata',query):'<p class="empty">Audio unavailable. You can still read any saved transcript.</p>')+
    (markButtons?'<div class="transcript-marks"><h3>Jump to bookmark</h3><div class="marks">'+markButtons+'</div></div>':'')+
    (rec?.chunks?.length?'<details class="transcript-edit"><summary>Source chunks</summary><ul>'+rec.chunks.map(chunk=>
      '<li><button data-time="'+Number(chunk.offset)+'">Chunk '+(chunk.sequence+1)+' · '+stampTime(chunk.offset)+'</button></li>').join('')+'</ul></details>':'')+
    (!provisional&&spans.some(span=>span.is_anthony!==undefined)?'<label class="speaker-filter"><input type="checkbox" id="transcript-mine"> Moments I said</label><p class="empty" id="no-mine" hidden>No moments labeled Anthony in this recording.</p>':'')+
    '<div class="transcript-lines">'+(lines||'<p class="empty">There is no saved transcript for this recording yet.</p>')+'</div>'+
    '<details class="transcript-edit"><summary>Edit speaker labels and tag</summary><form id="annotation-form"><div class="review-row"><label>Tag <select name="tag">'+['','Car','Class','Music'].map(tag=>'<option '+(tag===annotation.tag?'selected ':'')+'value="'+tag+'">'+(tag||'None')+'</option>').join('')+'</select></label></div>'+
    speakers.map((id,i)=>'<div class="review-row"><label>'+escape(id)+' <input name="speaker-'+i+'" maxlength="80" required value="'+escape(annotation.speakers[id]||id)+'"></label></div>').join('')+
    '<button>Save labels and tag</button></form></details>';
  detail.querySelector('form').onsubmit=event=>{
    event.preventDefault();const fields=new FormData(event.target);
    const names=Object.fromEntries(speakers.map((id,i)=>[id,fields.get('speaker-'+i)]));
    perform(()=>api(keyPath(device,recording)+'/annotation','PUT',{tag:fields.get('tag'),speakers:names}),'Review labels saved.');
    dialog.close();
  };
  const audio=detail.querySelector('audio');
  function sourceUnavailable(){
    if(detail.querySelector('.source-unavailable'))return;
    const message=document.createElement('p');
    message.className='empty source-unavailable';
    message.setAttribute('role','status');
    message.textContent='Source audio unavailable';
    audio.after(message);
  }
  if(citation&&audio)audio.addEventListener('error',sourceUnavailable,{once:true});
  const filter=detail.querySelector('#transcript-mine');
  if(filter) filter.onchange=()=>{
    for(const row of detail.querySelectorAll('.transcript-row[data-mine=false]')) row.hidden=filter.checked;
    byId('no-mine').hidden=!filter.checked||spans.some(span=>span.is_anthony);
  };
  function jump(seconds, play, tolerance=0) {
    if(citation&&audio&&Number.isFinite(audio.duration)&&seconds>=audio.duration){
      sourceUnavailable();
      return;
    }
    const i=spans.findLastIndex(s=>s.start_s<=seconds+tolerance);
    const row=detail.querySelector('#span-'+Math.max(0,i));
    detail.querySelector('.transcript-row.is-current')?.classList.remove('is-current');
    if(row){row.classList.add('is-current');if(seconds>0)row.scrollIntoView({block:'nearest'});}
    if(audio){audio.currentTime=seconds;if(play)audio.play().catch(()=>{});}
  }
  detail.onclick=async event=>{
    const feedback=event.target.closest('[data-feedback]');
    if(feedback){
      const span=spans[Number(feedback.dataset.feedback)];
      const negative=feedback.dataset.kind==='negative';
      const confirmed=span.speaker_source!==(negative?'owner_negative':'owner_confirmed');
      feedback.disabled=true;
      try{
        await api(keyPath(device,recording)+'/speaker-feedback','PUT',{
          start_s:span.start_s,end_s:span.end_s,text:span.text,confirmed,negative
        });
        if(selected===device&&dialog.open&&detail.contains(feedback)){
          const offset=audio?.currentTime||0;
          dialog.close();
          await openTranscript(recording,offset,false,citation,device);
        }
        showNotice(confirmed?(negative?'Saved as another speaker.':'Your speaker confirmation was saved.'):'Speaker feedback removed.');
      }catch(error){
        feedback.disabled=false;
        showNotice(error.message,true);
      }
      return;
    }
    const target=event.target.closest('[data-time]');
    if(target)jump(Number(target.dataset.time),true,target.classList.contains('bookmark') ? 0.5 : 0);
  };
  const split=!citation&&viewName()==='recordings'&&matchMedia('(min-width:700px) and (max-width:1100px)').matches;
  dialog.classList.toggle('transcript-pane',split);
  if(split)dialog.show();else dialog.showModal();
  if(offset||play){
    if(audio&&!audio.readyState)audio.addEventListener('loadedmetadata',()=>jump(offset,play),{once:true});
    else jump(offset,play);
  }
}

async function openEvidenceLink(){
  const hash=location.hash.slice(1);
  if(!hash.startsWith('recordings?'))return;
  const params=new URLSearchParams(hash.slice('recordings?'.length));
  const {device,recording,citation,at}=Object.fromEntries(params);
  if(!device||!recording||!citation||!Number.isFinite(Number(at))||Number(at)<0){
    showNotice('Source audio unavailable',true);
    return;
  }
  if(data.devices.some(entry=>entry.id===device)&&selected!==device){
    selected=device;
    await refresh();
  }
  try{await openTranscript(recording,Number(at),false,citation,device);}
  catch{showNotice('Source audio unavailable',true);}
}
byId('transcript-search').onsubmit=async event=>{
  event.preventDefault();if(!selected)return;
  try{
    const mine=byId('search-mine').checked;
    const {matches}=await api('/api/search/'+encodeURIComponent(selected)+'?q='+encodeURIComponent(byId('query').value)+(mine?'&mine=true':''));
    const result=byId('results');
    result.innerHTML='<h2>'+(mine?'Moments I said':'Search results')+'</h2>'+(matches.map(m=>'<div class="transcript-row"><button data-seek="'+escape(m.recording_id)+'" data-time="'+Number(m.start_s)+'">'+stampTime(m.start_s)+'</button>'+speakerLabel(m)+'<p><small>'+escape(m.recording_id)+'</small>'+escape(m.text)+'</p></div>').join('')||'<p class="empty">'+(mine?'No matching moments labeled Anthony.':'No matching text. Try another word or phrase.')+'</p>');
    result.hidden=false;
    result.scrollIntoView({block:'start'});
    result.onclick=e=>{const btn=e.target.closest('[data-seek]');if(btn)openTranscript(btn.dataset.seek,Number(btn.dataset.time),true).catch(error=>showNotice(error.message,true));};
  }catch(error){showNotice(error.message,true);}
};
byId('search-mine').onchange=event=>{byId('query').required=!event.target.checked;};
const dayCache=new Map();
let selectedDay=localDay(new Date()), strip=null, statusRequest=0, dayRequest=0;
function localDay(value) {
  return value.getFullYear()+'-'+String(value.getMonth()+1).padStart(2,'0')+'-'+String(value.getDate()).padStart(2,'0');
}
function lengthLabel(seconds) {
  const n=Math.max(0,Math.floor(seconds));
  const h=Math.floor(n/3600), m=Math.floor(n%3600/60), s=n%60;
  return h ? h+' h '+m+' min' : m ? m+' min '+String(s).padStart(2,'0')+' s' : s+' s';
}
function stampTime(s) {return duration(s);}
function relative(seconds) {
  if(seconds==null) return 'Unknown';
  const ago=Math.max(0,Math.floor(Date.now()/1000-seconds));
  if(ago<60) return 'just now';
  if(ago<3600) return Math.floor(ago/60)+' min ago';
  if(ago<86400) return Math.floor(ago/3600)+' h ago';
  return Math.floor(ago/86400)+' d ago';
}
function relativeMarkup(seconds) {
  if(seconds==null) return 'Unknown';
  const exact=new Date(seconds*1000);
  return '<time datetime="'+exact.toISOString()+'" title="'+escape(exact.toLocaleString())+'">'+relative(seconds)+'</time>';
}
function bytesLabel(bytes) {
  if(bytes==null) return 'Unknown';
  if(bytes>=2**30) return (bytes/2**30).toFixed(2)+' GiB';
  if(bytes>=2**20) return (bytes/2**20).toFixed(1)+' MiB';
  if(bytes>=1024) return (bytes/1024).toFixed(1)+' KiB';
  return bytes+' B';
}
function greeting(){
  const hour=new Date().getHours();
  return 'Good '+(hour<12?'morning':hour<18?'afternoon':'evening')+', '+ownerName();
}
function home(){
  return '<div class="day-heading"><div><h2>'+escape(greeting())+'</h2></div><div class="date-controls">'+
    '<label class="sr-only" for="day-picker">Recording day</label><button data-day-delta="-1" aria-label="Previous day">‹</button>'+
    '<input id="day-picker" type="date" value="'+escape(selectedDay)+'"><button data-day-delta="1" aria-label="Next day">›</button>'+
    '</div></div><div class="day-hero"><section class="panel brief-card" aria-labelledby="brief-title"><h2 id="brief-title">Today’s brief</h2>'+
    '<div id="day-brief"><p class="hint">Loading the brief…</p></div></section>'+
    '<section class="panel approval-card"><h2>Needs approval</h2><div id="day-approvals"><p class="hint">Loading review items…</p></div></section></div>'+
    '<section class="panel day-timeline"><h2>Speech timeline</h2><div id="day-content"><p class="hint">Loading timeline…</p></div></section>'+
    '<div class="day-lower"><section class="panel"><div class="section-line"><h2>Recent conversations</h2><a href="#recordings">Recordings ›</a></div>'+
    '<div id="day-conversations"></div></section>'+
    '<section class="panel"><div class="section-line"><h2>Recent moments</h2><a href="#moments">Moments ›</a></div>'+
    '<div id="day-moments"></div></section></div>'+
    '<section class="panel battery-panel"><h2>Daily battery</h2><div id="day-battery"></div></section>'+
    '<section class="panel compact-device" id="home-device" aria-label="Device"></section>';
}
function openDiagnostics(){
  if(!data)return;
  const drawer=byId('diagnostics');
  renderStatus();
  if(!drawer.open)drawer.showModal();
}
byId('device-pill').onclick=openDiagnostics;
byId('rail-worker').onclick=()=>{
  openDiagnostics();
  byId('worker-control')?.focus();
};
function renderInboxBadge(pending) {
  const navCount=byId('inbox-nav-count');
  navCount.hidden=!pending;
  navCount.textContent=pending>99?'99+':String(pending);
  navCount.closest('a').setAttribute('aria-label',pending?'Review inbox, '+pending+' pending':'Review inbox');
}
async function pollStatus({refreshReview=true}={}) {
  const current=++statusRequest, device=selected;
  try {
    const response=await api('/api/status'+(device?'?device='+encodeURIComponent(device):''));
    if(current!==statusRequest || device!==selected) return;
    const old=strip?strip.last_upload:getDevice()?.last_upload;
    const oldReview=strip?.review_version;
    const batteryChanged=response.device?.battery_sense && response.seen_at!==strip?.seen_at;
    strip=response;renderWorker(strip.worker);renderStatus();renderInboxBadge(response.pending_approvals??0);
    if(refreshReview&&viewName()==='inbox'&&oldReview!==response.review_version&&
       !content.querySelector('.inbox-edit[open], .inbox-range[open]'))await renderInbox();
    if(old!==response.last_upload){
      for(const key of dayCache.keys()) if(key.startsWith(device+'/'))dayCache.delete(key);
      if(viewName()==='home'&&byId('day-picker'))await refresh();
    } else if(refreshReview&&(oldReview!==response.review_version||batteryChanged)){
      for(const key of dayCache.keys()) if(key.startsWith(device+'/'))dayCache.delete(key);
      if(viewName()==='home'&&byId('day-picker'))await renderDay();
    }
    return true;
  } catch {
    if(current!==statusRequest || device!==selected) return;
    byId('device-pill').title='Status could not refresh. Open Diagnostics to try again.';
    return false;
  }
}
function renderWorker(worker) {
  if(!worker)return;
  const label=({running:'Pipeline ready',paused:'Pipeline paused',offline:'Pipeline offline'})[worker.state]??'Pipeline status';
  byId('worker-state').textContent=label;
  byId('rail-worker').dataset.state=worker.state;
  byId('rail-worker').title=label;
  byId('rail-worker').setAttribute('aria-label',label);
}
function chargeLabel(status) {
  return ({charging:'Charging',done:'Fully charged',fault:'Charge fault',not_docked:'Not charging',bench:'USB bench power'})[status?.charge_state]||
    (status?.charging===true?'Charging':status?.charging===false?'Not charging':'Charging state unavailable');
}
function renderStatus() {
  if(!data)return;
  const device=getDevice(), report=strip?.device??device?.status, name=deviceName(device);
  const last=strip?.last_upload??device?.last_upload;
  const state=report?.docked===true?'Docked':device?.seen_at||strip?.seen_at?'Online':'Awaiting sync';
  const pill=byId('device-pill');
  pill.dataset.syncAge=syncAgeState(last);
  pill.innerHTML='<span class="signal"></span><span class="pill-name">'+escape(name)+'</span><span class="pill-state">'+
    escape(state)+'</span>'+((last||Number.isFinite(report?.battery_pct))?'<small>'+
      (last?'Synced '+relativeMarkup(last):'')+
      (Number.isFinite(report?.battery_pct)?(last?' · ':'')+'<span aria-label="Estimated battery">'+report.battery_pct+'%</span>':'')+
      '</small>':'');
  pill.title='Open device diagnostics';
  for(const option of selector.options)option.textContent=deviceName(data.devices.find(d=>d.id===option.value));
  const target=byId('home-device'), battery=report?.battery_pct;
  if(target)target.innerHTML='<div class="section-line"><h2>'+escape(name)+'</h2><button data-diagnostics>Diagnostics ›</button></div>'+
    '<div class="device-facts"><span>'+escape(state)+(last?' · Synced '+relativeMarkup(last):'')+'</span><span>'+
    escape(chargeLabel(report))+'</span><span>'+(report?.sd_free_bytes==null?'SD storage not reported':
    escape(bytesLabel(report.sd_free_bytes))+(report.sd_total_bytes!=null?' of '+escape(bytesLabel(report.sd_total_bytes)):' free · capacity unavailable'))+
    '</span><span class="hint">'+(Number.isFinite(battery)&&battery>=0&&battery<=100?
    'Battery '+battery+'%':'Battery telemetry pending')+'</span></div>';
  const mount=byId('diagnostic-content'), worker=strip?.worker??data.worker;
  const cell=(label,value)=>'<div><dt>'+label+'</dt><dd>'+escape(value??'Not reported')+'</dd></div>';
  const fact=(v,unit)=>v==null?null:v+unit;
  const events=(strip?.events??data.events??[]).filter(event=>!event.device_id||event.device_id===selected);
  const warningLabels={NO_SYNC_24H:'No device contact for 24 hours.',SD_NEARLY_FULL:'The SD card is nearly full.',LOW_BATTERY:'Battery is low.'};
  const warnings=data.alerts.filter(alert=>alert.device===selected).map(alert=>
    '<p class="diagnostic-event">'+badge(warningLabels[alert.code]||alert.code,'warn')+'</p>').join('');
  const purges=data.purge_pending.map(entry=>'<div class="diagnostic-event"><p>Delete pending · '+escape(entry.recording_id)+'</p>'+
    '<button data-purge="'+escape(entry.recording_id)+'" data-device="'+escape(entry.device_id)+'">Retry deletion</button></div>').join('');
  mount.innerHTML='<section class="drawer-group"><h3>Device</h3><dl>'+
    cell('Device ID',device?.id)+cell('Wi‑Fi signal',fact(report?.rssi_dbm,' dBm'))+
    cell('Transmit power',report?.effective_tx_quarter_dbm==null?null:report.effective_tx_quarter_dbm/4+' dBm'+
      (report.tx_power_source==='bench_override'?' · USB override':''))+
    cell('Firmware',report?.firmware_version)+cell('Boot count',report?.reset_count)+
    cell('Last reset',report?.reset_reason?.replaceAll('_',' ').toLowerCase())+
    cell('Quarantined SD chunks',report?.rejected_count)+cell('Unreadable recording seals',report?.bad_seal_groups)+
    cell('Unrecovered SD chunks',report?.unrecovered_count)+
    cell('Last rejection',report?.last_rejected_code)+
    ([battery,report?.battery_mv,report?.undocked_battery_mv,report?.battery_adc_mv].some(Number.isFinite)?
    (Number.isFinite(battery)?cell('Battery',battery+'%'):'')+
    (report.battery_mv==null?'':cell('Battery voltage',fact(report.battery_mv,' mV')))+
    (report.undocked_battery_mv==null?'':cell('Undocked battery voltage',fact(report.undocked_battery_mv,' mV')))+
    (report.battery_adc_mv==null?'':cell('Battery ADC',fact(report.battery_adc_mv,' mV'))):
    '<div class="battery-pending"><dt>Battery telemetry pending</dt><dd></dd></div>')+
    cell('SD storage free',report?.sd_free_bytes==null?null:bytesLabel(report.sd_free_bytes))+
    cell('Charging',chargeLabel(report))+cell('Last seen',(strip?.seen_at??device?.seen_at)?stamp(strip?.seen_at??device?.seen_at):null)+
    cell('Recording',report?report.recording_active?'Capturing':report.recording_enabled?'Ready':'Off':null)+
    '</dl></section><section class="drawer-group"><h3>Sync and transcription</h3><dl>'+
    cell('Intake',strip?strip.intake_up?'Reachable':'Unavailable':null)+
    cell('Worker',({running:'Running',paused:'Paused',offline:'Offline'})[worker?.state])+
    cell('Uploads today',device?.today)+cell('On device',report?.queue_count)+
    cell('Chunks processed',report?.drain_total==null?null:count(report.drain_processed)+' of '+count(report.drain_total))+
    cell('Speech chunks processed',report?.speech_processed)+cell('Speech chunks pending',report?.speech_pending)+
    cell('Last upload',last?stamp(last):null)+cell('PC storage used',strip?.storage_bytes==null?null:bytesLabel(strip.storage_bytes))+
    '</dl><button id="worker-control">'+(worker?.paused?'Resume worker':'Pause worker')+'</button></section>'+
    '<section class="drawer-group"><h3>Event log</h3>'+warnings+
    (events.map(event=>'<div class="diagnostic-event"><p>'+escape(event.description)+
    (event.recovered?' '+badge('Recovered','good'):event.active?' '+badge('Active','error'):'')+
    '</p><small>'+escape(stamp(event.happened))+' · '+escape(event.source)+'</small>'+
    (event.auth_recovery?'<details class="auth-recovery"><summary>Auth recovery</summary><p>'+
      escape(event.auth_recovery)+'</p></details>':'')+'</div>').join('')||
    '<p class="hint">No recent events.</p>')+purges+'</section>';
  const samples=(data.battery??[]).filter(sample=>sample.time>=Date.now()/1000-86400);
  if(samples.length)mount.insertAdjacentHTML('beforeend','<section class="drawer-group"><h3>Battery history · 24 h</h3><ul class="battery-history">'+
    samples.slice().reverse().map(sample=>'<li>'+escape(stamp(sample.time))+' · '+(sample.mv/1000).toFixed(2)+' V</li>').join('')+'</ul></section>');
}
function moveDay(amount) {
  const day=new Date(selectedDay+'T12:00:00');
  day.setDate(day.getDate()+amount);
  selectedDay=localDay(day);render();
}
function getDay(day) {
  if(!selected) return Promise.resolve(null);
  const key=selected+'/'+day;
  if(!dayCache.has(key)){
    const request=api('/api/day/'+encodeURIComponent(selected)+'?day='+encodeURIComponent(day)).catch(error=>{
      if(dayCache.get(key)===request)dayCache.delete(key);
      throw error;
    });
    dayCache.set(key,request);
  }
  return dayCache.get(key);
}
async function renderDay() {
  const generation=++dayRequest;
  const today=localDay(new Date()), dayName=selectedDay===today?'today':'on this day';
  byId('page-description').textContent=dates.format(new Date(selectedDay+'T12:00:00'));
  byId('brief-title').textContent=selectedDay===today?'Today’s brief':'Day brief';
  byId('day-picker').onchange=event=>{if(event.target.value){selectedDay=event.target.value;renderDay();}};
  try{
    const day=await getDay(selectedDay);
    if(generation!==dayRequest||viewName()!=='home')return;
    const summary=day?.summary;
    const total=day?.conversation_count??0;
    byId('day-brief').innerHTML=total?
      '<p class="brief-lead">'+total+' conversation'+(total===1?'':'s')+' captured '+dayName+'.</p>'+
      '<div class="brief-facts"><div><span>Captured time</span><strong>'+lengthLabel(day.captured_seconds)+'</strong></div>'+
      '<div><span>Moments</span><strong>'+count(day.moment_count)+'</strong></div>'+
      '<div><span>Open review</span><strong>'+count(day.approval_count)+'</strong></div></div>'+
      (summary.topics.length?'<div class="brief-line"><span>Topics</span><div class="topic-list">'+summary.topics.map(topic=>badge(topic)).join('')+'</div></div>':'')+
      (summary.people.length?'<div class="brief-line"><span>Speakers</span><strong>'+escape(summary.people.join(', '))+'</strong></div>':''):
      '<div class="brief-empty"><p>No conversations captured yet '+dayName+'. Dock your wearable to sync.</p>'+
      '<button class="link-button" data-day-delta="-1">View previous day →</button></div>';
    const approvals=day?.approvals??[];
    byId('day-approvals').innerHTML=(day?.adapter_offline?'<p class="adapter-note">'+badge('Adapter offline · Queued safely')+'</p>':'')+
      (approvals.length?approvals.map(item=>'<article class="approval-row" data-item="'+escape(item.id)+
      '" data-version="'+item.version+'" data-window-id="'+escape(item.window)+'">'+
      '<div class="approval-meta">'+badge(proposalKinds[item.kind]||item.kind)+'<time>'+escape(clock(item.source_time))+'</time></div>'+
      '<strong title="'+escape(item.title)+'">'+escape(item.title)+'</strong>'+
      '<div class="approval-actions"><button class="primary" data-inbox-action="keep">Approve</button>'+
      '<button data-inbox-action="dismiss">Dismiss</button></div></article>').join(''):'<p class="hint">No items need approval for this day.</p>')+
      '<a class="card-footer" href="#inbox" '+(approvals.length?'data-inbox-window="'+escape(approvals[0].window)+'"':'')+
    '>Open Review Inbox ('+count(day?.approval_count??0)+') →</a>';
    byId('day-conversations').innerHTML=(day?.conversations??[]).map(group=>{
      const playable=group.recordings.find(rec=>rec.playable&&rec.speech==='words')??group.recordings.find(rec=>rec.playable);
      const source=playable??group.recordings[0];
      return '<button class="day-result" data-transcript="'+escape(source.recording_id)+'" '+(playable?'data-play':'')+
        '><span class="result-glyph" aria-hidden="true">'+(playable?'▶':icon('transcript'))+'</span><span><strong>'+
        escape(group.title)+'</strong><small>'+escape(clock(group.start))+' · '+lengthLabel(group.seconds)+' · '+
        escape(group.speakers.join(', '))+'</small></span>'+icon('next')+'</button>';
    }).join('')||'<p class="hint">No conversations for this day.</p>';
    byId('day-moments').innerHTML=(day?.moments??[]).map(moment=>
      '<button class="day-result" data-transcript="'+escape(moment.recording_id)+'" data-offset="'+Number(moment.start_s)+
      '"><span class="result-glyph">'+icon('bookmark')+'</span><span><strong>'+escape(moment.text)+
      '</strong><small>'+escape(moment.speaker||'Unknown')+' · '+escape(clock(moment.source_time))+'</small></span>'+icon('next')+'</button>'
    ).join('')||'<p class="hint">No moments for this day.</p>';
    renderTimeline(day);
    renderBattery(day);
  }catch(error){
    if(generation===dayRequest&&byId('day-content')) {
      for(const id of ['day-brief','day-approvals','day-content','day-conversations','day-moments','day-battery'])
        byId(id).innerHTML='<p class="hint">Could not load this day. Refresh in Diagnostics to try again.</p>';
    }
  }
}
const batteryActivities={recording:'Recording',sd_write:'SD write',wifi_connecting:'Wi-Fi connecting',
  uploading:'Uploading',idle:'Idle'};
function renderBattery(day) {
  const mount=byId('day-battery'), monitor=day?.battery_monitor;
  const samples=monitor?.samples??[];
  const sense=strip?.device?.battery_sense??getDevice()?.status?.battery_sense;
  const invalid=(selectedDay===localDay(new Date())&&sense==='not_connected')||
    (samples.length>0&&samples.at(-1).mv==null);
  const stats=invalid?'Battery sense not connected':
    monitor?.percent!=null?'Estimated battery '+monitor.percent+'%':'No timed battery samples for this day.';
  mount.innerHTML='<p class="hint">'+stats+
    (invalid||monitor?.drain_per_hour==null?'':' · '+monitor.drain_per_hour+' percentage points/h · ~'+monitor.hours_remaining+' h remaining')+
    '</p>';
  if(!samples.some(sample=>sample.mv!=null))return;

  const span=day.end-day.start, left=time=>100*(time-day.start)/span;
  mount.insertAdjacentHTML('beforeend','<div class="battery-axis"><span>4.35 V</span><span>3.00 V</span></div>'+
    '<canvas width="600" height="122" aria-label="Battery voltage by local time" role="img"></canvas>'+
    '<div class="battery-bands" aria-label="Activity during battery samples"></div>'+
    '<div class="battery-axis"><span>'+escape(clock(day.start))+'</span><span>'+escape(clock(day.end))+'</span></div>'+
    '<div class="battery-legend">'+Object.entries(batteryActivities).map(([key,label])=>
      '<span class="battery-'+key+'">'+label+'</span>').join('')+'</div>');
  const canvas=mount.querySelector('canvas'), ctx=canvas.getContext('2d');
  const bands=mount.querySelector('.battery-bands');
  ctx.fillStyle=ctx.strokeStyle=getComputedStyle(canvas).color;
  ctx.lineWidth=2;
  let prev;
  for(const sample of samples){
    if(sample.mv==null){prev=null;continue;}
    const x=left(sample.time)*6,y=119-(sample.mv-3000)/1350*116;
    ctx.fillRect(x-1,y-1,2,2);
    if(prev && sample.boot_id===prev.boot && sample.time-prev.time<=180){
      ctx.beginPath();ctx.moveTo(prev.x,prev.y);ctx.lineTo(x,y);ctx.stroke();
    }
    prev={x,y,time:sample.time,boot:sample.boot_id};
    const band=document.createElement('span');
    band.className='battery-'+sample.activity;
    band.style.left=left(sample.time)+'%';
    band.style.width=(6000/span)+'%';
    band.title=clock(sample.time)+' · '+batteryActivities[sample.activity]+' · '+(sample.mv/1000).toFixed(3)+' V'+
      (sample.rssi==null?'':' · '+sample.rssi+' dBm');
    bands.append(band);
  }
}
function renderTimeline(day) {
  const mount=byId('day-content');
  const blocks=day?.speech_blocks??[];
  if(!blocks.length){mount.innerHTML='<p class="hint">No transcribed speech on this day.</p>';return;}
  mount.innerHTML='<div class="speech-axis" aria-hidden="true"><span>Midnight</span><span>6 AM</span><span>Noon</span><span>6 PM</span><span>Midnight</span></div>'+
    '<div class="speech-lane" role="group" aria-label="Captured speech across the local day"></div>';
  const lane=mount.querySelector('.speech-lane'), dayLength=day.end-day.start;
  for(const block of blocks){
    const button=document.createElement('button');
    button.className='speech-block';
    button.dataset.transcript=block.recording;
    button.dataset.offset=block.offset;
    button.style.left=Math.min(99.5,100*(block.start-day.start)/dayLength)+'%';
    button.style.width=100*(block.end-block.start)/dayLength+'%';
    const title='Open speech at '+clock(block.start);
    button.title=title;button.setAttribute('aria-label',title);
    lane.append(button);
  }
}
window.addEventListener('hashchange',()=>{if(data)openEvidenceLink();});
refresh().then(openEvidenceLink).catch(()=>{
  content.setAttribute('aria-busy','false');
  content.innerHTML='<section class="panel"><h2>Dashboard unavailable</h2><p class="empty">The wearable data could not load. Check that the dashboard is running, then try Refresh.</p></section>';
});
setInterval(()=>{if(!document.hidden)pollStatus();},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)pollStatus();});

document.addEventListener('change',event=>{
  if(event.target.id!=='phone-navigation')return;
  remember('phone-nav',event.target.value);
  syncPhoneNav();
});
