'use strict';
const gameKinds=new Set(['farm.visit','fishing.catch','drawing.invite','drawing.artwork','bird.challenge',
    'snake.challenge','orchard.challenge','minesweeper.challenge']);
const gameIcons={'farm.visit':'🌱','fishing.catch':'🐟','drawing.invite':'🎨','drawing.artwork':'🖼️',
    'bird.challenge':'🐤','snake.challenge':'🐍','orchard.challenge':'🍎','minesweeper.challenge':'🚩'};
const cropCodes={'萝卜':'radish','土豆':'potato','玉米':'corn','番茄':'tomato','草莓':'strawberry','南瓜':'pumpkin',
    '白菜':'cabbage','小麦':'wheat','茄子':'eggplant','豌豆':'peas','葡萄':'grape','西瓜':'watermelon','林果':'linguo',
    '刚果':'gangguo','月光莓':'moonberry','蜜露瓜':'dewmelon','星灯椒':'starpepper','星露果':'gift:stardew'};
const fishCodes={'银鲫':'crucian','青鲤':'carp','彩鳑鲏':'bitterling','花泥鳅':'loach','金尾鳑鲏':'goldtail','丹霞锦鲤':'redcarp',
    '青鳊':'bream','河鲈':'perch','苔背鱼':'tench','斑点鮈':'gudgeon','翠纹鱼':'jadefish','金线鳊':'goldtench',
    '山溪鳟':'trout','溪流马口':'minnow','溪石斑':'stonefish','斑点红点鲑':'char','赤鳍鳟':'redtrout','虹光鲑':'rainbow',
    '月湖鲶':'catfish','银鳗':'eel','银鳞鱼':'whitefish','墨鲤':'blackcarp','银月锦鲤':'mooncarp','星灯鱼':'starfish'};
