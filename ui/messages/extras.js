'use strict';

async function react(c,m,emoji) {
    const mine=m.reactions?.some(r=>r.emoji===emoji&&r.mine);
    await api('react',{c:c.id,m:m.id,body:{emoji,enabled:!mine}});
    if($('dialog').open)dismiss();
    await refreshItems(c,m);
}
function options(c,m) {
    const actions=[];
    if(canSpeak(c))actions.push(btn('引用回复',()=>{dismiss(); replyTo(m);}));
    actions.push(btn('查看回复串',()=>thread(c,m)));
    if(m.body)actions.push(btn('复制文字',async()=>{
        const temp=input('',2000,m.body,'textarea');
        $('dialog').append(temp);temp.select();
        const copied=document.execCommand('copy');temp.remove();
        requireThat(copied,'无法复制，请选中正文后按 Ctrl+C。');dismiss();
    }));
    if(m.canForward)actions.push(btn('转发消息',()=>forward(c,m)));
    if(m.senderId&&!self(m.senderId)) actions.push(btn('举报消息',()=>{
        const why=input('请填写原因',500,'','textarea');
        modal('举报消息',field('举报原因',why),'提交举报',async()=>{
            requireThat(why.value.trim(),'请填写举报原因。');
            await api('report',{m:m.id,body:{reason:why.value.trim()}});
            notify('举报已提交。');
        },true);
    },'warn'));
    const reactions=['🌱','👍','❤️','😂','🎉','😮','🍎','🐟'];
    for(const r of m.reactions||[])if(!reactions.includes(r.emoji))reactions.push(r.emoji);
    const emoji=div('inline',reactions.map(e=>btn(e,()=>react(c,m,e),'emoji'+(m.reactions?.some(r=>r.emoji===e&&r.mine)?' subtle':''))));
    modal('消息操作',[emoji,div('actionGrid',actions)]);
}
async function thread(c,m) {
    const items=div('stack'), more=btn('更多回复',()=>fetchMore(),'link');
    let after;
    async function fetchMore() {
        const r=await api('thread',{c:c.id,m:m.id,query:after?{after}:{}});
        if(!after&&r.root) items.append(record(r.root));
        for(const item of r.replies)items.append(record(item));
        if(!items.childElementCount)items.append(span('muted','这串回复暂时不可见。'));
        after=r.replies.at(-1)?.sequence;
        more.hidden=!r.hasMore||!after;
    }
    function record(item) {
        return btn([div('bar',span('strong',item.senderName),span('muted',stamp(item.createdAt,true))),
            div('pre',item.body||cardNames[item.card?.kind]||'消息卡片')],()=>{dismiss();openChat(c.id,item.id);},'record');
    }
    await fetchMore();
    modal('回复串',[items,more],canSpeak(c)?'引用回复':null,()=>replyTo(m));
}
function searchLoaded(c) {
    const rows=div('scroll results');
    const find=search('搜索已加载的消息',term=>{
        const matches=c.messages.filter(m=>m.body.toLowerCase().includes(term.toLowerCase()));
        rows.replaceChildren(...matches.map(m=>btn([span('strong',m.senderName),span('trunc',m.body)],()=>{
            dismiss();drawFeed(c,'keep',m.id);
        },'record')));
        if(!matches.length)rows.append(span('muted','未找到消息。可先加载更早的记录。'));
    });
    modal('查找消息',[find,rows]);
    find.lastChild.focus();
}
function forward(c,m) {
    const note=input('转发时附言（可选）',2000);
    const targets=new Set();
    const list=div('scroll results',session.chats.filter(v=>!v.closed).map(v=>{
        const b=btn([avatar(v,36,group(v)),v.name],()=>{
            if(targets.has(v.id))targets.delete(v.id);else targets.add(v.id);
            b.classList.toggle('current',targets.has(v.id));
        },'listRow');
        return b;
    }));
    modal('转发至',[div('trunc muted',m.body),list,note],'确认转发',async()=>{
        requireThat(targets.size,'请选择会话。');
        for(const id of [...targets]) {
            await deliver('forward',id,{sourceConversationId:c.id,messageId:m.id,note:note.value||null});
            targets.delete(id);
            if(id===c.id)refreshInfo(c,true).catch(fail);
        }
        notify('已转发');syncInbox();
    });
}
async function flag(c,key) {
    await api(key,{c:c.id,body:{enabled:!c[key]}});
    dismiss();syncInbox();await openChat(c.id);
}
async function groupAction(c,action,value='') {
    await api('manage',{c:c.id,body:{action,value}});
    dismiss();syncInbox();
    if(['leave','close'].includes(action)) {
        drafts.delete(c.id);current=null;
        if(session.section==='chat')section('chat',true);
    } else await openChat(c.id);
}
function manageChat(c) {
    const isGroup=group(c), role=+c.myRole;
    const actions=div('actionGrid',
        btn(c.pinned?'取消置顶':'置顶会话',()=>flag(c,'pinned')),
        btn(c.muted?'关闭免打扰':'消息免打扰',()=>flag(c,'muted')));
    if(!isGroup)actions.append(btn(c.blocked?'解除屏蔽':'屏蔽对方',()=>{
        if(c.blocked)return flag(c,'blocked');
        ask('屏蔽联系人','屏蔽后不能继续相互发送消息。','确认屏蔽',()=>flag(c,'blocked'),true);
    },'warn'));
    if(isGroup&&!c.closed) {
        if(role>0)actions.append(
            btn('邀请成员',()=>choosePeople('invite',c)),
            btn('修改群名称',()=>{
                const name=input('群名称',80,c.name);
                modal('修改群名称',field('名称',name),'保存',()=>{
                    requireThat(name.value.trim(),'群名称不能为空。');return groupAction(c,'rename',name.value.trim());
                });
            }),
            btn(c.adminOnly?'允许全员发言':'仅管理员发言',()=>ask('修改发言范围',c.adminOnly?'允许所有成员发言？':'只允许群主和管理员发言？',
                '确认修改',()=>groupAction(c,'speaking',c.adminOnly?'all':'admins'))));
        const exit=role===2?'解散群聊':'退出群聊';
        actions.append(btn(exit,()=>ask(exit,`确认${exit}「${c.name}」？`,exit,
            ()=>groupAction(c,role===2?'close':'leave'),true),'warn'));
    }
    const members=c.members.map(m=>btn([avatar(m,36),span('grow trunc',m.name),
        span('muted',['成员','管理员','群主'][m.role]),span('green','›')],()=>{
        const choices=div('actionGrid',btn('个人主页',()=>showPerson(m.userId)));
        if(!self(m.userId)) {
            choices.append(btn('发消息',()=>startDirect(m.userId)));
            function manage(label,key) {
                choices.append(btn(label,()=>ask(label,`${label}　${m.name}？`,'确认',()=>groupAction(c,key,m.userId),true),'warn'));
            }
            if(isGroup&&!c.closed&&role>+m.role) {
                if(role===2) {
                    manage(+m.role===1?'取消管理员':'设为管理员',+m.role===1?'member':'admin');
                    manage('转让群主给','transfer');
                }
                manage('移出群聊','remove');
            }
        }
        modal(m.name,choices);
    },'listRow'));
    modal(isGroup?'群聊设置':'会话设置',[actions,div('listLabel','会话成员 · '+members.length),...members]);
}

