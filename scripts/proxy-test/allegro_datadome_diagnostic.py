"""Run three visible Allegro crawlers with passive, secret-free DataDome diagnostics."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlparse, urlencode

ROOT = Path(__file__).resolve().parents[2]

OBSERVER = r"""(() => {
  let dragging=false, pending=[];
  const state=()=>{
    const body=document.body;
    const container=document.querySelector('.sliderContainer');
    const passed=document.querySelector('#analyticsCaptchaPassed');
    const text=body ? body.innerText : '';
    return {
      response_type:body ? body.getAttribute('data-dd-response-page') : null,
      hard_blocked:text.includes('You have been blocked'),
      slider_present:!!container,
      slider_completed_value:passed ? passed.getAttribute('data-analytics-captcha-passed') : null,
      slider_success:!!(container && container.classList.contains('slider-success')),
      slider_error:!!(container && container.classList.contains('slider-error')),
      image_count:document.querySelectorAll('canvas,img').length
    };
  };
  const send=(kind,extra={})=>{
    if(window.__allegroDiag) window.__allegroDiag({kind,at:performance.now(),...extra}).catch(()=>{});
  };
  let previous='';
  const check=()=>{const s=state(),encoded=JSON.stringify(s);if(encoded!==previous){previous=encoded;send('state',{state:s});}};
  addEventListener('DOMContentLoaded',()=>{
    check();new MutationObserver(check).observe(document.documentElement,
      {attributes:true,childList:true,subtree:true,attributeFilter:['class','data-dd-response-page','data-analytics-captcha-passed']});
  });
  addEventListener('sliderLoaded',()=>send('slider_loaded'));
  const targetName=e=>e.target && e.target.tagName ? e.target.tagName.toLowerCase()+(e.target.id ? '#'+e.target.id : '') : null;
  const meta=e=>({trusted:e.isTrusted,button:e.button,buttons:e.buttons,target:targetName(e),
    x:e.clientX,y:e.clientY,screenX:e.screenX,screenY:e.screenY,pointerType:e.pointerType||null});
  for(const type of ['pointerdown','pointerup','pointercancel','click']) {
    addEventListener(type,e=>send(type,meta(e)),true);
  }
  addEventListener('message',e=>{
    const data=e.data;
    // Observe message shape/origin only; never capture cookie/token values.
    send('frame_message',{origin:e.origin,data_type:typeof data,
      keys:data && typeof data==='object' ? Object.keys(data).slice(0,15) : []});
  },true);
  addEventListener('beforeunload',()=>send('beforeunload'));
  addEventListener('pagehide',()=>send('pagehide'));
  addEventListener('mousedown',e=>{dragging=true;pending=[];send('mouse_down',meta(e));},true);
  addEventListener('mousemove',e=>{if(dragging && pending.length<1000)pending.push({x:e.clientX,y:e.clientY,at:performance.now()});},true);
  addEventListener('mouseup',e=>{if(dragging)send('mouse_up',{...meta(e),points:pending});dragging=false;check();},true);
})();"""


def crawler_module():
    spec=importlib.util.spec_from_file_location('allegro_diagnostic_fetch',ROOT/'cmd/allegro-service/crawler/fetch.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def safe_url(url):
    parsed=urlparse(url)
    return (parsed.hostname or '')+parsed.path


def load_manual_trace(path):
    down = None
    for line in Path(path).read_text().splitlines():
        row = json.loads(line)
        if row.get('kind') != 'browser_event':
            continue
        event = row.get('event', {})
        if event.get('kind') == 'mouse_down' and down is None:
            down = event
        elif event.get('kind') == 'mouse_up' and down is not None:
            duration = event['at'] - down['at']
            dx = event['x'] - down['x']
            if duration <= 0 or duration > 60000 or dx <= 1:
                raise ValueError('Invalid manual drag recording')
            return {'down': down, 'up': event, 'points': event.get('points', []),
                    'duration_ms': duration, 'dx': dx}
    raise ValueError('No complete manual drag in recording')


def replay_pointer_trace(page, trace, start_x, start_y, distance_x):
    """Replay observed relative coordinates and times; browser humanize must be off."""
    down, up = trace['down'], trace['up']
    scale_x = distance_x / trace['dx']
    page.mouse.move(start_x, start_y)
    started = time.perf_counter()
    page.mouse.down()
    try:
        previous_at = down['at']
        for point in trace['points']:
            if not down['at'] <= point['at'] <= up['at'] or point['at'] < previous_at:
                raise ValueError('Manual trace timestamps are invalid')
            previous_at = point['at']
            delay = point['at'] - down['at'] - (time.perf_counter()-started)*1000
            if delay > 0:
                page.wait_for_timeout(delay)
            page.mouse.move(start_x+(point['x']-down['x'])*scale_x,
                            start_y+point['y']-down['y'])
        delay = trace['duration_ms'] - (time.perf_counter()-started)*1000
        if delay > 0:
            page.wait_for_timeout(delay)
        page.mouse.move(start_x+distance_x, start_y+up['y']-down['y'])
    finally:
        page.mouse.up()
    return (time.perf_counter()-started)*1000


def worker(slot, directory, keyword, manual=False, replay_path=None):
    config=json.loads(sys.stdin.readline())
    module=crawler_module()
    sessions=[];events=[];identity={};egress={};drag_count=0
    log=directory/f'browser-{slot}.jsonl'
    def emit(kind,**data):
        event={'elapsed_ms':round((time.monotonic()-started)*1000),'kind':kind,**data}
        events.append(event)
        with log.open('a') as stream:stream.write(json.dumps(event,ensure_ascii=False)+'\n')
    started=time.monotonic()
    def signal_stop(signum,frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,signal_stop)
    original_browser=module.Camoufox
    original_drag=module.drag_slider
    trace=load_manual_trace(replay_path) if replay_path else None
    def bind(source,payload):
        emit('browser_event',frame=safe_url(source['frame'].url),event=payload)
    def instrument(page):
        page.expose_binding('__allegroDiag',bind)
        page.add_init_script(OBSERVER)
        page.on('request',lambda request:emit('request_start',request_id=id(request._impl_obj),
                url=safe_url(request.url),resource=request.resource_type,navigation=request.is_navigation_request())
                if request.resource_type in ('document','xhr','fetch') else None)
        page.on('response',lambda response:emit('http',request_id=id(response.request._impl_obj),
                url=safe_url(response.url),status=response.status,resource=response.request.resource_type)
                if response.request.resource_type in ('document','xhr','fetch') else None)
        page.on('requestfailed',lambda request:emit('request_failed',request_id=id(request._impl_obj),
                url=safe_url(request.url),resource=request.resource_type,failure=request.failure))
        page.on('framenavigated',lambda frame:emit('frame_navigated',url=safe_url(frame.url),main_frame=frame==page.main_frame))
        return page
    @contextmanager
    def retained(**kwargs):
        manager=original_browser(**kwargs);browser=manager.__enter__();sessions.append((manager,browser))
        probe=browser.new_page()
        identity.update(probe.evaluate('() => ({timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,language:navigator.language,platform:navigator.platform})'))
        try:
            probe.goto('https://api.ipify.org?format=json',wait_until='domcontentloaded',timeout=15000)
            egress['ip']=json.loads(probe.locator('body').inner_text())['ip']
            egress['matches_proxy_host']=egress['ip']==urlparse(config['url']).hostname
        except Exception as exc:egress['error_type']=type(exc).__name__
        probe.close()
        emit('browser_open',proxy=config['label'],identity=identity,egress=egress)
        if config.get('require_new_ip'):
            if not egress.get('ip'):
                raise RuntimeError('Could not verify fresh proxy egress IP')
            if egress['ip'] in config.get('avoid_ips', []):
                raise RuntimeError('Proxy egress IP was already used')
        new_page=browser.new_page
        browser.new_page=lambda *args,**kw:instrument(new_page(*args,**kw))
        yield browser
    def observed_drag(**kwargs):
        nonlocal drag_count
        drag_count+=1
        page=kwargs['page']
        emit('drag_start',start_x=kwargs['start_x'],start_y=kwargs['start_y'],
             distance_x=kwargs['distance_x'],distance_y=kwargs.get('distance_y',0))
        try:page.screenshot(path=str(directory/f'browser-{slot}-drag-{drag_count}-before.png'))
        except Exception:pass
        if trace:
            emit('manual_trace_replay',recorded_duration_ms=trace['duration_ms'],
                 recorded_moves=len(trace['points']),recorded_dx=trace['dx'],
                 recorded_dy=trace['up']['y']-trace['down']['y'])
            elapsed=replay_pointer_trace(page,trace,kwargs['start_x'],kwargs['start_y'],kwargs['distance_x'])
        else:
            elapsed=original_drag(**kwargs)
        emit('drag_end',duration_ms=round(elapsed))
        return elapsed
    module.Camoufox=retained;module.drag_slider=observed_drag
    summary={'slot':slot,'proxy':config['label'],'identity':identity,'egress':egress,'manual':manual,'replay':bool(trace)}
    try:
        options={'headless':False,'os':module.host_os_name(),
                 'humanize':False if trace else True,'proxy':module.build_proxy(config['url']),'geoip':True}
        url='https://allegro.pl/listing?'+urlencode({'string':keyword})
        if manual:
            with module.Camoufox(**options) as browser:
                page=browser.new_page()
                try:
                    page.goto(url,wait_until='domcontentloaded',timeout=60000)
                except Exception as exc:
                    emit('manual_navigation_warning',error_type=type(exc).__name__)
                emit('manual_ready',note='User controls browser; no automatic mouse actions or CAPTCHA solver')
                (directory/'manual-ready.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
                print('MANUAL_BROWSER_READY: interact directly; diagnostics are recording.',flush=True)
                while browser.is_connected() and not (directory/'finish-manual').exists():
                    try:page.wait_for_timeout(1000)
                    except Exception:break
                try:
                    summary['final_url']=safe_url(page.url)
                    summary['title']=page.title()
                except Exception:pass
        else:
            args=SimpleNamespace(pages=1,max_items=3,with_comments=True,max_comment_products=1,max_comments=3,comment_budget_seconds=45)
            offers,size,blocked=module.crawl_once(options,url,args,module.YOLO26CaptchaDetector())
            summary.update(products=len(offers),comments=sum(len(x.get('comments',[])) for x in offers),blocked=blocked,html_bytes=size)
    except KeyboardInterrupt:summary['stopped']=True
    except Exception as exc:summary['error_type']=type(exc).__name__
    finally:
        summary['drag_attempts']=drag_count
        for _,browser in sessions:
            for context in browser.contexts:
                for page in context.pages:
                    try:page.screenshot(path=str(directory/f'browser-{slot}-final.png'))
                    except Exception:pass
        summary['events_file']=str(log)
        (directory/f'browser-{slot}-summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2))
        print(json.dumps(summary,ensure_ascii=False),flush=True)
        print('Browser remains open. Close its window when finished.',flush=True)
        try:
            while any(browser.is_connected() for _,browser in sessions):
                for _,browser in sessions:
                    try:
                        if browser.contexts and browser.contexts[0].pages:browser.contexts[0].pages[0].wait_for_timeout(1000)
                        else:time.sleep(1)
                    except Exception:pass
        finally:
            for manager,_ in reversed(sessions):
                try:manager.__exit__(None,None,None)
                except Exception:pass


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keyword',default='laptop')
    parser.add_argument('--output-dir',type=Path)
    parser.add_argument('--count',type=int,choices=(1,2,3),default=3)
    parser.add_argument('--fresh-proxy',action='store_true',help='Choose an IP not used in recent diagnostic runs')
    parser.add_argument('--manual',action='store_true',help='Only navigate and record; user operates the browser')
    parser.add_argument('--replay',type=Path,help='Replay the first recorded manual drag from a diagnostic JSONL file')
    parser.add_argument('--worker',type=int,help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    if args.manual and args.replay:
        parser.error('--manual and --replay cannot be used together')
    if args.replay:
        load_manual_trace(args.replay)
    if args.worker:return worker(args.worker,args.output_dir,args.keyword,args.manual,args.replay)
    from dotenv import dotenv_values
    key=os.getenv('WEBSHARE_API_KEY') or dotenv_values(ROOT/'.env').get('WEBSHARE_API_KEY')
    if not key:parser.error('WEBSHARE_API_KEY is missing')
    module=crawler_module();unique={}
    for proxy in module.fetch_webshare_proxies(key):
        parsed=urlparse(proxy);unique.setdefault(f'{parsed.hostname}:{parsed.port}',proxy)
    preferred=[]
    for slot in range(1,4):
        file=Path(f'/tmp/allegro-full-{slot}-status.json')
        if file.exists():preferred.append(json.loads(file.read_text())['proxy'])
    avoid_ips={urlparse('http://'+label).hostname for label in preferred}
    for path in Path('/tmp').glob('allegro-datadome*/browser-*-summary.json'):
        try:
            previous=json.loads(path.read_text())
            if previous.get('egress',{}).get('ip'):
                avoid_ips.add(previous['egress']['ip'])
        except (OSError,ValueError):
            pass
    history_path=Path('/tmp/allegro-proxy-history.json')
    if history_path.exists():
        try:avoid_ips.update(json.loads(history_path.read_text()))
        except (OSError,ValueError):pass
    if args.fresh_proxy:
        candidates=[(label,url) for label,url in unique.items()
                    if urlparse(url).hostname not in avoid_ips]
        if len(candidates)<args.count:parser.error('Not enough unused proxy IPs available')
        selected=random.sample(candidates,args.count)
    else:
        if len(unique)<args.count:parser.error('Not enough distinct proxies')
        selected=([(p,unique[p]) for p in preferred] if len(set(preferred))==3 and all(p in unique for p in preferred)
                  else random.sample(list(unique.items()),args.count))[:args.count]
    history_path.write_text(json.dumps(sorted(avoid_ips | {urlparse(url).hostname for _,url in selected})))
    directory=(args.output_dir or Path('/tmp')/('allegro-datadome-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S'))).resolve()
    directory.mkdir(parents=True,exist_ok=True)
    print('REPORT_DIRECTORY',directory,flush=True)
    children=[]
    try:
        for slot,(label,proxy) in enumerate(selected,1):
            stream=(directory/f'browser-{slot}.log').open('w')
            proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'--worker',str(slot),
                '--output-dir',str(directory),'--keyword',args.keyword]+(['--manual'] if args.manual else [])+(['--replay',str(args.replay.resolve())] if args.replay else []),stdin=subprocess.PIPE,
                stdout=stream,stderr=subprocess.STDOUT,text=True,env={**os.environ,'DISPLAY':os.getenv('DISPLAY',':0')})
            proc.stdin.write(json.dumps({'label':label,'url':proxy,'require_new_ip':args.fresh_proxy,'avoid_ips':sorted(avoid_ips)})+'\n');proc.stdin.close()
            children.append((proc,stream));print('STARTED',slot,label,flush=True)
        while any(proc.poll() is None for proc,_ in children):time.sleep(1)
    finally:
        for proc,stream in children:
            if proc.poll() is None:proc.terminate()
            stream.close()


if __name__=='__main__':main()
