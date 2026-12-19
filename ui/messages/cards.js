'use strict';
const cardNames={
    'chat.red-packet':'果果红包','group.poll':'群投票','fishing.catch':'渔获分享','farm.visit':'农场邀请',
    'drawing.invite':'画猜房间邀请','drawing.artwork':'画猜作品','orchard.challenge':'果园挑战',
    'bird.challenge':'飞鸟挑战','minesweeper.challenge':'扫雷挑战','snake.challenge':'贪吃蛇挑战'
};
function cardContent(c,m) {
    const k=m.card.kind,d=m.card.data||{}, title=cardNames[k]||'消息卡片';
    if(k==='chat.red-packet') {
        const {state,progress}=packetInfo(d);
        const packet=btn([div('packetIcon',icon('packet',30)),div('grow',el('h3','trunc',d.greeting||'送你一份好运气'),span('',state))],
            ()=>openPacket(c,m,d),'packetCard');
        return div('redCard',packet,div('bar',d.mode==='lucky'?'拼手气红包':'普通红包',span('',progress||title)));
    }
    if(k==='group.poll') {
        const box=div('pollCard',div('row green strong',icon('poll',17),title),
            el('h3','pre',d.question||m.body));
        const options=Array.isArray(d.options)?d.options:[];
        const votes=options.map((opt,i)=>Number(opt?.count??opt?.votes??d.counts?.[i]??d.votes?.[i]??0));
        const total=votes.reduce((a,b)=>a+b,0);
        const end=d.endUtc||d.endsAt||d.expiresAt;
        const closed=d.closed||d.ended||new Date(end)<=new Date();
        options.forEach((opt,i)=>{
            const mine=+(d.myOption??d.selectedOption??-1)===i;
            const b=btn([span('trunc',opt?.text??opt?.label??opt?.name??txt(opt)),
                span('row',mine?icon('check',15):null,num(votes[i])+' 票')],async()=>{
                    await api('vote',{c:c.id,m:m.id,body:{option:i}});
                    notify('投票已更新');
                    await refreshItems(c,m);
                },'vote bar'+(mine?' mine':''));
            b.style.setProperty('--p',(total?100*votes[i]/total:0)+'%');
            b.disabled=!!closed;
            box.append(b);
        });
        if(options.length)box.append(div('muted',num(total)+' 人已投票　'+(closed?'已截止':end?stamp(end,true)+' 截止':'点击选项投票')));
        else box.append(span('muted','站点未返回可用选项。'));
        return box;
    }
    const fishing=k==='fishing.catch', farm=k==='farm.visit';
    const name=d.fishName||d.fish?.name||d.name||d.title;
    const details=fishing?[d.rarity,d.lengthMm?num(d.lengthMm)+' mm':'',d.weightGrams?num(d.weightGrams)+' g':''].filter(Boolean).join('  ·  '):
        d.target!==undefined?'挑战目标　'+d.target:d.code?'房间号　'+d.code:'';
    const box=btn([div('shareArt '+(farm?'farmArt':fishing?'fishArt':'')),
        div('stack grow',span('green strong',title),el('h3','trunc',name||m.body||title),span('muted',details||'查看详情 ›'))],
        ()=>cardDetail(m),'shareCard');
    return box;
}
function cardDetail(m) {
    const d=m.card.data||{}, k=m.card.kind;
    const labels={name:'名称',title:'标题',fishName:'鱼种',speciesName:'鱼种',lengthMm:'长度 (mm)',weightGrams:'重量 (g)',
        rarity:'稀有度',spotName:'钓点',regionName:'水域',price:'估值',target:'挑战目标',roomCode:'房间码',code:'编号',
        hostName:'发起人',goldenCode:'邀请码',seasonId:'赛季',id:'分享编号',roomName:'房间名',authorName:'作者'};
    const rows=Object.keys(labels).filter(key=>d[key]!=null&&typeof d[key]!=='object').map(key=>
        div('detailRow',span('muted',labels[key]),span('pre',txt(d[key]))));
    if(Array.isArray(d.board))rows.push(div('board',d.board.slice(0,16).map(v=>span('',txt(v)))));
    modal(cardNames[k]||'消息卡片',[el('p','pre',m.body),...rows]);
}
function packetInfo(d) {
    const received=Number(d.myAmount??d.claimedAmount??d.myClaim)||0;
    const shares=Number(d.shares)||1, left=Number(d.remainingShares);
    const progress=d.remainingShares!=null && Number.isInteger(left) && left>=0 && left<=shares
        ? `已领 ${shares-left}/${shares} 份` : '';
    const expired=d.refunded || d.expired || Date.parse(d.expiresUtc)<=Date.now();
    const exhausted=d.exhausted || (progress && left===0);
    const closed=d.refunded?'余款已退回':exhausted?'已领完':expired?'已过期':'';
    const state=received>0?`已领取 ${received} 果果`:closed||'查看红包';
    return {received,shares,progress,closed,state};
}
async function openPacket(c,m,d,claimed=0) {
    const waiting=modal(m.senderName+' 的红包',div('muted','正在刷新领取进度…'));
    let error='';
    try {
        const item=await refreshItems(c,m);
        if(!waiting.isConnected || !same(c))return;
        if(item?.id!==m.id || item.card?.kind!=='chat.red-packet') {
            waiting.replaceChildren(div('muted','这条红包消息已不可用。'));
            return;
        }
        d=item.card.data;
    } catch(err) { error=err.message; }
    if(!waiting.isConnected || !same(c))return;
    if(claimed) d={...d,myAmount:claimed};
    const {received,shares,closed,progress}=packetInfo(d);
    const allowed=!received && !closed && d.eligible!==false && (group(c)||!self(m.senderId));
    const detail=div('packetDetail');
    const summary=div('bar',span('strong',progress||`共 ${shares} 份`),span('gold',`共 ${num(d.total)} 果果`));
    const refresh=tool('refresh','刷新红包',()=>openPacket(c,m,d));
    const body=modal(m.senderName+' 的红包',[
        div('bar',el('h3','pre grow',d.greeting||m.body),refresh),
        received?div('mineAmount',`你领到了 ${num(received)} 果果`):null,
        closed?div('muted',closed):null,summary,detail,
        error?div('muted','进度刷新失败，显示上次记录。'+error):null
    ],allowed?(session.signed?'拆红包':'登录后拆红包'):null,async()=>{
        if(!session.signed) {
            await signIn(()=>openPacket(c,m,d));
            return false;
        }
        requireThat(same(c),'请重新打开会话。');
        const n=await api('claim',{c:c.id,m:m.id});
        if(body.isConnected && same(c)) await openPacket(c,m,d,n);
        else if(same(c)) refreshItems(c,m).catch(fail);
        return false;
    });
    if(!group(c)) return;
    if(session.me && !self(m.senderId) && !received) {
        detail.append(span('muted','发送人和已领取的群成员可查看每人领取的金额。'));
        return;
    }
    detail.append(span('muted','正在读取领取明细…'));
    try {
        const rows=await api('claims',{c:c.id,m:m.id});
        if(!body.isConnected || !same(c)) return;
        const total=rows.reduce((sum,r)=>sum+r.amount,0);
        const count=closed?`${rows.length} 人已领 · 共 ${shares} 份`:
            `${rows.length} 人已领 · 剩余 ${Math.max(0,shares-rows.length)} 份`;
        summary.replaceChildren(span('strong',count),
            span('gold',`已领 ${num(total)} / ${num(d.total)} 果果`));
        detail.replaceChildren(...rows.map(r=>div('claimRow row',avatar(r,34),
            span('trunc grow',r.name,r.mine?'（我）':''),
            r.bestLuck?span('bestLuck','手气最佳'):null,span('strong',`${num(r.amount)} 果果`))));
        if(!rows.length)detail.append(span('muted','暂时还没有人领取。'));
    } catch(err) {
        detail.replaceChildren(span('muted',!session.me && !received?
            '发送人和已领取的群成员可查看明细。':'明细暂时不可用。'+err.message));
    }
}
async function sendCard(c,kind,data,note) {
    requireThat(same(c)&&canSpeak(c),'请重新打开会话。');
    await deliver('card',c.id,{kind,data,replyToMessageId:quote?.id||null,note:note.trim()||null});
    afterSend(c);
}
function packet(c) {
    if(!session.signed) {
        return ask('登录站点','红包需要本人网页登录。完成登录后，再填写金额并确认发送。','登录站点',()=>signIn(()=>packet(c)));
    }
    const total=input('果果总额',5,'','number'), shares=input('份数',3,'1','number');
    const mode=select({equal:'普通红包',lucky:'拼手气红包'});
    const greeting=input('送你一份好运气',40), note=input('选填，随红包发送',2000);
    const n=group(c)?c.members.length:1;
    const text=div('muted',`每份 1 至 20 果果，最多 ${n} 份。24 小时后未领取的果果会退回。`);
    modal('发红包',[group(c)?[field('类型',mode),field('份数',shares)]:null,field('总额 · 果果',total),field('祝福语',greeting),field('附言',note),text],
        '核对金额',()=>{
            const amount=+total.value, count=+shares.value;
            requireThat(Number.isInteger(count)&&count>0&&count<=n,'请检查红包份数。');
            requireThat(Number.isInteger(amount)&&amount>=count&&amount<=20*count,'每份应为 1 至 20 个整数果果。');
            requireThat(mode.value!=='equal'||amount%count===0,'普通红包的总额需要能整除份数。');
            const data={mode:mode.value,total:amount,shares:count,greeting:greeting.value||greeting.placeholder};
            if(group(c)) data.target={name:c.name,joinedSequence:c.joinedSequence,
                memberIds:c.members.map(m=>m.userId).sort()};
            ask('确认发红包',`发送给「${c.name}」\n${data.greeting}\n共 ${count} 份，立即扣除 ${amount} 果果。`,
                `确认发送 ${amount} 果果`,()=>sendCard(c,'chat.red-packet',data,note.value));
        });
}
function pollForm(c) {
    const question=input('想听听大家的意见…',200), options=input('每行填写一个选项',1800,'','textarea');
    options.rows=5;
    const hours=input('持续小时数',4,'24','number'),note=input('选填',2000);
    modal('发起群投票',[field('问题',question),field('投票选项',options),field('持续时间 · 小时',hours),field('附言',note)],
        '发起投票',()=>{
            const list=options.value.split('\n').map(x=>x.trim()).filter(Boolean);
            requireThat(question.value.trim() && new Set(list).size>=2 && list.length===new Set(list).size,'请填写问题和至少两个不同的选项。');
            requireThat(Number.isInteger(+hours.value)&&+hours.value>0,'时长应为正整数。');
            return sendCard(c,'group.poll',{question:question.value.trim(),options:list,hours:+hours.value},note.value);
        });
}
function shareForm(c) {
    const kinds=Object.fromEntries(Object.entries(cardNames).slice(2));
    const choose=select(kinds), fields=div(''), note=input('选填',2000);
    const ref=input('本人可分享的编号',450);
    const farmMode=select({default:'邀请访问我的农场',seasonId:'指定赛季',goldenCode:'指定邀请码'});
    const target=input('请填写挑战目标',15,'','number');
    const board=input('16 个格子的数值，用空格或逗号隔开',300,'','textarea');
    async function catches(page=1) {
        const results=div('muted','正在读取鱼篓…');
        fields.append(results);
        try {
            const r=await api('catches',{query:{page}});
            if(!results.isConnected)return;
            const options=select({'':'从鱼篓选择…',...Object.fromEntries(r.items.map(a=>[a.id,`${a.fish.name}  ·  ${a.lengthMm} mm  ·  ${a.weightGrams} g`]))});
            options.onchange=()=>ref.value=options.value;
            results.replaceChildren(field('我的鱼篓',options));
            const pages=+r.totalPages||Math.ceil(+(r.totalCount??r.total)/(+r.pageSize||24));
            if(pages>1)results.append(pager(+r.page,pages,i=>{results.remove();catches(i);}));
        } catch {results.textContent='无法读取鱼篓，可填写本人渔获编号。';}
    }
    function change() {
        const k=choose.value;
        ref.value=''; fields.replaceChildren();
        if(k==='farm.visit') {
            fields.append(field('邀请方式',farmMode));
            if(farmMode.value!=='default')fields.append(field('赛季或邀请码',ref));
        } else if(k.endsWith('.challenge')) {
            fields.append(field(({ 'minesweeper.challenge':'通关秒数（最多三位小数）','snake.challenge':'苹果数（1 至 222）' })[k]||'挑战分数',target));
            if(k==='orchard.challenge')fields.append(field('果园棋盘',board));
        } else {
            fields.append(field('分享编号',ref));
            if(k==='fishing.catch')catches();
        }
    }
    choose.onchange=farmMode.onchange=change;
    modal('分享卡片',[field('内容',choose),fields,field('附言',note)],'发送分享',()=>{
        const k=choose.value,data={};
        if(k.endsWith('.challenge')) {
            data.target=+target.value;
            requireThat(target.value && data.target>=0 && data.target<=2147483647,'目标值超出范围。');
            if(k==='minesweeper.challenge')requireThat(data.target>0&&/^\d+(\.\d{1,3})?$/.test(target.value),'请输入正数，最多三位小数。');
            else requireThat(Number.isInteger(data.target),'目标须为整数。');
            if(k==='snake.challenge') requireThat(data.target>=1&&data.target<=222,'请输入 1 至 222。');
            if(k==='orchard.challenge') {
                data.board=board.value.trim().split(/[\s,，]+/).map(Number);
                requireThat(data.board.length===16&&data.board.every(n=>Number.isInteger(n)&&n>=0),'棋盘需要 16 个非负整数。');
            }
        } else if(k!=='farm.visit'||farmMode.value!=='default') {
            requireThat(ref.value.trim(),'请选择内容或填写对应编号。');
            data[k==='farm.visit'?farmMode.value:'id']=ref.value.trim();
        }
        return sendCard(c,k,data,note.value);
    });
    change();
}