function noticePage() {
    const tab=div('sideHead',sideHeading('系统通知')), list=div('scroll list');
    let destination=session.noticeTarget;
    session.noticeTarget=null;
    $('side').append(tab,list);
    let unread=false,serial=0;
    function filters() {
        list.replaceChildren(...['全部通知','仅看未读'].map((name,i)=>btn([icon('bell'),span('grow',name),i?badge(session.notices):null],()=>{
            unread=!!i;filters();load(1);
        },'listRow'+(!!i===unread?' current':''))));
    }
    async function load(page) {
        const token=++serial;
        try {
            const data=await api('notices',{query:{page,unreadOnly:String(unread)}});
            if(!tab.isConnected||token!==serial)return;
            const all=btn('全部已读',()=>ask('全部已读','将所有系统通知标记为已读？','确认',async()=>{
                await api('readAll'); await syncInbox();filters();load(1);
            }),'subtle');
            const body=div('scroll grow cards');
            // 旧站点没有通知编号，仅在时间唯一匹配时定位。
            const matches=destination?data.filter(m=>destination.noticeId ?
                m.id===destination.noticeId : sameInstant(m.createdAt,destination.at)):[];
            let selected;
            for(const m of data) {
                const head=div('bar',span('strong trunc',m.title),el('time','',stamp(m.createdAt,true)));
                const item=div('profileCard inset',head,el('p','pre intro',m.body),m.badge?span('pill',m.badge.seriesName+' · '+m.badge.tierName):null);
                const row=div('bar',span('muted',m.sourceApplication||'系统通知'));
                const mark=m.read?null:btn('标为已读',async()=>{
                    await api('readOne',{m:m.id});
                    mark.replaceWith(span('muted','已读'));
                    await syncInbox();
                    if(!tab.isConnected || token!==serial)return;
                    filters();
                    if(unread)load(page);
                },'subtle');
                row.append(mark||span('muted','已读'));
                item.append(row);body.append(item);
                if(matches.length===1 && matches[0]===m) selected={item,mark};
            }
            if(!data.length)body.append(empty('没有更多通知','这里会显示站点发送的通知。',null,'bell'));
            if(page>1||data.length===30)body.append(pager(page,data.length===30?Infinity:page,load));
            $('body').replaceChildren(div('head bar',el('h2','',unread?'未读通知':'全部通知'),all),body);
            destination=null;
            if(selected) {
                const {item,mark}=selected;
                item.classList.add('flash');
                item.scrollIntoView({block:'center'});
                if(mark && session.active && !document.hidden) mark.click();
            }
        } catch(e){if(tab.isConnected)$('body').replaceChildren(empty('无法加载通知',e.message,btn('重试',()=>load(page),'subtle'),'bell'));}
    }
    filters();load(1);
}
function shopPage() {
    const tab=div('sideHead',sideHeading('聊天装扮')), list=div('scroll list');
    $('side').append(tab,list);
    let state='bubble', shop, rev=0;
    const pools={bubble:'聊天气泡',card:'个人卡面',avatar:'头像',draw:'典藏抽卡',history:'抽卡记录'};
    function categories() {
        list.replaceChildren(...Object.entries(pools).map(([k,v])=>btn([icon(k==='history'?'clock':'shop'),v],()=>{
            state=k;load();
        },'listRow'+(state===k?' current':''))));
    }
    function prizes(items) {
        return items.map(p=>div('detailRow',span('',p.name+' × '+p.quantity),span('gold',+p.refund?'返还 '+num(p.refund)+' 果果':'')));
    }
    function order(pool,count,skin,cost,label) {
        requireThat(Number.isSafeInteger(cost)&&cost>=0,'缺少有效报价，请刷新后重试。');
        requireThat(+shop.balance>=cost,'果果余额不足。');
        const body={kind:skin?'purchase':'draw',count,skin,pool};
        ask('确认消费',`${label}\n扣除 ${num(cost)} 果果，当前余额 ${num(shop.balance)} 果果。`,'确认支付',async()=>{
            const receipt=await deliver('checkout',null,body);
            modal('结算结果',[div('green strong',`扣除 ${num(receipt.cost)} · 返还 ${num(receipt.refund)} · 余额 ${num(receipt.balance)}`),...prizes(receipt.prizes)]);
            if(tab.isConnected)load();
        });
    }
    function drawPage() {
        const r=shop.rates, price=+r.drawPrice;
        return div('profileCard inset',el('h2','','典藏抽卡'),el('p','pre',
            `神话 ${100*r.mythic/r.scale}%　传说 ${100*r.legendary/r.scale}%\n其余奖励为种子或鱼饵。重复神话返还 ${num(r.mythicDuplicateRefund)} 果果，重复传说返还 ${num(r.legendaryDuplicateRefund)} 果果。`),
            div('actionGrid',[1,10].map(n=>btn(`${n} 抽  ·  ${num(n*price)} 果果`,()=>order('all',n,null,n*price,n+' 次典藏抽卡'),'subtle'))),
            div('listLabel','回礼池'),...prizes(shop.giftPool||[]));
    }
    async function load(page=1) {
        const id=++rev;
        categories();
        const body=div('scroll grow cards');
        try {
            if(state==='history') {
                const r=await api('history',{query:{page}});
                for(const o of r.items)body.append(div('profileCard inset',div('bar',stamp(o.createdAt,true)||'历史订单',span('gold',num(o.cost)+' 果果')),prizes(o.prizes)));
                if(!r.items.length)body.append(empty('暂无抽卡记录','这里会显示最近的抽卡记录。',null,'clock'));
                body.append(pager(+r.page,+r.totalPages,load));
            } else {
                const data=await api('shop');
                if(id!==rev||!tab.isConnected)return;
                shop=data;
                if(state==='draw')body.append(drawPage());
                else {
                    const pool=state, catalog=pool==='bubble'?shop.wardrobe:shop.personalization[pool];
                    const grid=div('skinGrid '+pool+'Grid');
                    for(const skin of catalog.skins) {
                        const preview=btn(skinSample(pool,skin),()=>previewSkin(pool,skin),'skinStage','预览'+skin.name);
                        const level=span('rarity',skin.rarity);
                        level.dataset.rarity=skin.rarity;
                        const line=div('bar skinInfo',div('grow',el('h3','trunc',skin.name),level));
                        const equipped=catalog.equipped===skin.key;
                        if(equipped)line.append(span('pill',icon('check',13),'使用中'));
                        else if(skin.owned&&pool==='bubble')line.append(btn('使用气泡',async()=>{await api('equip',{body:{key:skin.key}});load();},'subtle'));
                        else if(skin.owned || skin.price==null)line.append(span('muted',skin.owned?'已拥有':'仅限抽取'));
                        else line.append(btn(num(skin.price)+' 果果购买',()=>order(pool,1,skin.key,+skin.price,skin.name),'subtle'));
                        grid.append(div('profileCard skin'+(equipped?' equipped':''),preview,line));
                    }
                    body.append(grid);
                }
            }
            const hint=body.querySelector('.skinGrid')?span('muted','点击图案预览'):null;
            if(id===rev&&tab.isConnected)$('body').replaceChildren(div('head bar',div('row',el('h2','',pools[state]),hint),
                span('gold',shop?num(shop.balance)+' 果果':'')),body);
        } catch(e) {if(id===rev&&tab.isConnected)$('body').replaceChildren(empty('无法加载装扮',e.message,btn('重试',()=>load(page),'subtle'),'shop'));}
    }
    load();
}
