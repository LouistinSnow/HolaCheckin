'use strict';

// 首次撤回以站点时间判断。网络中断时先读同一消息，绝不补发一次写请求。
function recallable(c,m,now=Date.now()) {
    const age=now-Date.parse(m.createdAt);
    return self(m.senderId) && canSpeak(c) && !m.recalledAt && age>=0 && age<180000 &&
        !['chat.red-packet','group.silence'].includes(m.card?.kind);
}
async function recallMessage(c,m) {
    requireThat(same(c) && recallable(c,m),'已超过撤回时间或没有发言权限。');
    let mark;
    try {
        mark=await api('recall',{c:c.id,m:m.id});
    } catch(err) {
        if(err.retryAfter)throw err;
        mark=await api('item',{c:c.id,m:m.id}).catch(()=>null);
        if(!mark?.recalledAt)throw err;
    }
    requireThat(mark.id===m.id && mark.recalledAt,'请刷新核对撤回结果。');
    if(!same(c))return;
    c.recalled.set(m.id,mark);
    removeRecalled(c);
    drawFeed(c);
    syncInbox();
}
const bundleKinds=new Set(['group.poll','chat.red-packet','farm.visit','fishing.catch','drawing.invite',
    'drawing.artwork','bird.challenge','orchard.challenge','snake.challenge','minesweeper.challenge']);
function bundleEligible(m,now=Date.now()) {
    if(!m?.senderId || !m.id || m.recalledAt || (m.card && (+m.card.version!==1 || !bundleKinds.has(m.card.kind))))return false;
    const limit=new Date(now), day=limit.getUTCDate();
    limit.setUTCMonth(limit.getUTCMonth()-6,1);
    const last=new Date(Date.UTC(limit.getUTCFullYear(),limit.getUTCMonth()+1,0)).getUTCDate();
    limit.setUTCDate(Math.min(day,last));
    return Date.parse(m.createdAt)>=+limit;
}
function selectedMessages(c,source,ids) {
    requireThat(c.id===source && ids.length>=1 && ids.length<=20 && new Set(ids).size===ids.length,
        '请在同一会话选择 1 至 20 条不同的消息。');
    const byId=new Map(c.messages.map(m=>[m.id,m]));
    const rows=ids.map(id=>byId.get(id));
    requireThat(rows.every(m=>bundleEligible(m) && (!m.conversationId || m.conversationId===source)
        && !c.recalled?.has(m.id)),'消息不可用、已撤回或不支持合并，请重新选择。');
    return rows.sort((a,b)=>Number(BigInt(a.sequence)-BigInt(b.sequence)));
}
function bundleRows(items) {
    return div('bundleRows',items.map(item=>{
        const kind=item.cardKind||item.card?.kind;
        return div('bundleItem',div('row',avatar(item,28),span('grow trunc strong',item.senderName),
            el('time','',stamp(item.createdAt,true))),
            div('row',kind && gameKinds.has(kind)?gameArt(kind,item.card?.data||{},item.body):null,
                div('grow pre',emojiParts(item.body||cardNames[kind]||'消息卡片'),
                    (Array.isArray(item.details)?item.details:[]).map(line=>div('muted pre',txt(line))))));
    }));
}
function bundleCard(m) {
    const items=Array.isArray(m.card.data?.items)?m.card.data.items.filter(Boolean).slice(0,20):[];
    return btn([span('strong green',m.body||'聊天记录'),...items.slice(0,3).map(x=>span('trunc',x.senderName+'　',emojiParts(x.body))),
        span('muted',`共 ${items.length} 条　查看记录 ›`)],()=>modal('聊天记录 · 只读',bundleRows(items)),'record');
}
function chooseBundle(c,m) {
    const ids=new Set([m.id]), counter=span('green strong'), list=div('scroll results');
    const update=()=>counter.textContent=`已选 ${ids.size} / 20 条`;
    for(const row of c.messages) {
        if(!bundleEligible(row) || (hiddenMember(c,row.senderId) && !c.expanded?.has(row.id)))continue;
        const check=el('input');check.type='checkbox';check.checked=ids.has(row.id);
        const option=el('label','row bundleItem',check,div('grow',div('bar',span('strong trunc',row.senderName),
            el('time','',stamp(row.createdAt,true))),div('pre',emojiParts(row.body||cardNames[row.card?.kind]))));
        check.onchange=()=>{
            if(check.checked && ids.size>=20){check.checked=false;notify('一次最多选择 20 条。');return;}
            if(check.checked)ids.add(row.id);else ids.delete(row.id);
            update();
        };
        list.append(option);
    }
    update();
    modal('合并转发',[counter,div('muted','仅列出已加载且支持合并的消息，转发后为只读副本。'),list],
        '预览并选会话',()=>{
            const rows=selectedMessages(c,c.id,[...ids]);
            chooseTarget('合并转发',bundleRows(rows),async(target,note)=>{
                requireThat(same(c),'请重新打开来源会话。');
                const messageIds=selectedMessages(c,c.id,[...ids]).map(r=>r.id);
                await deliver('bundle',target.id,{sourceConversationId:c.id,messageIds,note},target);
            });
        });
}

