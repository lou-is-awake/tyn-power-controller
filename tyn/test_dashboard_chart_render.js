// Synthetic chart renderer regression test.
// Run from tyn/: PYTHONDONTWRITEBYTECODE=1 python -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
let html='';
process.stdin.setEncoding('utf8');
process.stdin.on('data',chunk=>html+=chunk);
process.stdin.on('end',()=>{
  const match=html.match(/<script>([\s\S]*)<\/script>/);
  if(!match)throw new Error('dashboard script missing');
  const script=match[1];new Function(script);
  const timeSource=script.slice(script.indexOf('function sydneyTime'),script.indexOf('function period('));
  const local=new Function(timeSource+';return {sydneyTime,displayText}')();
  const summer='2027-01-02T00:00:00Z',winter='2027-07-02T00:00:00+00:00';
  if(!local.sydneyTime(summer).includes('11:00:00')||!local.sydneyTime(winter).includes('10:00:00')||
     local.displayText('Stored '+summer)!=='Stored '+local.sydneyTime(summer)||
     /AEDT|AEST|UTC/.test(local.sydneyTime(summer)))throw new Error('timestamps not rendered in local time');
  const source=script.slice(script.indexOf('function chart('),script.indexOf('function fmtPrice('));
  const nodes={};
  global.document={getElementById(id){return nodes[id]||(nodes[id]={clientWidth:960,style:{},setAttribute(){},innerHTML:''})}};
  global.window={matchMedia(){return {matches:false}}};
  global.esc=x=>String(x??'—').replace(/[&<>"']/g,'');
  new Function(source+';globalThis.renderChart=chart')();
  const now=1800000000,at=now-60;
  const render=(history,reserve=[],currentReserve=null)=>{
    renderChart(history,[{start_epoch:now,end_epoch:now+300,pv_kw:2,load_kw:2,
      ess_kw:0,grid_kw:0,va_grid_kw:0,soc_percent:57,import_aud_kwh:.24,export_aud_kwh:.07}],
      now,reserve,58,currentReserve);
    return [nodes['chart-balance'].innerHTML,nodes['chart-market'].innerHTML];
  };
  const reservePath=svg=>(svg.match(/<path d="([^"]+)" fill="none" stroke="#f2c35f"/)||[])[1]||'';
  const partial={pv:[{at_epoch:at,pv_kw:2}],load:[{at_epoch:at,load_kw:2}],
    ess:[{at_epoch:at,ess_kw:1}],grid:[],soc:[{at_epoch:at,soc_percent:58}],prices:[]};
  let [balance,market]=render(partial);
  if(!balance.includes('data-balance-incomplete="true"')||
     !balance.includes('fill="#e68432"')||!balance.includes('fill="#47b99a"')||
     balance.includes('fill="#b699e9"'))throw new Error('no-grid partial streams were lost or fabricated');
  const asyncHistory={pv:[{at_epoch:at,pv_kw:2}],load:[{at_epoch:at,load_kw:2}],
    ess:[{at_epoch:at+20,ess_kw:-.3}],
    grid:[{at_epoch:at+40,start_epoch:at+10,end_epoch:at+70,grid_kw:0}],soc:[],prices:[]};
  [balance]=render(asyncHistory);
  if((balance.match(/data-balance-incomplete="true"/g)||[]).length!==2)
    throw new Error('asynchronous samples were not rendered as separately incomplete bins');
  const full={pv:[{at_epoch:at,pv_kw:2}],load:[{at_epoch:at,load_kw:2}],
    ess:[{at_epoch:at,ess_kw:1}],
    grid:[{at_epoch:at,start_epoch:at-30,end_epoch:at+30,grid_kw:0}],soc:[{at_epoch:at,soc_percent:58}],prices:[]};
  [balance,market]=render(full,[{at_epoch:now+3600,reserve_percent:30}],22);
  if(balance.includes('data-balance-incomplete="true"')||
     !balance.includes('fill="#c5a4ec" fill-opacity=".16"')||
     !balance.includes('stroke="#c5a4ec"')||!reservePath(balance).startsWith('M220.8 ')||
     !market.includes('stroke-width="2.2"')||!market.includes('stroke="#9e7dcb"'))
    throw new Error('fully covered zero bin or current reserve anchor failed');
  [balance]=render(full,[{at_epoch:now+3600,reserve_percent:30}],null);
  if(reservePath(balance).startsWith('M220.8 '))throw new Error('missing current reserve was fabricated');
  const editSource=script.slice(script.indexOf('function editKey('),script.indexOf('function notice('));
  let controls=[];
  const all=()=>controls;
  const edit=new Function('all','editable','panel',`let edited=false;const editCache={},dirtyCache={};${editSource};return {rememberEdit,stashEdits,restoreEdits,clearEditCache,clearStagedEdit,rebaseSettingsEdits,invalidateStaleEdits,dirty:()=>edited,dirtyCache,cache:editCache}`)(all,()=>true,'settings');
  const control=(key,value,id='')=>({id,type:'number',tagName:'INPUT',value,checked:false,selectedIndex:0,getAttribute(name){return name===key[0]?key[1]:null}});
  const older={settings:{draft_token:'old'},ev:{stage_token:'e1'}},newer={settings:{draft_token:'new'},ev:{stage_token:'e1'}};
  controls=[control(['data-setting-key','spike_threshold'],'0.07'),control(['data-setting-key','negative_import_threshold'],'-0.03'),control(['data-setting-key','ac_cutoff_minutes'],'')];
  edit.rememberEdit('settings',controls[1],older);edit.rememberEdit('settings',controls[2],older);
  controls=[control(['data-setting-key','ac_cutoff_minutes'],'07:30'),control(['data-setting-key','spike_threshold'],'0.08'),control(['data-setting-key','negative_import_threshold'],'-0.02')];
  edit.clearStagedEdit('settings_stage',{}, {key:'spike_threshold'});edit.rebaseSettingsEdits('old','new');edit.invalidateStaleEdits(newer);edit.restoreEdits('settings');
  if(controls[0].value!==''||controls[2].value!=='-0.03'||controls[1].value!=='0.08'||!edit.dirty())throw new Error('explicit edits, canonical stage and unedited control failed');
  edit.clearStagedEdit('settings_stage',{}, {key:'ac_cutoff_minutes'});
  controls=[control(['data-setting-key','negative_import_threshold'],'-0.02'),control(['data-setting-key','ac_cutoff_minutes'],'07:30')];edit.restoreEdits('settings');
  if(controls[1].value!=='07:30'||controls[0].value!=='-0.03')throw new Error('canonical blank and unrelated edit failed');
  if(!edit.invalidateStaleEdits({settings:{draft_token:'other-tab'},ev:{stage_token:'e1'}}))throw new Error('draft origin conflict not detected');
  controls=[control(['data-setting-key','negative_import_threshold'],'-0.01')];edit.restoreEdits('settings');if(edit.dirty()||controls[0].value!=='-0.01')throw new Error('stale edit restored');
  const select=(value,options)=>({...control(['data-key','start_iso'],value),tagName:'SELECT',options:options.map(value=>({value}))});
  controls=[select('2026-01-01T21:00:00+11:00',['2026-01-01T20:45:00+11:00','2026-01-01T21:00:00+11:00'])];edit.rememberEdit('plans',controls[0],newer);
  controls=[select('2026-01-01T21:15:00+11:00',['2026-01-01T21:00:00+11:00','2026-01-01T21:15:00+11:00'])];if(edit.restoreEdits('plans')||controls[0].value!=='2026-01-01T21:00:00+11:00')throw new Error('EV rolling options changed selection');
  controls=[select('2026-01-01T21:15:00+11:00',['2026-01-01T21:15:00+11:00'])];if(!edit.restoreEdits('plans')||controls[0].selectedIndex!==-1)throw new Error('elapsed EV start silently substituted');
  edit.clearEditCache('plans');
  const weeklySource=script.slice(script.indexOf('function weeklyEvEditor('),script.indexOf('function buildControls('));
  const weekly=new Function('esc','join','input',weeklySource+';return weeklyEvEditor')(x=>String(x??''),(...x)=>x.filter(Boolean).join(' · '),()=>'<input>');
  const rules=['mon','tue','wed','thu','fri','sat','sun'].map(day=>({day,enabled:day==='mon',start_local:'21:00',duration_hours:2}));
  const rendered=weekly(rules,rules,{status:'complete',occurrences_in_covered_horizon:2,issues:['DST gap'],overridden_occurrences:['2027-01-04 21:00: superseded by one-off']});
  if(!rendered.includes('2 covered recurring occurrences')||!rendered.includes('DST gap')||!rendered.includes('2027-01-04 21:00: superseded by one-off')||!rendered.includes('TUE Off'))throw new Error('weekly schedule actual contract not rendered');
  const controlsSource=script.slice(script.indexOf('function buildControls('),script.indexOf('function buildSettings('));
  const controlsNodes={};const ce=id=>controlsNodes[id]||(controlsNodes[id]={innerHTML:'',textContent:''});
  const renderControls=new Function('el','txt','row','join','count','pending','observed','human','time','button','all',controlsSource+';return buildControls')(ce,(id,v)=>ce(id).textContent=v,(label,v)=>`<div class="row">${label}: ${v}</div>`,(...x)=>x.filter(Boolean).join(' · '),Number.isFinite,()=>false,()=> 'Historical readback',String,String,()=>'<button></button>',()=>[]);
  renderControls({mode:'commissioning',controller:{arm_requested:false,release_complete:true},manual:{mode:'auto'},execution:{stage:'safe_verified'},settings:{active:{glide_enabled:true,reserve_blocks:[],sell_cutoff_percent:35,spike_threshold:.05,negative_import_threshold:0,curtailment_threshold:.03}},battery:{}});
  if(!controlsNodes['active-settings'].innerHTML.includes('<div class="row">Normal sell cutoff: 35%</div>')||!controlsNodes['active-settings'].innerHTML.includes('Curtailment threshold: $0.03/kWh')||controlsNodes['active-settings'].textContent||!controlsNodes['control-status'].textContent.includes('Observer only'))throw new Error('active controls readbacks or observer status rendered incorrectly');
  process.stdout.write('PASS: partial chart bins and zero, reserve anchor, stable-key edit restore, staged canonical values, and refresh discard.\n');
});
