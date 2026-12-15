"""Reuse the manually validated Shopee tab and read public product card data."""
import json
import time
from urllib.parse import parse_qs,urlsplit

STATE_SCRIPT=r'''(() => {
 const rows=new Map();
 const props=node=>node?.[Object.keys(node).find(k=>k.startsWith('__reactFiber$')||k.startsWith('__reactInternalInstance$'))];
 function itemsIn(value) {
   const found=new Map(), visited=new Set();
   function walk(v,depth) {
     if(!v||typeof v!=='object'||depth>7||visited.size>=2000||visited.has(v))return;
     visited.add(v);
     const item=v.item_basic||v.item_data||(v.itemid&&v.shopid?v:null);
     const asset=v.item_card_displayed_asset||{}, price=item?.item_card_display_price||{};
     if(item?.itemid&&item?.shopid&&(item.name||asset.name)){
       const id=item.shopid+':'+item.itemid;
       if(!found.has(id))found.set(id,{
         item_basic:item.name?{name:item.name,itemid:item.itemid,shopid:item.shopid,price:item.price,price_min:item.price_min,price_max:item.price_max,stock:item.stock,image:item.image}:null,
         item_data:{itemid:item.itemid,shopid:item.shopid,item_card_display_price:{applied_product_promo_price:price.applied_product_promo_price}},
         item_card_displayed_asset:{name:asset.name,image:asset.image}
       });
       return;
     }
     for(const [k,child] of Object.entries(v))if(!['_owner','stateNode','return','child','sibling'].includes(k))walk(child,depth+1);
   }
   walk(value,0);return found;
 }
 const results=document.querySelector('.shopee-search-item-result')||document;
 const cards=[...results.querySelectorAll('.shopee-search-item-result__item')];
 const linkSelector='a[href*="-i."],a[href*="/product/"]';
 function listingId(link){
   if(!link||!['shopee.com.br','www.shopee.com.br'].includes(link.hostname))return null;
   const match=link.pathname.match(/(?:-i\.|\/product\/)(\d+)[./](\d+)\/?$/);
   return match?match[1]+':'+match[2]:null;
 }
 let resolved=0;
 for(const card of cards){
   const found=itemsIn(props(card)?.memoizedProps);
   // Read only this result's own props. A parent can contain several pages.
   if(found.size===1){
     const [id,data]=found.entries().next().value, linked=listingId(card.querySelector(linkSelector));
     if(!linked||linked===id){rows.set(id,data);resolved++;}
   }
 }
 if(!cards.length||resolved<cards.length){
   for(const link of results.querySelectorAll(linkSelector)){
     const id=listingId(link);if(!id||rows.has(id))continue;
     let fiber=props(link);
     for(let up=0;fiber&&up<15;up++,fiber=fiber.return){
       const data=itemsIn(fiber.memoizedProps).get(id);
       if(data){rows.set(id,data);break;}
     }
   }
 }
 const text=document.body?.innerText||'';
 const searches=performance.getEntriesByType('resource').filter(e=>/\/api\/v4\/(search|recommend)/.test(e.name));
 const resultTerm=text.match(/resultado(?:s)? da (?:pesquisa|busca) para\s+['"“]([^'"”\n]+)['"”]/i)?.[1];
 const resultCard=document.querySelector('.shopee-search-item-result__item a[href*="-i."], .shopee-search-item-result__item a[href*="/product/"]');
 const next=document.querySelector('.shopee-mini-page-controller__next-btn');
 return JSON.stringify({rows:[...rows.values()],cards_complete:cards.length>=60&&resolved===cards.length,url:location.href,result_term:resultCard?.closest('.shopee-search-item-result__item')?.getClientRects().length ? resultTerm : null,observed_at:Math.max(performance.timeOrigin,...searches.map(e=>performance.timeOrigin+e.responseEnd)),empty:/n[aã]o encontramos(?: nenhum)? resultados?|nenhum resultado(?: foi)? encontrado|n[aã]o foram encontrados resultados/i.test(text),
 blocked:/\/verify\/|\/buyer\/login/.test(location.href)||/verifique sua identidade|atividade incomum|captcha/i.test(text),
 next_enabled:!!(next?.getClientRects().length&&!next.disabled&&next.getAttribute('aria-disabled')!=='true'&&!next.classList.contains('shopee-button-outline--disabled')),
 current:document.querySelector('.shopee-mini-page-controller__current')?.innerText,
 total:document.querySelector('.shopee-mini-page-controller__total')?.innerText});
})()'''


def read_state(page):
    value=page.call('Runtime.evaluate',expression=STATE_SCRIPT,returnByValue=True)
    return json.loads(value.get('result',{}).get('value') or '{}')


