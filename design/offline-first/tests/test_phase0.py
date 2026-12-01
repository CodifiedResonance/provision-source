import asyncio, json, time, base64, subprocess, sys
from playwright.async_api import async_playwright

ROOT = '/home/claude/provision-source'
SB = 'https://qaaskvbhssonbktdjdki.supabase.co'
REF = 'qaaskvbhssonbktdjdki'
USER = '11111111-1111-4111-8111-111111111111'
SRC = '22222222-2222-4222-8222-222222222222'
FOOD = '33333333-3333-4333-8333-333333333333'

def b64(d): return base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip('=')
exp = int(time.time()) + 3600
jwt = b64({'alg': 'HS256', 'typ': 'JWT'}) + '.' + b64({'sub': USER, 'role': 'authenticated', 'exp': exp, 'aud': 'authenticated', 'email': 't@example.com'}) + '.sig'
SESSION = {'access_token': jwt, 'refresh_token': 'r', 'expires_at': exp, 'expires_in': 3600, 'token_type': 'bearer',
           'user': {'id': USER, 'email': 't@example.com', 'aud': 'authenticated', 'role': 'authenticated'}}
FOODS = [{'id': FOOD, 'slug': 'potatoes', 'common_name': 'Potatoes', 'category': 'vegetable', 'default_unit': 'kg', 'aliases': []}]
ITEM = {'id': 'potatoes-default', 'currentOfferId': 'o1', 'foodId': FOOD, 'foodSlug': 'potatoes', 'lotId': None, 'latestEventId': None,
        'name': 'Potatoes', 'family': 'produce', 'state': 'AVAILABLE', 'qty': '20', 'unit': 'kg', 'price': '£1.00', 'access': 'Collection',
        'freshness': 'today', 'surplus': False, 'evidence': 'Source declared', 'evidenceCount': 0, 'note': '', 'checked': False, 'changed': False, 'verified': 'Yesterday'}

uploads, evidence_rows = [], []
inserts, mode = [], {'insert': 'fail_network', 'net': True}

async def handle(route):
    req = route.request; url = req.url; m = req.method
    if not mode['net']: return await route.abort('internetdisconnected')
    j = lambda body, status=200: route.fulfill(status=status, content_type='application/json', body=json.dumps(body))
    if '/rest/v1/provision_event' in url and m == 'POST':
        body = json.loads(req.post_data); inserts.append(body)
        if mode['insert'] == 'fail_network': return await route.abort('internetdisconnected')
        if any(b['id'] == body['id'] for b in inserts[:-1] if b.get('_ok')):
            return await j({'code': '23505', 'message': 'duplicate key'}, 409)
        body['_ok'] = True
        return await j({}, 201)
    if '/storage/v1/object/provision-evidence/' in url and m == 'POST':
        uploads.append(url); return await j({'Key': url.split('/object/')[1]})
    if '/rest/v1/evidence' in url and m == 'POST':
        evidence_rows.append(json.loads(req.post_data)); return await j({}, 201)
    if '/rest/v1/source_member' in url: return await j([{'source_id': SRC, 'member_role': 'owner'}])
    if '/rest/v1/source_profiles' in url: return await j({'id': SRC, 'name': 'Test Stall', 'postcode': None, 'locality': 'Leeds'})
    if '/rest/v1/food' in url: return await j(FOODS)
    if '/rest/v1/current_offers' in url:
        return await j([] if 'limit=1' not in url else None)
    if '/rest/v1/provision_event' in url or '/rest/v1/evidence' in url or '/rest/v1/claim' in url: return await j([])
    if '/rest/v1/rpc/' in url: return await j({})
    if '/auth/v1/' in url: return await j(SESSION)
    return await route.abort()

