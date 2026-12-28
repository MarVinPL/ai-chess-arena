// Public live view (#1047): draws what stan.json says and has no controls.
(()=>{
 'use strict';
 const $=id=>document.getElementById(id);
 const POLL_MS=3000,RETRY_MS=15000;
 const NAMES={k:'król',q:'hetman',r:'wieża',b:'goniec',n:'skoczek',p:'pionek'};
 const IDLE='Teraz nie trwa żadna partia',WAITS='. Strona sama pokaże następną.';
 const STATUS={planned:IDLE+': turniej jeszcze się nie zaczął'+WAITS,stopped:IDLE+': turniej jest wstrzymany'+WAITS,failed:IDLE+': turniej przerwał błąd'+WAITS,completed:IDLE+': turniej się zakończył.'};
 const RESULT={'1-0':'wygrały białe','0-1':'wygrały czarne','1/2-1/2':'remis'};
 let drawn='';

 const resultText=result=>result?result+' ('+RESULT[result]+')':'nierozstrzygnięta';
 function setText(node,text){if(node.textContent!==text)node.textContent=text;}

 const SVG='http://www.w3.org/2000/svg';
 function svg(tag,attributes,...children){
  const node=document.createElementNS(SVG,tag);
  for(const name in attributes)node.setAttribute(name,attributes[name]);
  node.append(...children);
  return node;
 }

 // The last move of each side, as on the logged-in panel's board (#1085). The newest is drawn on top.
 function drawArrows(moves){
  const overlay=svg('svg',{class:'arrows',viewBox:'0 0 800 800','aria-hidden':'true'}),frames=[],arrows=[];
  const centre=square=>[(square.charCodeAt(0)-97)*100+50,(8-square[1])*100+50];
  for(let i=Math.max(0,moves.length-2);i<moves.length;i++){
   const side=i%2?'black':'white',from=centre(moves[i].uci.slice(0,2)),to=centre(moves[i].uci.slice(2,4));
   const dx=to[0]-from[0],dy=to[1]-from[1],length=Math.hypot(dx,dy)||1;
   for(const [x,y] of [from,to])frames.push(svg('rect',{class:side,x:x-47,y:y-47,width:94,height:94,rx:7}));
   overlay.append(svg('marker',{id:'head-'+side,markerWidth:7,markerHeight:7,refX:5,refY:3,orient:'auto'},
    svg('path',{class:'head '+side,d:'M0,0 L6,3 L0,6 Z'})));
   arrows.push(svg('path',{class:'arrow '+side,'marker-end':'url(#head-'+side+')',
    d:'M'+from.join(' ')+' L'+(to[0]-dx/length*17)+' '+(to[1]-dy/length*17)}));
  }
  overlay.append(...frames,...arrows);
  return overlay;
 }

 function drawBoard(fen,moves){
  const board=$('board');
  board.replaceChildren();
  const pieces=[];
  (fen||'8/8/8/8/8/8/8/8').split(' ')[0].split('/').forEach((row,r)=>{
   let c=0;
   for(const mark of row.replace(/[1-8]/g,n=>'.'.repeat(+n))){
    const square='abcdefgh'[c]+(8-r),cell=document.createElement('div');
    cell.className='sq '+((r+c)%2?'dark':'light');
    if(c===0)cell.dataset.rank=8-r;
    if(r===7)cell.dataset.file='abcdefgh'[c];
    if(mark!=='.'){
     const white=mark===mark.toUpperCase(),img=document.createElement('img');
     img.src='/podglad/plik/'+(white?'w':'b')+mark.toUpperCase()+'.svg';
     img.alt='';
     cell.append(img);
     pieces.push((white?'biały ':'czarny ')+NAMES[mark.toLowerCase()]+' '+square);
    }
    board.append(cell);
    c++;
   }
  });
  if(fen)board.append(drawArrows(moves));
  board.setAttribute('aria-label',fen?'Szachownica: '+pieces.join(', '):'Pozycja niedostępna');
 }

 function drawMoves(moves){
  const list=$('moves');
  list.replaceChildren();
  for(let i=0;i<moves.length;i+=2){
   const item=document.createElement('li');
   for(const move of moves.slice(i,i+2)){
    const san=document.createElement('span');
    san.textContent=move.san;
    if(move===moves[moves.length-1])san.className='current';
    item.append(san);
   }
   list.append(item);
  }
  list.hidden=!moves.length;
  $('no-moves').hidden=moves.length>0;
  list.scrollTop=list.scrollHeight;
 }

 // Says who made the moves shown by the arrows, the newest first.
 function drawLastMoves(moves,game){
  const host=$('last-moves'),rows=[];
  for(let i=moves.length-1;i>=Math.max(0,moves.length-2);i--){
   const white=i%2===0,item=document.createElement('li'),move=document.createElement('strong');
   item.className=white?'white':'black';
   move.textContent=moves[i].san;
   item.append((i===moves.length-1?'Ostatni ruch: ':'Poprzedni ruch: '),move,' · '+((white?game.white:game.black)||'—')+' ('+(white?'białe':'czarne')+')');
   rows.push(item);
  }
  host.replaceChildren(...rows);
  host.hidden=!rows.length;
 }

 function drawPlayer(id,label,name,turn){
  const host=$(id);
  host.replaceChildren();
  const strong=document.createElement('strong');
  strong.textContent=name||'—';
  host.append(strong,' · '+label+(turn?' · teraz ruch':''));
  host.classList.toggle('turn',turn);
 }

 function drawScore(score,status){
  const host=$('score');
  host.hidden=!score.length;
  const points=row=>String(row.points).replace('.',',');
  const lines=[status==='completed'?'Wynik turnieju':'Stan turnieju',...score.map(row=>row.name+': '+points(row))];
  setText(host,lines.join('\n'));
 }

 function render(data){
  const game=data.game,t=data.tournament;
  setText($('title'),'Turniej #'+t.number+(t.name?': '+t.name:''));
  document.title='Turniej #'+t.number+' · podgląd na żywo';
  drawScore(data.score,t.status);
  const playing=Boolean(game&&!game.finished);
  let status=STATUS[t.status]||'Zaraz zacznie się partia.';
  if(playing)status='Na żywo: partia '+game.number+' z '+Math.max(t.games_planned,game.number);
  else if(game)status='Partia '+game.number+' zakończona: '+resultText(game.result)+'. Czekam na następną.';
  setText($('status'),status);
  $('status').className=playing?'live':'';
  const key=JSON.stringify([t.number,game,t.status,data.results]);
  if(key===drawn)return;
  drawn=key;
  $('game').hidden=$('moves-box').hidden=!game;
  const moves=game?game.moves:[],side=playing&&game.fen?game.fen.split(' ')[1]:'';
  drawBoard(game&&game.fen,moves);
  drawPlayer('white','białe',game&&game.white,side==='w');
  drawPlayer('black','czarne',game&&game.black,side==='b');
  drawLastMoves(moves,game);
  drawMoves(moves);
  $('results-box').hidden=!data.results.length;
  $('results').replaceChildren(...data.results.map(row=>{
   const item=document.createElement('li');
   for(const [text,tag] of [['Partia '+row.number,'strong'],['Białe: '+row.white,'span'],['Czarne: '+row.black,'span'],
     ['Wynik: '+resultText(row.result),'span'],['Półruchy: '+row.moves,'span']]){
    const line=document.createElement(tag);
    line.textContent=text;
    item.append(line);
   }
   return item;
  }));
 }

 async function poll(){
  let delay=POLL_MS;
  if(!document.hidden){
   try{
    const response=await fetch(location.pathname+'/stan.json',{cache:'no-store',credentials:'omit'});
    if(response.status===404){setText($('status'),'Ten link już nie działa.');$('status').className='';return;}
    if(!response.ok)throw Error('HTTP '+response.status);
    render(await response.json());
   }catch(_){
    delay=RETRY_MS;
    setText($('status'),'Brak połączenia z Areną. Próbuję ponownie…');
    $('status').className='';
   }
  }
  setTimeout(poll,delay);
 }
 poll();
})();
