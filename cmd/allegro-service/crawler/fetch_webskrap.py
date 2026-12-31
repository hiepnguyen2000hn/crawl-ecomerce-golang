#!/usr/bin/env python3
"""Allegro crawler using WebSkrap's unmodified solve_datadome implementation."""
from __future__ import annotations
import argparse
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import random
import shutil
import sys
import time
from urllib.parse import urlencode, urlparse

from dotenv import load_dotenv
from webskrap import ProxyConfig, SessionConfig, WebSkrapClient, WebSkrapError, ResourcePolicy
from webskrap.challenges import record_documents, settle, raise_for_challenge, response_headers, response_status

from allegro_dom import EXTRACT_JS, COMMENTS_JS, build_page_url, comment_targets, select_top_comments
from allegro_proxy import build_proxy, fetch_webshare_proxies, load_proxies

ROOT = Path(__file__).resolve().parents[3]
EXIT_OK, EXIT_CHALLENGED, EXIT_EMPTY, EXIT_USAGE = 0, 2, 3, 4


def choose_proxy(args):
    if args.proxy:
        pool = [args.proxy]
    elif args.proxy_file:
        pool = load_proxies(args.proxy_file)
        if not pool:
            raise ValueError('Configured proxy file is empty or unreadable')
    elif args.proxy_api_key:
        pool = fetch_webshare_proxies(args.proxy_api_key)
        if not pool:
            raise ValueError('Configured Webshare pool unavailable; stopping')
    else:
        if args.fresh_proxy:
            raise ValueError('--fresh-proxy requires a proxy source')
        return None
    history_file = Path('/tmp/allegro-proxy-history.json')
    used = set(json.loads(history_file.read_text())) if history_file.exists() else set()
    if args.fresh_proxy:
        for path in Path('/tmp').glob('allegro-datadome*/browser-*-summary.json'):
            with suppress(OSError, ValueError):
                ip = json.loads(path.read_text()).get('egress', {}).get('ip')
                if ip:
                    used.add(ip)
        pool = [p for p in pool if urlparse(p if '://' in p else 'http://'+p).hostname not in used]
        if not pool:
            raise ValueError('No unused proxy IP available')
    proxy = random.choice(pool)
    used.add(urlparse(proxy if '://' in proxy else 'http://'+proxy).hostname)
    history_file.write_text(json.dumps(sorted(used)))
    return proxy


def session_config(args, proxy):
    return SessionConfig(
        headless=not args.headed,
        channel=args.channel,
        proxy=ProxyConfig(**build_proxy(proxy)) if proxy else None,
        geoip=bool(proxy),
        solve_datadome=True,
        resource_policy=ResourcePolicy.ALL,
        user_data_dir=Path(args.profile).expanduser().resolve() if args.profile else None,
        navigation_timeout_ms=args.timeout_seconds*1000,
    )


async def navigate(page, url, config, diagnostic):
    """Use the same event/settle sequence as WebSkrapSession.fetch, retaining the page."""
    recorder = record_documents(page)
    try:
        deadline = time.monotonic()+config.navigation_timeout_ms/1000
        response = await page.goto(url, wait_until='domcontentloaded', timeout_s=config.navigation_timeout_ms/1000)
        response = await settle(page, recorder, response, wait_until='domcontentloaded',
                                deadline=deadline, solve_datadome=True)
        status = response_status(response)
        await raise_for_challenge(page, response_headers(response), status,
                                  deadline=deadline, solving={'solve_datadome': True})
        return status
    finally:
        for method, params in recorder.events:
            if method == 'Network.responseReceived' and params.get('type') == 'Document':
                response = params.get('response', {})
                parsed = urlparse(response.get('url', ''))
                diagnostic['documents'].append({'host': parsed.hostname, 'path': parsed.path,
                                                'status': response.get('status')})
        recorder.stop()


async def render_scroll(page, count):
    for _ in range(count):
        await page.evaluate('() => window.scrollBy(0, Math.max(1,innerHeight*0.9))')
        await asyncio.sleep(0.35)


async def product_comments(page, session, url, args, config, diagnostic):
    await navigate(page, url, config, diagnostic)
    await session.decline_cookies(page)
    await render_scroll(page, 14)
    raw = []
    for _ in range(3):
        raw = await page.evaluate(COMMENTS_JS)
        if len(raw) >= args.max_comments:
            break
        marked = await page.evaluate(r'''() => {
          document.querySelectorAll('[data-allegro-more-reviews]').forEach(e=>e.removeAttribute('data-allegro-more-reviews'));
          const button=Array.from(document.querySelectorAll('button,a')).find(e=>
            /Pokaż więcej|Pokaż kolejne|więcej opinii|wszystkie opinie/i.test(e.innerText||'') && e.getBoundingClientRect().width>0);
          if(!button)return false;button.setAttribute('data-allegro-more-reviews','1');return true;
        }''')
        if not marked:
            break
        await session.human_click(page, '[data-allegro-more-reviews="1"]')
        await asyncio.sleep(0.5)
    return select_top_comments(raw, args.max_comments)


