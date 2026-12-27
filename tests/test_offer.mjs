/** The fixture describes a public catalogue item, without any browser session.
 * Run with node --test tests/test_offer.mjs
 */
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import {runInNewContext} from 'node:vm';

const script=readFileSync(new URL('../pageharbor/ui/offer.js',import.meta.url),'utf8');
const photo='https://cbu01.alicdn.com/img/ibank/O1CNtest000_!!123456789-0-cib.jpg';
const product={id:'987654321234',title:'加绒平底短靴冬季款',imgUrl:photo,price:'36.8'};

function match(row,src=photo+'.310x310.jpg',host='shop123.1688.com') {
  const matcher=runInNewContext(script,{URL,location:{hostname:host,href:'https://'+host+'/'},document:{body:{}}});
  const card={textContent:product.title+' ¥ 36 .8',querySelectorAll:()=>[{}]};
  return matcher({src,currentSrc:src,parentElement:card,dataset:{},getClientRects:()=>[{}],
    classList:{contains:name=>name==='main-picture'},
    __reactInternalInstance$fixture:{memoizedProps:{},return:{memoizedProps:{data:row}}}});
}

test('a catalogue component supplies an id only for its own visible product',()=>{
  const offer=match(product);
  assert.equal(offer.id,product.id);
  assert.equal(offer.url,photo);
  assert.equal(match({...product,title:'其他款式的商品名称'}),null);
  assert.equal(match(product,photo.replace('test000','different')),null);
  assert.equal(match({...product,id:undefined,sellerId:'9012345678901'}),null);
  assert.equal(match({...product,imgUrl:'https://not-alicdn.com/a.jpg'}),null);
  assert.equal(match(product,photo,'not1688.com'),null);
});

test('a placeholder can only use the matching main image of the same card',()=>{
  const offer=match(product,'data:image/gif;base64,AAAA');
  assert.equal(offer.id,product.id);
  assert.equal(offer.url,photo);
  assert.equal(match({...product,id:'javascript:alert()'}),null);
});

function homepage(props, count=1, outside=false) {
  const matcher=runInNewContext(script,{URL,location:{hostname:'www.1688.com',href:'https://www.1688.com/'},document:{body:{}}});
  const tile={
    textContent:product.title+' ¥36.8',
    querySelectorAll:()=>Array(count).fill({}),
    querySelector:()=>({textContent:product.title})
  };
  const boundary={stateNode:tile,return:outside ? {memoizedProps:props}:null};
  return matcher({src:photo,currentSrc:photo,parentElement:tile,dataset:{},getClientRects:()=>[{}],
    classList:{contains:name=>name==='main-img'}, closest:()=>tile,
    __reactFiber$fixture:{memoizedProps:outside ? {}:props,return:boundary}});
}

test('compact card needs a single main photo and consistent offer ID and detail link',()=>{
  const row={offerId:product.id,detailUrl:'//detail.1688.com/offer/'+product.id+'.html?spm=example'};
  assert.equal(homepage(row).id,product.id);
  assert.equal(homepage(row).title,product.title);
  assert.equal(homepage({...row,offerId:'987654321235'}),null);
  assert.equal(homepage({...row,detailUrl:row.detailUrl.replace('.com/','.com.example/')}),null);
  assert.equal(homepage({...row,detailUrl:undefined}),null);
  assert.equal(homepage(row,2),null);
  assert.equal(homepage(row,1,true),null);
});
