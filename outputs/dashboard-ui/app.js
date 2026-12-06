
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
const stat = (label, value, note) => '<div class="stat"><span class="label">'+label+'</span><strong>'+escape(value)+'</strong><small>'+escape(note)+'</small></div>';
const keyPath = (d,r) => '/api/recordings/'+encodeURIComponent(d)+'/'+encodeURIComponent(r);
const tx = [8,20,28,34,44,52,60,68,74,76,78];
const views = {
  home:['Daily overview','Home',''],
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
async function refresh() {
  const id=++loadId;
  const next=await api('/api/overview?page='+page+(selected?'&device='+encodeURIComponent(selected):''));
  if(id!==loadId)return;
  data=next;
  if (!data.devices.some(d=>d.id===selected)) selected = data.devices[0]?.id;
  selector.innerHTML = data.devices.map(d=>'<option value="'+escape(d.id)+'"'+(d.id===selected?' selected':'')+'>'+escape(d.id)+'</option>').join('');
  selector.hidden = data.devices.length === 0;
  dayCache.clear();
  render();
  pollStatus();
}
function getDevice() {return data.devices.find(d=>d.id===selected);}
function overview(device) {
  const s = device?.status;
  const dock = s ? badge(s.docked?'Docked':'Undocked',s.docked?'good':'') : badge('No report');
  const charge = ({charging:'Charging',done:'Full',fault:'Fault',not_docked:'Undocked',bench:'Bench (USB)'})[s?.charge_state]
    || (s?.charging==null?'Unknown':s.charging?'Charging':'Idle');
  const worker = data.worker;
  const workerLabel = {paused:'Paused',running:'Running',offline:'Offline'}[worker.state];
  const issues = data.failures.filter(entry=>entry.device_id===selected||entry.device_id==null).slice(0,4).map(entry=>
    '<div class="fail-row"><code>'+escape(entry.code)+'</code><span>'+escape(entry.source)+' · '+escape(stamp(entry.happened))+'</span></div>').join('');
  const purges = data.purge_pending.map(entry=>'<div class="fail-row"><span>Delete pending · '+escape(entry.recording_id)+'</span><button data-purge="'+escape(entry.recording_id)+'" data-device="'+escape(entry.device_id)+'">Retry deletion</button></div>').join('');
  return '<div class="overview"><section class="panel">'+header('Device status','device',dock)
    +'<div class="stats">'+stat('Battery',s?.bench?'Bench (USB)':number(s?.battery_pct,'%'),s?.bench?'USB power · no battery reading':s?.undocked_battery_mv!=null
      ? (s.undocked_battery_mv/1000).toFixed(2)+' V undocked'+(s.battery_mv!=null?' · '+(s.battery_mv/1000).toFixed(2)+' V docked':'')
      : s?.battery_mv==null?'Battery sense unavailable':(s.battery_mv/1000).toFixed(2)+' V'+(s.under_charge?' docked':'')+' · ADC '+(s.battery_adc_mv??'—')+' mV')+
    stat('SD free',s?.sd_free_bytes==null?'—':(s.sd_free_bytes/2**30).toFixed(1)+' GiB','microSD storage')+
    stat('Wi-Fi signal',number(s?.rssi_dbm,' dBm'),'Last reported RSSI')+'</div>'
    +'<div class="details"><span>Recording <strong>'+escape(!s?'Unknown':s.recording_enabled?(s.recording_active?'On · capturing':'On · ready'):'Off')+'</strong></span><span>Charging <strong>'+charge+'</strong></span><span>Firmware <strong>'+escape(s?.firmware_version)+'</strong></span><span>Last seen <strong>'+escape(stamp(device?.seen_at))+'</strong></span>'
    +'<span id="effective-tx"></span><span id="last-reset" hidden></span></div></section>'
    +'<section class="panel">'+header('Sync & worker','sync',badge(workerLabel,worker.state==='running'?'good':worker.state==='paused'?'warn':''))
    +(s?.drain_total!=null?'<p class="hint">'+count(s.drain_processed)+' of '+count(s.drain_total)+
        ' chunks processed · '+count(s.speech_processed)+' likely speech processed · '+
        count(s.speech_pending)+' likely speech pending</p>':'')
    +'<div class="sync-values"><span><strong>'+count(s?.queue_count)+'</strong> on device</span><span><strong>'+count(device?.today)+'</strong> uploaded today</span><span>Last upload <strong>'+escape(clock(device?.last_upload))+'</strong></span></div>'
    +'<div class="failures"><p class="hint" id="rejected-count" hidden></p>'
    +(issues||'<p class="hint">No recent upload failures</p>')+purges+'</div><div class="settings-foot"><button id="worker-control">'+(worker.paused?'Resume worker':'Pause worker')+'</button></div></section></div>'+reviewOverview(device);
}
function recordings() {
  let lastDay;
  let rows = '';
  for (const rec of data.recordings.filter(r=>r.device_id===selected)) {
    const day = rec.timestamp==null?'Date unknown':dates.format(new Date(rec.timestamp*1000));
    if (lastDay!==day) rows += '<div class="day-title">'+escape(day)+'</div>';
    lastDay = day;
    const audio = keyPath(rec.device_id,rec.recording_id)+'/audio';
    const speechLabel = {words:'Words transcribed',no_speech:'No speech detected',no_words:'No words transcribed'}[rec.speech];
    const label = rec.upload_expected > rec.upload_received && rec.state==='queued' ? 'Uploading '+rec.upload_received+'/'+rec.upload_expected : {'faster-whisper':rec.partial?'Partial transcript':'Transcribed','speech-preview':'Speech preview',stub:'Stub',queued:'Queued',failed:'Failed'}[rec.state] || 'Queued';
    const marks = rec.bookmarks.map(t=>'<button data-mark="'+t+'" '+(rec.playable?'':'disabled')+' title="Seek to bookmark">'+duration(t)+'</button>').join('');
    rows += '<article class="track" data-recording="'+escape(rec.recording_id)+'"><div title="'+escape(rec.recording_id)+'"><strong>'+escape((rec.timestamp==null?'Time unknown':clock(rec.timestamp))+' · '+lengthLabel(rec.seconds)+(rec.boot!=null?' · boot '+rec.boot+' #'+rec.recording_number:''))+'</strong>'+(rec.time_uncertain?'<small>Time approximate</small>':'')+(rec.speakers?.length?'<small class="recording-speakers">'+escape(rec.speakers.join(', '))+'</small>':'')+(rec.tag?'<small class="review-tag">'+escape(rec.tag)+'</small>':'')+'</div><span class="metric">'+lengthLabel(rec.seconds)+'</span>'
      +'<div>'+badge(label,rec.state==='failed'?'error':rec.state==='queued'?'warn':'')+(speechLabel?badge(speechLabel,rec.speech==='words'?'good':''):'')+'</div>'+
      '<div class="marks" aria-label="Bookmarks">'+(marks||'<small>No bookmarks</small>')+'</div>'+
      (rec.playable?'<audio controls preload="none" src="'+escape(audio)+'" aria-label="Play '+escape(rec.recording_id)+'"></audio>':'<small>'+(rec.pruned?'Audio expired':'WAV pending')+'</small>')+
      '<div class="row-actions"><button data-transcript="'+escape(rec.recording_id)+'">Review</button><button '+(rec.pruned?'disabled ':'')+'data-rerun="'+escape(rec.recording_id)+'">Re-run speech filter</button><button class="danger" data-delete="'+escape(rec.recording_id)+'">Delete</button></div></article>';
  }
  return '<section class="panel list">'+header('All recordings','layers')+(rows||'<p class="empty">No recordings on this page.</p>')+
    '<div class="pager"><button id="prev-recordings" '+(page<=1?'disabled':'')+'>Previous</button><span>Page '+count(page)+'</span>'+
    '<button id="next-recordings" '+(!data.has_more?'disabled':'')+'>Next</button></div></section>';
}
function settings(device) {
  if (!device) return '<section class="panel"><p class="empty">A device must report or upload before settings can be queued.</p></section>';
  const d=device.desired, a=device.applied;
  const field = (name,label,control,display,hint='') => '<div class="field"><label for="'+name+'">'+label+'</label>'+control+'<small class="hint">Applied '+escape(a?display(a[name]):'unknown')+'</small>'+(hint?'<small class="hint">'+hint+'</small>':'')+'</div>';
  const numeric=(key,lo,hi,value=d[key])=>'<input type="number" id="'+key+'" name="'+key+'" min="'+lo+'" max="'+hi+'" value="'+value+'" required>';
  const dbm=n=>n/4+' dBm';
  const sameRevision=a?.revision===d.revision;
  const agrees=sameRevision && Object.keys(d).every(key=>d[key]===a[key]);
  const sync=d.revision===0?badge('Device defaults',a?'good':'warn'):
    agrees?badge('Applied · r'+d.revision,'good'):badge((sameRevision?'Device differs · r':'Pending report · r')+d.revision,'warn');
  return '<form id="settings-form" class="panel">'+header('Next-dock settings','settings',sync)+'<div class="fields">'
    +field('recording_enabled','Recording','<input type="checkbox" name="recording_enabled" id="recording_enabled" '+(d.recording_enabled?'checked':'')+'>',v=>v?'On':'Off')
    +field('tx_quarter_dbm','Wi-Fi TX power','<select id="tx_quarter_dbm" name="tx_quarter_dbm">'+tx.map(n=>'<option value="'+n+'" '+(n===d.tx_quarter_dbm?'selected':'')+'>'+dbm(n)+'</option>').join('')+'</select>',dbm,
      device.status?.tx_power_source==='bench_override'?'USB bench is currently using '+escape(dbm(device.status.effective_tx_quarter_dbm))+'.':'')
    +field('segment_seconds','Chunk length (seconds)',numeric('segment_seconds',15,300,d.revision?d.segment_seconds:''),v=>v+' s',
      d.revision?'':'Choose a length for the first saved revision. Production 1.3.0 defaults to 60 seconds.')
    +field('led_brightness','LED brightness (%)',numeric('led_brightness',0,100),v=>v?v+'%':'Off','0 turns the LED off, including fault indications.')
    +field('voice_sensitivity','Voice sensitivity',numeric('voice_sensitivity',0,100),String,'Higher values admit quieter speech. Applied per capture settings revision.')
    +'</div><div class="settings-foot"><button type="submit" class="primary">Queue settings</button><span class="hint">Applies after the device drains its upload queue.</span></div></form>';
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
  const device=selected, window=inboxWindow;
  try {
    await api('/api/inbox/'+encodeURIComponent(device)+'/'+encodeURIComponent(window)+'/'+encodeURIComponent(card.dataset.item),
      'PUT',{action,version:Number(card.dataset.version),...(text===undefined?{}:{text})});
    if(viewName()==='inbox'&&selected===device&&inboxWindow===window)await renderInbox();
    showNotice(action==='dismiss'?'Dismissed.':'Saved locally.');
  } catch(error) { showNotice(error.message,true); }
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
  timelineResize.disconnect();
  const view=viewName(), [title,context,description]=views[view];
  byId('heading').textContent=title;
  byId('page-context').textContent=context;
  byId('page-description').textContent=view==='home'?dates.format(new Date()):description;
  byId('search-area').hidden=view!=='search';
  for (const node of document.querySelectorAll('[data-nav]')) {
    if (node.dataset.nav===view) node.setAttribute('aria-current','page');
    else node.removeAttribute('aria-current');
  }
  const device=getDevice();
  renderWorker(strip?.worker ?? data.worker);
  content.setAttribute('aria-busy','false');
  content.innerHTML=view==='home'?home(device):view==='settings'?settings(device):view==='recordings'?recordings():'';
  if(view==='home'){renderStatus();renderDay();}
  if(view==='moments')renderMoments();
  if(view==='inbox')renderInbox();
  if(view==='recordings'){
    byId('prev-recordings').onclick=()=>{page--;refresh().catch(e=>showNotice(e.message,true));};
    byId('next-recordings').onclick=()=>{page++;refresh().catch(e=>showNotice(e.message,true));};
  }
  drawBattery();
}
async function perform(action, message) {
  try { await action(); await refresh(); showNotice(message); }
  catch (error) { if (/Retry file removal/.test(error.message)) await refresh(); showNotice(error.message,true); }
}
byId('refresh').onclick=async ()=>{
  try { await refresh(); showNotice('Updated.'); }
  catch (error) { showNotice(error.message,true); }
};
selector.onchange=()=>{selected=selector.value;page=1;momentsPage=1;inboxWindow=null;strip=null;byId('results').hidden=true;showNotice('');refresh().catch(e=>showNotice(e.message,true));};
window.addEventListener('hashchange',()=>{
  showNotice('');
  if(viewName()==='home' && page!==1){
    page=1;
    refresh().catch(e=>showNotice(e.message,true));
  } else render();
});
content.addEventListener('submit',event=>{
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
content.addEventListener('click', event=>{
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
  if (button.dataset.mark!==undefined) {
    const audio=button.closest('article').querySelector('audio');
    audio.currentTime=Number(button.dataset.mark);
    audio.play().catch(error=>showNotice(error.message,true));
  } else if (button.id==='worker-control') {
    const paused=!data.worker.paused;
    perform(()=>api('/api/worker','POST',{paused}),paused?'Worker paused. Any current job can finish.':'Worker resumed.');
  } else if (button.dataset.transcript) {
    let offset=Number(button.dataset.offset||0);
    if(button.parts?.length>1 && event.detail>0){
      const rect=button.getBoundingClientRect();
      const time=button.parts[0].start + Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)) *
                 (button.parts.at(-1).end-button.parts[0].start);
      offset=(button.parts.find(part=>time<part.end) || button.parts.at(-1)).offset;
    }
    openTranscript(button.dataset.transcript,offset,false,button.dataset.citation).catch(error=>showNotice(error.message,true));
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
});
const themeControl=byId('theme');
themeControl.value=window.wearableTheme.preference();
themeControl.onchange=()=>{window.wearableTheme.set(themeControl.value);drawBattery();};
window.wearableTheme.media.addEventListener('change',()=>drawBattery());

function summaryPanel() {
  const pending=data.pending_items===null?'<p class="hint">Open the local Hermes inbox to load pending items.</p>':
    data.pending_items.length?'<ul>'+data.pending_items.map(a=>'<li>'+escape(a.title)+'</li>').join('')+'</ul>':'<p class="hint">No pending Hermes items.</p>';
  return '<section class="panel summary-panel">'+header('Daily summary','transcript')+'<div id="day-summary"><p class="hint">Loading selected day…</p></div>'+
    '<div class="inbox-link"><a href="#inbox">Review inbox &rsaquo;</a></div>'+
    '<div class="inbox-link"><a href="http://127.0.0.1:9123/workbench?wearable=approvals">Pending action items &rsaquo;</a>'+pending+'</div></section>';
}
function reviewOverview(device) {
  if (!device) return '';
  const warnings=data.alerts.filter(a=>a.device===device.id).map(a=>badge(a.code,'warn')).join(' ');
  return '<div class="review-overview spacer"><section class="panel"><h2>Battery · last 24 h</h2><canvas id="battery-chart" width="480" height="110" aria-label="Undocked battery voltage in the last 24 hours. The line is broken across recording gaps."></canvas><p id="battery-range" class="hint"></p>'+warnings+'</section>'+
    '<section class="panel"><h2>Privacy</h2><form id="retention-form" class="review-row"><label for="retention-days">Keep audio (days)</label><input id="retention-days" name="days" type="number" min="0" max="3650" value="'+data.retention_days+'"><button>Save</button></form>'+
    '<p class="hint">0 disables expiry. Keep completed transcripts.</p><div class="review-row"><button class="danger" data-window="10">Delete last 10 min</button><button class="danger" data-window="60">Delete last hour</button></div></section></div>';
}
function drawBattery() {
  const canvas=byId('battery-chart');
  if (!canvas) return;
  const start=Date.now()/1000-86400, values=(data.battery||[]).filter(p=>p.time>=start);
  const ctx=canvas.getContext('2d'), w=canvas.width,h=canvas.height;
  ctx.clearRect(0,0,w,h);
  byId('battery-range').textContent=values.length?count(values.length)+' samples · latest '+(values.at(-1).mv/1000).toFixed(2)+' V':'No recorded battery samples in the last 24 hours.';
  if (!values.length) return;
  const low=Math.min(3300,...values.map(p=>p.mv)), high=Math.max(4200,...values.map(p=>p.mv));
  ctx.strokeStyle=getComputedStyle(canvas).getPropertyValue('--accent').trim();ctx.fillStyle=ctx.strokeStyle;ctx.lineWidth=3;
  const coords=p=>[9+(w-18)*Math.min(1,(p.time-start)/86400),h-9-(h-18)*(p.mv-low)/(high-low)];
  ctx.beginPath();values.forEach((p,i)=>{const [x,y]=coords(p);if(!i||p.time-values[i-1].time>900)ctx.moveTo(x,y);else ctx.lineTo(x,y);});ctx.stroke();
  values.forEach(p=>{ctx.beginPath();ctx.arc(...coords(p),2.5,0,Math.PI*2);ctx.fill();});
}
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
    (rec?.playable?'<audio controls preload="metadata" src="'+escape(keyPath(device,recording)+'/audio'+query)+'" aria-label="Transcript audio"></audio>':'<p class="empty">Audio unavailable. You can still read any saved transcript.</p>')+
    (markButtons?'<div class="transcript-marks"><h3>Jump to bookmark</h3><div class="marks">'+markButtons+'</div></div>':'')+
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
let displayedDay, timelineWidth;
const timelineResize=new ResizeObserver(([entry])=>{
  if(!entry || entry.target!==byId('day-content'))return;
  const width=entry.target.clientWidth;
  if(width!==timelineWidth){
    timelineWidth=width;
    renderTimeline(displayedDay);
  }
});
let selectedDay=localDay(new Date()), strip=null, statusRequest=0, dayRequest=0, fullScale=false;
const timelineLabels={'faster-whisper':'Transcribed',stub:'Stub transcript',queued:'Waiting',failed:'Needs attention'};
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
  if(ago<60) return 'Just now';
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
function home(device) {
  const recent=data.recordings.filter(r=>r.device_id===selected).slice(0,3);
  const rows=recent.map(rec=>'<button class="recent-row" data-transcript="'+escape(rec.recording_id)+'"><span class="recent-wave">'+icon('wave')+'</span><span class="recent-copy"><strong>'+escape(rec.recording_id)+'</strong><small>'+escape(stamp(rec.timestamp))+' · '+lengthLabel(rec.seconds)+'</small></span>'+icon('next')+'</button>').join('');
  return '<section class="today" id="today-metrics" aria-label="Today’s activity"><p class="hint">Loading today’s totals…</p></section>'+
    '<div class="home-feature"><section class="device-card panel"><div class="device-stage"><div class="device-caption"><span class="device-kicker">'+icon('device')+' Wearable device</span><h2>'+escape(device?.id??'Awaiting first dock')+'</h2><span class="badge bench-badge" id="bench-badge" hidden>Bench mode</span></div>'+
    '<div class="product-art" aria-hidden="true"><div class="unit-shadow"></div><div class="unit-body"><div class="unit-face"><i class="mic-port"></i><i class="status-led"></i></div><i class="unit-button"></i></div></div></div>'+
    '<div class="status-strip" id="status-strip" role="group" aria-label="Wearable status"></div></section>'+
    '<section class="recent-panel panel">'+header('Recent recordings','wave','<a class="text-link" href="#recordings">View all &rsaquo;</a>')+
    (rows||'<div class="recent-empty">'+icon('layers')+'<strong>No recordings yet</strong><p>Recordings appear here after the wearable syncs.</p></div>')+'</section></div>'+
    '<div class="notice-stack" id="status-notices" aria-live="polite"></div>'+
    '<div class="day-workspace"><section class="panel day-panel"><div class="panel-head"><div><div class="title">'+icon('layers')+'<h2>Day timeline</h2></div><p class="hint">Select a segment to open its transcript.</p></div><div class="toolbar"><label class="sr-only" for="day-picker">Recording day</label><button id="day-before" aria-label="Previous day">‹</button><input id="day-picker" type="date" value="'+escape(selectedDay)+'"><button id="day-after" aria-label="Next day">›</button><button id="axis-mode">'+(fullScale?'Active hours':'Full day')+'</button></div></div>'+
    '<div id="day-content"><p class="hint">Loading timeline…</p></div></section>'+summaryPanel()+'</div>'+overview(device);
}
async function pollStatus() {
  const current=++statusRequest, device=selected;
  try {
    const response=await api('/api/status'+(device?'?device='+encodeURIComponent(device):''));
    if(current!==statusRequest || device!==selected) return;
    const old=strip?strip.last_upload:getDevice()?.last_upload;
    const oldReview=strip?.review_version;
    strip=response;renderWorker(strip.worker);renderStatus();
    if(viewName()==='inbox'&&oldReview!==response.review_version&&
       !content.querySelector('.inbox-edit[open], .inbox-range[open]'))await renderInbox();
    if(old!==response.last_upload){
      for(const key of dayCache.keys()) if(key.startsWith(device+'/'))dayCache.delete(key);
      if(viewName()==='home'&&byId('day-picker'))await refresh();
    } else if(oldReview!==response.review_version){
      for(const key of dayCache.keys()) if(key.startsWith(device+'/'))dayCache.delete(key);
      if(viewName()==='home'&&byId('day-picker'))await renderDay();
    }
  } catch {
    if(current===statusRequest){
      const notices=byId('status-notices');
      if(notices) notices.innerHTML='<p class="alert">Status could not refresh. Use Refresh to try again.</p>';
    }
  }
}
function renderWorker(worker) {
  if(!worker)return;
  const label=({running:'Running',paused:'Paused',offline:'Offline'})[worker.state]??'Unknown';
  byId('worker-state').textContent=label;
  byId('rail-worker').dataset.state=worker.state;
  byId('rail-worker').title='Transcription worker · '+label;
}
function renderStatus() {
  const row=byId('status-strip'), alerts=byId('status-notices');
  if(!row) return;
  const d=getDevice(), s=strip?strip.device:d?.status, queue=s?.queue_count;
  byId('bench-badge').hidden=!s?.bench;
  const power=byId('effective-tx'), rejected=byId('rejected-count'), reset=byId('last-reset');
  reset.hidden=!s?.reset_reason;
  if(!reset.hidden) reset.textContent='Last reset '+s.reset_reason.replaceAll('_',' ').toLowerCase()+
    (s.reset_count==null?'':' · boot '+count(s.reset_count));
  power.hidden=s?.effective_tx_quarter_dbm==null;
  if(!power.hidden) power.textContent='Effective TX '+s.effective_tx_quarter_dbm/4+' dBm'+
    (s.tx_power_source==='bench_override'?' · USB bench override':' · device settings');
  rejected.hidden=s?.rejected_count==null && !s?.bad_seal_groups && s?.last_error!=='PC_PROTOCOL_OLD';
  if(!rejected.hidden) rejected.textContent=s?.last_error==='PC_PROTOCOL_OLD'?'Audio held on SD · Update PC intake to protocol 2':
    'Segments quarantined on SD: '+count(s.rejected_count)+(s.bad_seal_groups?' · Recording groups held for unreadable seals: '+count(s.bad_seal_groups):'')+
    (s.last_rejected_code?' · '+s.last_rejected_code:'');
  const charge=({charging:'Charging',done:'Full',fault:'Charge fault',not_docked:'Undocked'})[s?.charge_state] ||
    (s?.charging?'Charging':s?.docked===true?'Docked':s?.docked===false?'Undocked':'Awaiting report');
  const cell=(label,big,small,tone='')=>'<div class="status-cell '+tone+'"><span class="label">'+label+'</span><strong>'+big+'</strong><small>'+small+'</small></div>';
  row.innerHTML=cell('Battery',escape(s?.bench?'Bench (USB)':s?.battery_pct==null?'—':s.battery_pct+'%'),escape(s?.bench?'USB power':charge),
    charge==='Charge fault'?'fault':charge==='Charging'?'charging':s?.battery_pct!=null && s.battery_pct<=15?'low':'')+
    cell('Sync',escape(queue==null?'Unknown':queue===0?'Synced':count(queue)+' pending'),
         'Last upload '+relativeMarkup(strip?.last_upload??d?.last_upload))+
    cell('Last seen',relativeMarkup(strip?.seen_at??d?.seen_at),escape(s?'Last device report':d?.seen_at?'Last successful upload':'No device report yet'))+
    cell('PC storage used',escape(bytesLabel(strip?.storage_bytes)),'Wearable data');
  const worker=strip?.worker??data?.worker;
  const html=(!d?.status&&!strip?.device?
    '<p><strong>'+((strip?.seen_at??d?.seen_at)?'Awaiting first status report.':'Device never seen.')+
    '</strong> Dock the wearable to receive its first status report.</p>':'')+
    (strip?.intake_up===false?'<p class="alert"><strong>Intake service unavailable.</strong> New uploads are paused. Existing recordings are still available.</p>':'')+
    (worker&&!worker.online?'<p><strong>Worker stopped.</strong> Recordings can still sync. Start the worker to continue transcription.</p>':
      worker?.paused?'<p><strong>Worker paused.</strong> Resume it from Sync &amp; worker when ready.</p>':'');
  if(alerts.innerHTML!==html) alerts.innerHTML=html;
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
  const today=localDay(new Date());
  byId('day-before').onclick=()=>moveDay(-1);
  byId('day-after').onclick=()=>moveDay(1);
  byId('day-picker').onchange=event=>{if(event.target.value){selectedDay=event.target.value;renderDay();}};
  byId('axis-mode').onclick=()=>{fullScale=!fullScale;render();};
  try{
    const [day,aggregate]=await Promise.all([getDay(selectedDay),getDay(today)]);
    if(generation!==dayRequest||viewName()!=='home') return;
    const totals=aggregate?.totals??{seconds:0,bookmarks:0,transcribed:0,waiting:0,stub:0};
    const article=(glyph,name,value,foot)=>'<article><span class="metric-icon">'+icon(glyph)+'</span><span class="label">'+name+'</span><strong class="metric-value">'+value+'</strong><span class="metric-foot">'+foot+'</span></article>';
    const blocks=aggregate?.blocks??[];
    const recordings=new Set(blocks.map(block=>block.recording)).size;
    const marked=new Set(blocks.filter(block=>block.bookmarks.length).map(block=>block.recording)).size;
    const quantity=(value,noun)=>count(value)+' '+noun+(value===1?'':'s');
    byId('today-metrics').innerHTML=article('mic','Recorded today',lengthLabel(totals.seconds),quantity(blocks.length,'segment'))+
      article('bookmark','Bookmarks',count(totals.bookmarks),'Across '+quantity(marked,'recording'))+
      article('transcript','Transcripts done',count(totals.transcribed),'Of '+quantity(recordings,'recording'))+
      article('queue','Waiting in queue',count(totals.waiting),totals.stub?quantity(totals.stub,'stub transcript'):'Transcription worker');
    const summary=day?.summary??{people:[],topics:[]};
    const summaryMount=byId('day-summary');
    if(summaryMount)summaryMount.innerHTML='<dl><dt>Speakers</dt><dd>'+escape(summary.people.join(', ')||'No speaker labels')+
      '</dd><dt>Topics</dt><dd>'+escape(summary.topics.join(', ')||'No transcribed topics')+'</dd></dl>'+
      (summary.reviews?.length?'<h3>After-dock review</h3>'+summary.reviews.map(review=>
        '<section><p>'+escape(review.summary)+'</p>'+review.proposals.map(item=>
          '<details><summary>'+escape(({note:'Note',text:'Text draft',email:'Email draft',assignment:'Assignment plan'})[item.kind])+
          ' · '+escape(item.title)+'</summary><p class="review-draft">'+escape(item.detail)+'</p>'+
          item.sources.map(source=>'<button data-transcript="'+escape(review.recording)+'" data-offset="'+
            Number(source.start_s)+'">'+stampTime(source.start_s)+' · '+escape(source.speaker)+'</button> '+
            '<small>'+escape(source.text)+'</small><br>').join('')+'</details>').join('')+'</section>').join(''):'');
    displayedDay=day;
    timelineWidth=byId('day-content').clientWidth;
    renderTimeline(day);
    timelineResize.observe(byId('day-content'));
  }catch{
    if(generation===dayRequest&&byId('day-content')) {
      byId('day-content').innerHTML='<p class="empty">The timeline could not load. Try Refresh.</p>';
      byId('day-summary').textContent='Summary unavailable. Try Refresh.';
      byId('today-metrics').innerHTML='<p class="empty">Today’s totals are unavailable. Try Refresh.</p>';
    }
  }
}
function renderTimeline(day) {
  const mount=byId('day-content');
  if(!day?.blocks.length){mount.innerHTML='<p class="empty">No segments for this day. Choose another date or dock the wearable to sync recordings.</p>';return;}
  const earliest=day.blocks[0].start, latest=day.blocks.reduce((value,block)=>Math.max(value,block.end),0);
  const hour=3600, from=fullScale?day.start:Math.max(day.start,day.start+Math.floor((earliest-day.start)/hour)*hour);
  const to=fullScale?day.end:Math.min(day.end,day.start+Math.ceil((latest-day.start)/hour)*hour);
  const range=Math.max(hour,to-from);
  const positions=value=>100*(value-from)/range;
  mount.innerHTML='<div class="timeline-scroller"><div class="time-chart"><div class="time-axis"></div><div class="time-lanes" aria-label="Recording segments. Use left and right arrow keys to move between blocks." role="group"></div></div></div>'+
    '<div class="timeline-legend"><span><i class="segment-key"></i>Transcribed block</span><span><i class="waiting-key"></i>Transcript unfinished</span><span><i class="bookmark-key"></i>Bookmark</span><span>'+count(day.blocks.length)+' segments · '+escape(lengthLabel(day.totals.seconds))+'</span></div>';
  const graph=mount.querySelector('.time-chart'), axis=mount.querySelector('.time-axis'), lanes=mount.querySelector('.time-lanes');
  const grouped=[], tails=new Map();
  for(const part of day.blocks){
    const tail=tails.get(part.recording), prior=tail?.parts.at(-1);
    if(prior && part.seq===prior.seq+1 && Math.abs(part.start-prior.end)<=1){
      tail.end=Math.max(tail.end,part.end);tail.parts.push(part);tail.bookmarks.push(...part.bookmarks);
    }else{
      const block={...part,bookmarks:[...part.bookmarks],parts:[part]};
      grouped.push(block);tails.set(part.recording,block);
    }
  }
  graph.style.minWidth=Math.max(540,fullScale?960:0,grouped.length>180?Math.min(4200,grouped.length*10):0)+'px';
  const labelsStep=Math.max(range>18*hour?3:range>10*hour?2:1,Math.ceil((range/hour)*76/Math.max(axis.clientWidth,1)));
  const minPct=1000/Math.max(lanes.clientWidth,1);
  const ticks=document.createDocumentFragment(), children=document.createDocumentFragment(), laneEnd=[];
  for(let time=from;time<=to;time+=labelsStep*hour){
    const label=document.createElement('span');
    label.style.left=positions(time)+'%';
    label.className=time===from?'tick first':time===to?'tick last':'tick';
    label.textContent=clock(time);ticks.append(label);
  }
  for(const [index,block] of grouped.entries()){
    const left=Math.min(100-minPct,positions(block.start));
    const width=Math.max(minPct,positions(block.end)-left);
    let lane=laneEnd.findIndex(end=>end<=left+.001);
    if(lane<0) lane=laneEnd.length;
    laneEnd[lane]=left+width;
    const button=document.createElement('button');
    const state=timelineLabels[block.state]||'Waiting';
    button.className='time-block '+(block.state==='faster-whisper'?'completed':'awaiting');
    button.style.left=left+'%';
    button.style.width=width+'%';
    button.style.top=(14+lane*32)+'px';
    button.dataset.transcript=block.recording;
    button.dataset.offset=block.offset;
    button.parts=block.parts;
    button.tabIndex=index===0?0:-1;
    button.title=block.recording+' · '+(block.parts.length===1?'segment '+count(block.seq+1):count(block.parts.length)+' segments')+' · '+clock(block.start)+' · '+lengthLabel(block.end-block.start)+' · '+state+(block.uncertain?' · estimated time':'');
    button.setAttribute('aria-label',button.title+', '+count(block.bookmarks.length)+' bookmarks');
    for(const mark of block.bookmarks){
      const pin=document.createElement('span');
      pin.className='time-pin';pin.setAttribute('aria-hidden','true');
      pin.style.left=100*(mark-block.start)/(block.end-block.start)+'%';button.append(pin);
    }
    children.append(button);
  }
  axis.append(ticks);lanes.append(children);
  lanes.style.height=(34+laneEnd.length*32)+'px';
  lanes.onkeydown=event=>{
    const direction=event.key==='ArrowRight'?1:event.key==='ArrowLeft'?-1:0;
    if(!direction||!event.target.matches('.time-block'))return;
    const next=direction>0?event.target.nextElementSibling:event.target.previousElementSibling;
    if(next){event.preventDefault();event.target.tabIndex=-1;next.tabIndex=0;next.focus();}
  };
  lanes.addEventListener('focusin',event=>{
    if(event.target.matches('.time-block')&&event.target.tabIndex!==0){
      lanes.querySelector('.time-block[tabindex="0"]').tabIndex=-1;event.target.tabIndex=0;
    }
  });
}
window.addEventListener('hashchange',()=>{if(data)openEvidenceLink();});
refresh().then(openEvidenceLink).catch(()=>{
  content.setAttribute('aria-busy','false');
  content.innerHTML='<section class="panel"><h2>Dashboard unavailable</h2><p class="empty">The wearable data could not load. Check that the dashboard is running, then try Refresh.</p></section>';
});
setInterval(()=>{if(!document.hidden)pollStatus();},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)pollStatus();});