def matching_keyword(url,term):
    actual=(parse_qs(urlsplit(url).query).get('keyword') or [''])[0]
    return actual.strip().casefold()==term.strip().casefold()


def search_tab(page,url,timeout):
    term=(parse_qs(urlsplit(url).query).get('keyword') or [''])[0]
    wanted=int((parse_qs(urlsplit(url).query).get('page') or ['0'])[0])+1
    state=read_state(page)
    submitted=not matching_keyword(state.get('url',''),term) or int(state.get('current') or 1)>wanted
    previous_observation=state.get('observed_at',0)
    def row_ids(value):
        return {(str((row.get('item_basic') or row.get('item_data') or {}).get('shopid')),str((row.get('item_basic') or row.get('item_data') or {}).get('itemid'))) for row in value.get('rows',[])}
    previous_rows=row_ids(state)
    if submitted:
        page.call('Runtime.evaluate',expression="[...document.querySelectorAll('input.shopee-searchbar-input__input,input[type=search]')].find(e=>e.getClientRects().length)?.focus()")
        page.call('Input.dispatchKeyEvent',type='keyDown',key='a',code='KeyA',modifiers=2,windowsVirtualKeyCode=65)
        page.call('Input.dispatchKeyEvent',type='keyUp',key='a',code='KeyA',modifiers=2,windowsVirtualKeyCode=65)
        page.call('Input.insertText',text=term)
        page.call('Input.dispatchKeyEvent',type='keyDown',key='Enter',code='Enter',windowsVirtualKeyCode=13)
        page.call('Input.dispatchKeyEvent',type='keyUp',key='Enter',code='Enter',windowsVirtualKeyCode=13)
    deadline=time.monotonic()+max(4,min(timeout,20))
    while time.monotonic()<deadline:
        state=read_state(page)
        if state.get('blocked'):return state
        fresh=not submitted or state.get('observed_at',0)>previous_observation and (state.get('empty') or row_ids(state)!=previous_rows)
        if matching_keyword(state.get('url',''),term) and fresh and (state.get('rows') or state.get('empty')):break
        time.sleep(.5)
    else:return {'status':'TIMEOUT','reason':'A loja não confirmou uma nova busca para o SKU solicitado.'}
    if not matching_keyword(state.get('url',''),term):return {'status':'PARSER_ERROR','reason':'A busca não avançou para o SKU solicitado.'}
    if state.get('empty'):return {**state,'rows':[],'more':False}
    current=int(state.get('current') or 1)
    while current<wanted and time.monotonic()<deadline:
        previous_rows = row_ids(state)
        page.call('Runtime.evaluate',expression="document.querySelector('.shopee-mini-page-controller__next-btn,.shopee-icon-button--right')?.click()")
        # A pager can change before the next page's cards arrive. Click once
        # and wait for the destination and its results within the same budget.
        while time.monotonic() < deadline:
            state = read_state(page)
            if state.get('blocked'):
                return state
            if not matching_keyword(state.get('url',''),term):
                return {'status':'PARSER_ERROR','reason':'A página mudou para outra busca.'}
            advanced = int(state.get('current') or current)
            if advanced == current + 1 and (state.get('empty') or (state.get('rows') and row_ids(state) != previous_rows)):
                current = advanced
                break
            if advanced > current + 1:
                return {'status':'PARSER_ERROR','reason':'A loja pulou a página solicitada.'}
            time.sleep(.25)
        else:
            return {'status':'TIMEOUT','reason':'A loja não confirmou os resultados da próxima página.'}
    if current!=wanted:return {'status':'PARSER_ERROR','reason':'A loja retornou outra página de resultados.'}
    rows={}
    # Load the visible search page progressively; item filtering happens later.
    # A full page can already expose all 60 card records before links render.
    # Scroll only when some rows still need to load.
    snapshots = [None] if state.get('cards_complete') else [0,.2,.4,.6,.8,1]
    for fraction in snapshots:
        if fraction is not None:
            page.call('Runtime.evaluate',expression=f'window.scrollTo(0,document.documentElement.scrollHeight*{fraction})')
            time.sleep(.15);state=read_state(page)
        if state.get('blocked'):
            return state
        if not matching_keyword(state.get('url',''),term) or int(state.get('current') or 1) != wanted:
            return {'status':'PARSER_ERROR','reason':'A página mudou durante a leitura dos anúncios.'}
        for row in state.get('rows',[]):
            item=row.get('item_basic') or row.get('item_data') or {};rows[(item.get('shopid'),item.get('itemid'))]=row
    state['rows']=list(rows.values())
    total = (state.get('total') or '').strip()
    state['more'] = wanted < int(total) if total.isdecimal() else bool(state.get('next_enabled'))
    return state