async def run(args):
    proxy = choose_proxy(args)
    config = session_config(args, proxy)
    diagnostic = {'backend':'webskrap','version':'4.7.0','solve_datadome':True,
                  'proxy_host':urlparse(proxy if proxy and '://' in proxy else 'http://'+proxy).hostname if proxy else None,
                  'documents':[],'products':0,'comments':0}
    code=EXIT_EMPTY; offers=[]; page=None; session=None; last_bytes=0
    url=args.url or 'https://allegro.pl/listing?'+urlencode({'string':args.keyword})
    async with WebSkrapClient(default_config=config) as client:
        try:
            session = await client.session('allegro')
            page = await session.new_page()
            diagnostic['identity']=await page.evaluate('() => ({timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,language:navigator.language,platform:navigator.platform})')
            if args.diagnostics_dir:
                try:
                    await page.goto('https://api.ipify.org?format=json',wait_until='domcontentloaded',timeout_s=15)
                    ip=await page.evaluate('() => JSON.parse(document.body.innerText).ip')
                    diagnostic['egress_ip']=ip
                    diagnostic['egress_matches_proxy_host']=ip==diagnostic['proxy_host']
                    if args.fresh_proxy and ip!=diagnostic['proxy_host']:
                        raise ValueError('Fresh proxy exit could not be matched to selected IP')
                except ValueError:
                    raise
                except Exception as exc:
                    diagnostic['ip_check_error']=type(exc).__name__
                    if args.fresh_proxy:
                        raise ValueError('Could not verify fresh proxy egress IP') from None
            print(json.dumps({k:v for k,v in diagnostic.items() if k not in ('documents',)},ensure_ascii=False),file=sys.stderr,flush=True)
            for page_no in range(1,args.pages+1):
                diagnostic['status']=await navigate(page,build_page_url(url,page_no),config,diagnostic)
                if not diagnostic['status'] or diagnostic['status']>=400:
                    break
                await session.decline_cookies(page)
                await render_scroll(page,6)
                html=await page.evaluate('() => document.documentElement.outerHTML')
                last_bytes=len(html.encode('utf-8'))
                rows=await page.evaluate(EXTRACT_JS)
                for row in rows:row['page']=page_no
                offers.extend(rows)
                if args.max_items>0 and len(offers)>=args.max_items:
                    offers=offers[:args.max_items];break
            if args.with_comments and offers:
                for row in offers:row['comments']=[]
                started=time.monotonic()
                for row in comment_targets(offers,args.max_comment_products):
                    remaining=args.comment_budget_seconds-(time.monotonic()-started)
                    if remaining<=0:break
                    try:
                        row['comments']=await asyncio.wait_for(product_comments(page,session,row['url'],args,config,diagnostic),remaining)
                    except (WebSkrapError,TimeoutError) as exc:
                        print('Comment phase stopped: '+type(exc).__name__,file=sys.stderr);break
            code=EXIT_OK if offers else EXIT_EMPTY
        except WebSkrapError as exc:
            diagnostic['error_code']=exc.code.value
            diagnostic['error_type']=type(exc).__name__
            print('WebSkrap stopped: '+exc.code.value,file=sys.stderr,flush=True)
            code=EXIT_CHALLENGED if exc.code.value=='blocked' else 1
        except Exception as exc:
            diagnostic['error_type']=type(exc).__name__
            print('WebSkrap adapter error: '+type(exc).__name__,file=sys.stderr,flush=True)
            code=1
        finally:
            diagnostic.update(products=len(offers),comments=sum(len(x.get('comments',[])) for x in offers),exit_code=code)
            if offers:
                print(json.dumps({'url':url,'bytes':last_bytes,'offers':offers},ensure_ascii=False),flush=True)
            if args.diagnostics_dir:
                directory=Path(args.diagnostics_dir);directory.mkdir(parents=True,exist_ok=True)
                if page:
                    with suppress(Exception):
                        (directory/'final.png').write_bytes(await page.screenshot())
                        diagnostic['final_title']=await page.evaluate('() => document.title')
                (directory/'summary.json').write_text(json.dumps(diagnostic,ensure_ascii=False,indent=2))
            print(json.dumps(diagnostic,ensure_ascii=False),file=sys.stderr,flush=True)
            if args.keep_open and args.headed and session:
                print('Browser remains open for inspection.',file=sys.stderr,flush=True)
                while not session.browser.connection.closed:
                    await asyncio.sleep(1)
    return code


def main(argv=None):
    load_dotenv(ROOT/'.env',override=False)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url',nargs='?')
    parser.add_argument('--keyword',default='')
    parser.add_argument('--pages',type=int,default=1)
    parser.add_argument('--max-items',type=int,default=0)
    parser.add_argument('--profile',default='')
    parser.add_argument('--proxy',default='')
    parser.add_argument('--proxy-file',default='')
    parser.add_argument('--proxy-api-key',default=os.getenv('WEBSHARE_API_KEY',''))
    parser.add_argument('--fresh-proxy',action='store_true')
    parser.add_argument('--headed',action='store_true')
    parser.add_argument('--keep-open',action='store_true')
    parser.add_argument('--channel',choices=['chrome','chromium','msedge'],default=os.getenv('ALLEGRO_BROWSER_CHANNEL') or ('chrome' if shutil.which('google-chrome') else None))
    parser.add_argument('--timeout-seconds',type=float,default=60)
    parser.add_argument('--with-comments',action='store_true')
    parser.add_argument('--max-comments',type=int,default=5)
    parser.add_argument('--max-comment-products',type=int,default=10)
    parser.add_argument('--comment-budget-seconds',type=float,default=150)
    parser.add_argument('--diagnostics-dir')
    args=parser.parse_args(argv)
    if not args.url and not args.keyword:parser.error('URL or --keyword is required')
    if args.pages<1 or args.max_items<0 or args.timeout_seconds<=0:parser.error('Invalid page/item/timeout options')
    try:return asyncio.run(run(args))
    except ValueError as exc:
        print('Invalid crawler/proxy configuration: '+str(exc),file=sys.stderr);return EXIT_USAGE


if __name__=='__main__':raise SystemExit(main())