function gameInfo(kind,d,body='') {
    const fish=kind==='fishing.catch', farm=kind==='farm.visit';
    const species=fish?d.fish:(d.crop||d.golden?.crop||d.golden);
    const name=(typeof species==='string'?species:species?.name)||d.fishName||d.speciesName||d.cropName||
        d.goldenName||d.roomName||d.subject||d.prompt||d.title||d.name||d.ownerName;
    const codes=fish?fishCodes:cropCodes;
    const code=d.goldenCode||d.appearance?.code||species?.code||d.fishCode||d.cropCode||d.speciesCode||
        codes[Object.keys(codes).find(x=>String(name||'').includes(x) || String(body||'').includes(x))];
    const detail=fish?[d.appearance?.rarity||d.rarity||d.fish?.rarity,d.lengthMm?num(d.lengthMm)+' mm':'',
        d.weightGrams?num(d.weightGrams)+' g':'',d.previousBestMm?'此前最长 '+num(d.previousBestMm)+' mm':'']:
        farm?[d.level?'Lv. '+d.level:'',d.slot?'地块 '+d.slot:'']:
        [d.target!=null?'目标 '+d.target+({'snake.challenge':' 个苹果','minesweeper.challenge':' 秒'}[kind]||' 分'):'',
         d.roomCode||d.code?'房间号 '+(d.roomCode||d.code):'',d.hostName||d.authorName];
    return {name:typeof name==='string'?name:'',code,detail:detail.filter(Boolean).join(' · '),fish,farm};
}
// 画猜作品有时随消息附带笔画。只在本机 1000 × 700 画布上重放有限的坐标数据。
function artworkCanvas(strokes) {
    if(!Array.isArray(strokes) || !strokes.length)return null;
    const canvas=el('canvas');
    canvas.width=1000;canvas.height=700;
    const g=canvas.getContext('2d');
    g.fillStyle='#fff';g.fillRect(0,0,1000,700);
    g.lineCap=g.lineJoin='round';
    let left=50000;
    for(const stroke of strokes.slice(0,2000)) {
        if(!Array.isArray(stroke?.points))continue;
        g.strokeStyle=/^#[0-9a-f]{6}$/i.test(stroke.color)?stroke.color:'#24413c';
        g.lineWidth=Math.max(1,Math.min(90,+stroke.width||4));
        g.beginPath();
        let started=false;
        for(const p of stroke.points) {
            if(--left<0)return null;
            if(!Number.isFinite(+p?.x)||!Number.isFinite(+p?.y))continue;
            if(!started)g.moveTo(+p.x,+p.y);
            g.lineTo(+p.x,+p.y);
            started=true;
        }
        g.stroke();
    }
    return canvas;
}
function challengeArt(kind) {
    const tile=div('gameScene',gameIcons[kind]);
    if(kind==='bird.challenge')tile.classList.add('sky');
    if(kind==='snake.challenge')tile.classList.add('snake');
    if(kind.startsWith('drawing.'))tile.classList.add('paint');
    if(kind==='minesweeper.challenge') {
        tile.classList.add('mines');
        tile.replaceChildren(...['1','1','','','🚩','2','1','','2','3','🚩','1','','1','1','1']
            .map(s=>span('',s)));
    }
    return tile;
}
function gameArt(kind,data,body='',large=false) {
    const {fish,farm,code}=gameInfo(kind,data,body);
    const art=div('gameArt'+(large?' large':'')+(fish?' aquatic':farm?' orchard':'')+
        (data.goldenCode||data.golden?' golden':''),challengeArt(kind));
    art.setAttribute('role','img');art.setAttribute('aria-label',cardNames[kind]||'小游戏');
    // 仅从桌面端提供的图集坐标取图。消息中的文件路径、HTML 和外链不参与加载。
    const atlas=fish?session.sprites?.fish:farm?session.sprites?.crops:null;
    if(atlas && Object.hasOwn(atlas,code)) {
        const [file,x,y,w,h]=atlas[code], img=new Image();
        img.onload=()=>{
            const canvas=el('canvas');
            canvas.width=w;canvas.height=h;
            canvas.getContext('2d').drawImage(img,x,y,w,h,0,0,w,h);
            art.replaceChildren(canvas);
        };
        img.src='../atlas/'+file;
    } else if(farm||fish) {
        art.classList.add(farm?'farmArt':'fishArt');
        art.textContent='';
    } else if(kind==='orchard.challenge' && Array.isArray(data.board) && data.board.length===16) {
        art.replaceChildren(div('gameBoard',data.board.map(v=>span('',+v?txt(v):''))));
    } else if(kind==='drawing.artwork') {
        const drawing=artworkCanvas(data.strokes||data.canvas?.strokes);
        if(drawing)art.replaceChildren(drawing);
        const src=data.image||data.preview||data.thumbnail;
        if(typeof src==='string' && src.length<1500000 && /^data:image\/(png|webp|jpeg);base64,[A-Za-z0-9+/=]+$/.test(src)){
            const img=new Image();
            img.onload=()=>art.replaceChildren(img);
            img.src=src;
        }
    }
    return art;
}
function gameCard(m,preview=false) {
    const k=m.card.kind,d=m.card.data||{}, {name,detail}=gameInfo(k,d,m.body);
    const title=k==='farm.visit'&&(d.goldenCode||d.golden)?'黄金作物':cardNames[k];
    const text=[name,m.body,d.description,detail].filter((x,i,a)=>typeof x==='string' && x && a.indexOf(x)===i && x!==title);
    const content=[gameArt(k,d,m.body),div('stack grow',span('strong green',title),
        ...text.map((line,i)=>div(i?'muted pre':'strong pre',line)))];
    return preview?div('shareCard row',content):btn(content,()=>cardDetail(m),'shareCard');
}
async function bistroImage(share) {
    const canvas=el('canvas'), photo=el('img');
    canvas.width=960; canvas.height=448;
    const g=canvas.getContext('2d');
    requireThat(share.image?.startsWith('data:image/png;base64,'),'小馆插图不可用。');
    photo.src=share.image;
    await photo.decode();
    g.fillStyle='#174533';g.fillRect(0,0,960,448);
    g.fillStyle='#ffe2aa';g.font='bold 28px "Microsoft YaHei"';
    g.fillText('Hola   /   果果小馆',55,78);
    g.fillStyle='#fffdf3';g.font='bold 51px "Microsoft YaHei"';
    g.fillText(share.title,52,161,540);
    g.font='30px "Microsoft YaHei"';g.fillStyle='#dcf3e5';
    share.lines.slice(0,3).forEach((s,i)=>g.fillText(s,56,243+i*58,530));
    g.fillStyle='#ffffff';g.beginPath();g.arc(766,224,146,0,Math.PI*2);g.fill();
    g.save();g.clip();g.drawImage(photo,620,78,292,292);g.restore();
    return canvas;
}

async function openGameShare(share) {
    requireThat(['farm.visit','fishing.catch','bistro.report'].includes(share.kind),'不支持此分享。');
    const wait=modal('分享给好友或群聊',div('muted','正在读取会话…'));
    wait.independentOfHistory=true;
    const inbox=await syncInbox();
    if(!wait.isConnected || !session.active)return;
    if(!inbox){wait.replaceChildren(span('muted','无法读取会话，请检查 chat 权限再试。'));return;}
    if(share.kind==='bistro.report') {
        const canvas=await bistroImage(share);
        if(!wait.isConnected || !session.active)return;
        canvas.className='bistroReport';
        const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
        requireThat(blob?.size,'未能生成小馆分享图。');
        if(!wait.isConnected || !session.active)return;
        return chooseTarget('分享小馆图片',[canvas,div('muted','下一步核对额度与配文，确认上传后才会发送。')],
            async(target,note)=>{
                requireThat(!uploads.has(target.id),'请先处理该会话的待发附件。');
                dismiss();
                await openChat(target.id);
                requireThat(current?.id===target.id && canSpeak(current) &&
                    String(current.joinedSequence)===String(target.joinedSequence),'会话已变化，请重新选择。');
                await stageFile(current,new File([blob],'Hola-Bistro.png',{type:'image/png'}),'image',note||'');
            },true);
    }
    const preview=gameCard({body:share.title,card:{kind:share.kind,data:share.preview}},true);
    chooseTarget('分享给好友或群聊',[preview,div('muted','预览来自当前快照，发送内容以站点生成的卡片为准。')],
        (target,note)=>deliver('card',target.id,{kind:share.kind,data:share.data,note},target));
}
