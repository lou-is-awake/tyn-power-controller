// Synthetic chart renderer regression test.
// Run from tyn/: PYTHONDONTWRITEBYTECODE=1 python -c "from dashboard import dashboard_html; print(dashboard_html('a'*32).decode())" | node test_dashboard_chart_render.js
let html='';
process.stdin.setEncoding('utf8');
process.stdin.on('data',chunk=>html+=chunk);
process.stdin.on('end',()=>{
  const match=html.match(/<script>([\s\S]*)<\/script>/);
  if(!match)throw new Error('dashboard script missing');
  const script=match[1];new Function(script);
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
  process.stdout.write('PASS: no-grid partial bin, asynchronous missing stream, true zero, complete bin, current reserve anchor, and missing reserve.\n');
});