// 选择目标后重新读取详情，确认框绑定这一次入群序号，原样重试时仍用原请求。
function chooseTarget(title,preview,send,picture=false) {
    const note=input(picture?'可选，作为图片配文':'可选，将随卡片另发一条文字消息',2000);
    const list=div('scroll results'), chosen=div('muted','选择一个私聊或群聊。');
    let target,revision=0;
    function render(term='') {
        const rows=session.chats.filter(c=>!c.closed && !c.blocked && c.name.toLowerCase().includes(term.toLowerCase()));
        list.replaceChildren(...rows.map(c=>btn([avatar(c,30,group(c)),span('grow trunc',c.name),
            span('muted',group(c)?'群聊':'私聊')],async()=>{
            const request=++revision;
            target=null;
            chosen.textContent='正在核对发言权限…';
            let info;
            try {info=await api('chat',{c:c.id,query:{take:1}});}
            catch(e){if(request===revision)chosen.textContent='读取失败，请重新选择会话。';throw e;}
            if(request!==revision || !list.isConnected)return;
            chosen.textContent='当前会话无法发送消息。';
            requireThat(info.id===c.id && canSpeak(info) && (!group(info)||+info.joinedSequence>0),chosen.textContent);
            target=info;
            chosen.replaceChildren(span('green strong','发送给「'+info.name+'」'));
            render(term);
        },'listRow'+(target?.id===c.id?' current':''))));
        if(!rows.length)list.append(span('muted','没有可用会话，请先在消息中心发起聊天。'));
    }
    const body=modal(title,[div('sharePreview scroll',preview),search('搜索会话',render),list,chosen,field('附言',note)],
        picture?'下一步':'确认发送',async()=>{
            requireThat(target && session.active,'请在前台选择有效会话。');
            const dest=target;
            try {await send(dest,note.value.trim()||null);}
            catch(err){
                if(/入群信息/.test(err.message)){target=null;chosen.textContent=err.message;render();}
                throw err;
            }
            // 图片这一步只是准备预览，发送成功后由附件流程刷新会话。
            if(picture)return;
            if(body.isConnected) {
                dismiss();
                await openChat(dest.id);
                notify('已发送至「'+dest.name+'」');
            }
            syncInbox();
        });
    body.independentOfHistory=picture;
    render();
}
function hiddenMember(c,id) {
    return id && (c.hiddenSenderIds?.includes(id) || c.members?.some(p=>p.userId===id && p.hiddenByMe));
}
function memberActions(c,p) {
    const mine=self(p.userId), higher=+c.myRole>+p.role && !mine;
    return {nickname:mine||higher,hide:!mine && !!session.me,silence:higher && !!session.me};
}
function addMemberSettings(c,p,choices) {
    if(!group(c)||c.closed||p.settingsVersion==null||!p.joinedSequence)return;
    const rights=memberActions(c,p);
    const change=async(action,value)=>{
        requireThat(same(c) && memberActions(c,p)[action],'成员权限已变化，请重新打开群聊。');
        const body={action,value,joinedSequence:p.joinedSequence,version:p.settingsVersion};
        let error;
        try {await api('member',{c:c.id,u:p.userId,body});}
        catch(e){error=e;}
        if(!same(c))return;
        dismiss();
        await openChat(c.id);
        const fresh=current?.id===c.id && current.members.find(x=>x.userId===p.userId);
        if(!fresh || String(fresh.joinedSequence)!==String(p.joinedSequence) || error?.code==='group-member-changed') {
            notify('成员或版本已变化，请重新打开设置确认。');return;
        }
        if(error) {notify(error.message+' 已刷新，请核对设置后再操作。');return;}
        const updated=action==='hide'?!!fresh.hiddenByMe===(value==='true'):
            action==='nickname'?(fresh.groupNickname||'')===value:
            (Date.parse(fresh.silencedUntil)>Date.now())===(value!=='off');
        notify(updated?'成员设置已更新。':'站点状态与提交内容不一致，请重新核对。');
    };
    if(rights.nickname)choices.append(btn('修改群昵称',()=>{
        const name=input('留空恢复账号显示名',24,p.groupNickname||'');
        modal('修改群昵称',field(p.name,name),'保存',()=>change('nickname',name.value.trim()));
    }));
    if(rights.hide)choices.append(btn(p.hiddenByMe?'恢复发言显示':'仅我折叠发言',()=>change('hide',String(!p.hiddenByMe))));
    if(rights.silence)choices.append(btn('设置禁言',()=>{
        const duration=select({10:'10 分钟',60:'1 小时',1440:'1 天',10080:'7 天',forever:'长期禁言',off:'解除禁言'});
        modal('设置禁言',field(p.name,duration),'确认更改',()=>change('silence',duration.value),true);
    },'warn'));
}