async def main():
    srv = subprocess.Popen([sys.executable, '-m', 'http.server', '8765', '-d', ROOT], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    await asyncio.sleep(1)
    results = {}
    try:
        async with async_playwright() as p:
            b = await p.chromium.launch(executable_path='/usr/bin/google-chrome')
            ctx = await b.new_context()
            errors = []
            await ctx.route(SB + '/**', handle)
            await ctx.route('wss://**', lambda r: r.abort())
            pg = await ctx.new_page()
            pg.on('pageerror', lambda e: errors.append(str(e)))

            # A. Cold start, never signed in, no network to Supabase: login screen, no crash.
            await ctx.set_offline(False)
            await pg.goto('http://localhost:8765/index.html'); await pg.wait_for_timeout(1500)
            results['A_supabase_lib_loaded'] = await pg.evaluate('typeof window.supabase?.createClient')
            results['A_login_shown'] = await pg.evaluate("!document.getElementById('authGate').classList.contains('hidden')")

            await pg.evaluate("navigator.serviceWorker.ready.then(()=>true)")
            await pg.reload(); await pg.wait_for_timeout(1200)
            results['sw_controls_page'] = await pg.evaluate("!!navigator.serviceWorker.controller")
            # Seed: signed-in session, cached membership/foods, an item, and a stale day.
            await pg.evaluate(f"""() => {{
              localStorage.setItem('sb-{REF}-auth-token', JSON.stringify({json.dumps(SESSION)}));
              localStorage.setItem('provision-source-cache-v1', JSON.stringify({{userId:'{USER}',sourceId:'{SRC}',role:'owner',foods:{json.dumps(FOODS)}}}));
              localStorage.setItem('provision-source-live-v1', JSON.stringify({{source:{{name:'Test Stall',location:'Leeds'}},items:[{json.dumps(ITEM)}],events:[],pending:[],dayKey:'2026-11-30',lastPublished:'Yesterday'}}));
            }}""")

            # B. Open with NO signal: app opens from the phone, trader confirms an item.
            await ctx.set_offline(True); mode['net'] = False
            t0=time.time(); await pg.reload()
            await pg.wait_for_function("document.getElementById('authGate').classList.contains('hidden')", timeout=15000)
            results['B_ms_until_app_shown'] = int((time.time()-t0)*1000)
            await pg.screenshot(path='/home/claude/phase0-offline.png')
            results['B_title'] = await pg.title()
            results['B_opens_offline'] = await pg.evaluate("document.getElementById('authGate').classList.contains('hidden')")
            results['B_status'] = await pg.text_content('#networkStatus')
            tap_time = await pg.evaluate("new Date().toISOString()")
            await pg.click('[data-same="potatoes-default"]'); await pg.wait_for_timeout(300)
            saved = await pg.evaluate("JSON.parse(localStorage.getItem('provision-source-live-v1')).pending")
            results['B_pending_saved'] = len(saved)
            results['B_has_phone_id_and_tap_time'] = bool(saved and saved[0].get('eventId') and saved[0].get('assertedAt'))
            results['B_queued_offline_flag'] = saved[0].get('queuedOffline')
            results['B_publish_copy'] = await pg.text_content('#publishHint')

            # C. Overnight: day rolls over, unsent change must survive a reload.
            await pg.evaluate("""() => { const d=JSON.parse(localStorage.getItem('provision-source-live-v1')); d.dayKey='2026-11-29'; localStorage.setItem('provision-source-live-v1', JSON.stringify(d)); }""")
            await pg.reload(); await pg.wait_for_timeout(1200)
            results['C_survives_day_change'] = len(await pg.evaluate("JSON.parse(localStorage.getItem('provision-source-live-v1')).pending"))

            # D. Signal returns but the server is unreachable: nothing lost, nothing duplicated.
            await ctx.set_offline(False); mode['net'] = True
            await pg.evaluate("dispatchEvent(new Event('online'))"); await pg.wait_for_timeout(2500)
            results['D_still_pending_after_failed_send'] = len(await pg.evaluate("JSON.parse(localStorage.getItem('provision-source-live-v1')).pending"))

            # E. Server back: automatic send, phone ID + tap time used, retry of same ID is harmless.
            mode['insert'] = 'ok'
            await pg.evaluate("dispatchEvent(new Event('online'))"); await pg.wait_for_timeout(2500)
            results['E_pending_after_send'] = len(await pg.evaluate("JSON.parse(localStorage.getItem('provision-source-live-v1')).pending"))
            okb = [x for x in inserts if x.get('_ok')]
            results['E_sent_events'] = len(okb)
            results['E_same_id_every_attempt'] = len({x['id'] for x in inserts}) == 1
            results['E_asserted_is_tap_time'] = bool(okb) and okb[0]['asserted_at'] <= time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time()-3)) + 'Z' and okb[0]['asserted_at'][:16] >= tap_time[:16]
            results['E_status'] = await pg.text_content('#networkStatus')
            # F. Photo taken offline waits on the phone, then uploads itself.
            open('/tmp/stall.jpg','wb').write(bytes([255,216,255,224])+b'0'*2000)
            await ctx.set_offline(True); mode['net'] = False
            await pg.evaluate("dispatchEvent(new Event('offline'))")
            await pg.click('#addBtn'); await pg.wait_for_timeout(300)
            await pg.fill('#foodName', 'Potatoes'); await pg.fill('#qty', '12')
            await pg.set_input_files('#evidenceFile', '/tmp/stall.jpg')
            await pg.click('#saveBtn'); await pg.wait_for_timeout(600)
            idb = await pg.evaluate('''() => new Promise(res => { const r = indexedDB.open('provision-source-photos'); r.onsuccess = () => { const q = r.result.transaction('photos').objectStore('photos').getAll(); q.onsuccess = () => res(q.result.map(x => ({eventId: x.eventId, size: x.file.size}))) } })''')
            pend = await pg.evaluate("JSON.parse(localStorage.getItem('provision-source-live-v1')).pending")
            results['F_photo_waiting_on_phone'] = len(idb)
            results['F_photo_linked_to_queued_event'] = bool(idb and pend and idb[0]['eventId'] == pend[-1]['eventId'])
            await ctx.set_offline(False); mode['net'] = True
            await pg.evaluate("dispatchEvent(new Event('online'))"); await pg.wait_for_timeout(3000)
            idb2 = await pg.evaluate('''() => new Promise(res => { const r = indexedDB.open('provision-source-photos'); r.onsuccess = () => { const q = r.result.transaction('photos').objectStore('photos').getAll(); q.onsuccess = () => res(q.result.length) } })''')
            results['F_uploaded'] = len(uploads)
            results['F_evidence_row_id_matches_photo'] = bool(evidence_rows and uploads and evidence_rows[0]['id'] in uploads[0])
            results['F_photo_cleared_from_phone'] = idb2 == 0
            results['page_errors'] = errors
            await pg.screenshot(path='/home/claude/phase0.png', full_page=False)
            await b.close()
    finally:
        srv.terminate()
    for k, v in results.items(): print(f'{k}: {v}')

asyncio.run(main())
