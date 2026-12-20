'use strict';
let current=null, term='', draftInput, replyBox, quote=null, opened=0, chatLoading=false;
let syncing=null, queuedInbox=null, lastRead=0, bottomId='', readTimer, watchTimer, noticeError='', tick=0;
const drafts=new Map(), mentionRead=new Set();
const self = id => Boolean(id && session.me && id===session.me.userId);
const group = c => +c.kind===1;
const otherMember = c => session.me ? c.members.find(p=>!self(p.userId)) :
    c.members.filter(p=>p.name===c.name).length===1 ? c.members.find(p=>p.name===c.name) : null;
const silenced = c => group(c) && c.members?.some(p=>self(p.userId) && Date.parse(p.silencedUntil)>Date.now());
const canSpeak = c => !c.closed && !c.blocked && !silenced(c) && (!c.adminOnly || +c.myRole>0);
const same = (c) => session.section==='chat' && c===current;

function drawList() {
    const list=$('chatList');
    if (!list) return;
    const rows=session.chats.filter(c=>(c.name+' '+c.preview).toLowerCase().includes(term.toLowerCase()));
    const contents=[];
    for (const pinned of [true,false]) {
        const filtered=rows.filter(c=>!!c.pinned===pinned);
        if (!filtered.length) continue;
        contents.push(div('listLabel row',pinned ? [icon('pin',13),'置顶会话'] : '最近消息'));
        for(const c of filtered) {
            const unread=+c.unreadMentions>0?'[有人@我] ':'';
            const title=div('bar',span('strong trunc',c.name),el('time','',stamp(c.updatedAt)));
            const bottom=div('bar',span('muted trunc',span('gold',unread),emojiParts(c.preview||'还没有消息')),
                c.muted?icon('off',14):null,badge(c.muted?c.unreadMentions:c.unread));
            contents.push(btn([avatar(c,43,group(c)),div('grow',title,bottom)],()=>openChat(c.id),
                'listRow'+(current?.id===c.id?' current':''),c.name));
        }
    }
    if (!rows.length) contents.push(div('empty',span('muted',term?'没有匹配的会话':noticeError||'暂无会话'),
        btn('发起聊天',()=>choosePeople(),'subtle')));
    list.replaceChildren(...contents);
}
function chatsPage() {
    const find=search('搜索会话或消息摘要',v=>{term=v;drawList();});
    find.lastChild.value=term;
    const head=sideHeading('消息中心',btn(icon('add',21),()=>choosePeople(),'primary add','发起聊天或创建群聊'));
    const list=div('list scroll'); list.id='chatList';
    $('side').append(div('sideHead',head,find),list);
    drawList();
    if(current) openChat(current.id);
    else $('body').append(empty('选择一个会话',noticeError||'从左侧选择联系人，或发起一段新对话。',btn('发起聊天',()=>choosePeople(),'primary')));
}
function saveDraft() {
    if(current && draftInput?.isConnected) drafts.set(current.id,{text:draftInput.value,quote,joinedSequence:current.joinedSequence});
}
function replyTo(msg) {
    if (!draftInput?.isConnected || !canSpeak(current)) return;
    quote=msg;
    replyBox.replaceChildren();
    if(msg) replyBox.append(span('trunc grow','回复 '+msg.senderName+'　',emojiParts(msg.body)),tool('close','取消引用',()=>replyTo(null)));
    replyBox.hidden=!msg;
    if(msg) draftInput.focus();
}
function insertText(text) {
    const {selectionStart:start,selectionEnd:end,maxLength}=draftInput;
    requireThat(draftInput.value.length-(end-start)+text.length<=maxLength,'消息已达到长度限制，请先删减文字。');
    draftInput.setRangeText(text,start,end,'end');
    draftInput.dispatchEvent(new Event('input'));
    draftInput.focus();
}
function mentionMenu(c) {
    const names=c.members.filter(m=>!self(m.userId));
    const insert=name=>{dismiss();insertText('@'+name+' ');};
    const rows=names.map(m=>btn([avatar(m,32),m.name,span('muted','@'+m.userName)],()=>insert(m.userName||m.name),'listRow'));
    if(+c.myRole) rows.unshift(btn('@所有人',()=>insert('所有人'),'listRow'));
    modal('提及成员',rows);
}
function quoteButton(q, c) {
    if (!q) return null;
    if(hiddenMember(c,q.senderId) && q.available && !c.expanded?.has(q.messageId))
        return btn('被引用的发言已折叠，点击查看',()=>{(c.expanded??=new Set()).add(q.messageId);drawFeed(c);},'quote trunc');
    const b=btn(q.available?[q.senderName+'　',...emojiParts(q.preview)]:'原消息不可见',()=>openChat(c.id,q.messageId),'quote trunc');
    b.disabled=!q.available;
    return b;
}
function textContent(msg) {
    const text=txt(msg.body), box=div('pre');
    const mode=superEmojis.has(text.trim())?'single':'inline';
    // 提及位置按站点原文的 UTF-16 偏移量切分，随后再将非提及部分换成图片。
    let pos=0;
    for(const m of msg.mentions||[]) {
        const start=+m.start, end=start+Number(m.length);
        if(start>=pos && end>start && end<=text.length) {
            box.append(...emojiParts(text.slice(pos,start),mode),el('mark','',text.slice(start,end)));
            pos=end;
        }
    }
    box.append(...emojiParts(text.slice(pos),mode));
    return box;
}
function messageNode(c,m) {
    if (m.recalledAt || !m.senderId || m.card?.kind==='group.silence') {
        const item=div('day pre',m.body); item.dataset.sequence=m.sequence; item.dataset.mid=m.id;
        return item;
    }
    if(hiddenMember(c,m.senderId) && !c.expanded?.has(m.id)){
        const row=btn(m.senderName+' 的发言已折叠 · 展开',()=>{
            (c.expanded??=new Set()).add(m.id);drawFeed(c);
        },'day muted');
        row.dataset.sequence=m.sequence;row.dataset.mid=m.id;
        return row;
    }
    const mine=self(m.senderId);
    const av=btn(avatar(m,38),()=>showPerson(m.senderId),'face','查看个人主页');
    const nick=group(c) && c.members.find(p=>p.userId===m.senderId)?.groupNickname;
    const byline=div('byline row',span('trunc',mine?'我':nick||m.senderName),el('time','',stamp(m.createdAt)));
    const box=div('bubble',quoteButton(m.quote,c),m.card?cardContent(c,m):textContent(m));
    if(m.card) box.classList.add('card');
    else decorateBubble(box,m.bubbleSkin,mine);
    const content=div('msgContent',byline,box);
    const interactions=div('inline');
    for(const r of m.reactions||[]) interactions.append(btn([r.emoji,txt(r.count)],()=>react(c,m,r.emoji),
        'react'+(r.mine?' mine':''),'表情回应'));
    if(+m.threadReplies) interactions.append(btn(`${m.threadReplies} 条回复 ›`,()=>thread(c,m),'link'));
    if(interactions.childElementCount) content.append(interactions);
    const node=div('msg'+(mine?' own':''),av,content,tool('more','消息操作',()=>options(c,m)));
    node.dataset.sequence=m.sequence;
    node.dataset.mid=m.id;
    box.oncontextmenu=e=>{e.preventDefault(); options(c,m);};
    return node;
}

function drawFeed(c, mode='keep', focusId=null) {
    const feed=$('feed');
    if (!feed || !same(c)) return;
    removeRecalled(c);
    const wasDown=atEnd(feed), y=feed.scrollTop, h=feed.scrollHeight;
    const items=[];
    if(c.hasOlder) items.push(btn('查看更早的消息',()=>paginate(c,true),'link'));
    const last=feed.querySelector('.msg:last-of-type')?.dataset.sequence;
    let prev=null;
    for(const m of c.messages) {
        if(!prev || new Date(m.createdAt)-new Date(prev)>900000) items.push(div('day',stamp(m.createdAt,true)));
        const node=messageNode(c,m);
        if(last && +m.sequence>+last && (mode==='auto'||mode==='latest')) {
            node.querySelector('.chat-bubble')?.setAttribute('data-arriving','');
        }
        items.push(node);
        prev=m.createdAt;
    }
    if(c.hasNewer) items.push(btn('查看后续消息',()=>paginate(c,false),'link'));
    if(!c.messages.length) items.push(div('empty',span('muted','从第一条消息开始吧。')));
    feed.replaceChildren(...items);
    if(focusId) {
        const target=[...feed.children].find(n=>n.dataset.mid===focusId);
        if(target){ target.scrollIntoView({block:'center'}); target.classList.add('flash'); }
    } else if(mode==='previous') feed.scrollTop=y+feed.scrollHeight-h;
    else if(mode==='latest'||(mode==='auto'&&wasDown)) feed.scrollTop=feed.scrollHeight;
    else feed.scrollTop=y;
    const jump=$('jump');
    jump.hidden=!c.hasNewer && (atEnd(feed)||mode==='previous');
    visibleRead();
}
function atEnd(feed){return feed.scrollHeight-feed.scrollTop-feed.clientHeight<36;}
function visibleRead() {
    clearTimeout(readTimer);
    readTimer=setTimeout(()=>{
        const c=current, feed=$('feed');
        if(!c || !feed || !same(c) || !session.active || document.hidden || $('dialog').open) return;
        const bounds=feed.getBoundingClientRect();
        let seq=0;
        for(const node of feed.children) {
            if(!node.dataset.sequence) continue;
            const r=node.getBoundingClientRect();
            if (r.bottom<=bounds.top || r.bottom>bounds.bottom+1) continue;
            seq=Math.max(seq,+node.dataset.sequence);
            const item=c.messages.find(m=>m.id===node.dataset.mid);
            if(!item || !+c.unreadMentions || mentionRead.has(item.id)) continue;
            if(item.id===c.firstUnreadMentionId || item.mentions?.some(m=>m.all||self(m.userId))) {
                mentionRead.add(item.id);
                api('mention',{c:c.id,m:item.id}).then(()=>{ if(same(c)) refreshInfo(c); })
                    .catch(()=>mentionRead.delete(item.id));
            }
        }
        if(seq>lastRead) {
            lastRead=seq;
            api('read',{c:c.id,body:{sequence:seq,includeMentions:false}}).then(()=>syncInbox())
                .catch(()=>{ if(same(c)) lastRead=0; });
        }
    },360);
}
function chatHeader(c) {
    const peer=otherMember(c), isGroup=group(c);
    const top=div('row',el('h2','trunc',c.name),isGroup?span('pill','群聊'):null,c.pinned?icon('pin',15):null,c.muted?icon('off',15):null);
    const status=c.closed?'已关闭':c.blocked?'已屏蔽':isGroup ? c.members.length+' 位成员'+(c.adminOnly?' · 仅管理员发言':'') :
        peer?.userName?'@'+peer.userName:'私聊';
    const av=btn(avatar(isGroup?c:peer,42,isGroup),()=>isGroup||!peer?manageChat(c):showPerson(peer.userId),'face','查看资料');
    return div('bar head',av,div('grow',top,div('muted',status)),
        +c.unreadMentions?btn(`@我  ${c.unreadMentions}`,()=>openChat(c.id,c.firstUnreadMentionId),'subtle'):null,
        tool('search','在已加载记录中搜索',()=>searchLoaded(c)),
        tool('more',isGroup?'群聊设置':'会话设置',()=>manageChat(c)));
}
function composer(c) {
    if(!canSpeak(c)) return div('noticeLine',c.closed?'会话已关闭':c.blocked?'已屏蔽。可在会话设置中解除。':silenced(c)?'当前处于群内禁言期间。':'当前仅管理员可以发言。');
    const face=tool('smile','插入表情',()=>emojiPanel(c));
    const draft=drafts.get(c.id);
    draftInput=input('发消息…',2000,draft?.text||'','textarea');
    draftInput.onkeydown=e=>{
        if(e.key==='Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send.click(); }
    };
    quote=null;
    replyBox=div('row muted');
    replyBox.hidden=true;
    const send=btn(['发送',icon('send',16)],()=>sendText(c),'primary');
    const tools=div('tools',face,group(c)?btn('@',()=>mentionMenu(c),'tool at','提及成员'):null,
        btn([icon('packet',17),'红包'],()=>packet(c),'link red'),
        group(c)?btn([icon('poll',17),'投票'],()=>pollForm(c),'link'):null,
        btn([icon('share',17),'分享'],()=>shareForm(c),'link'),...mediaTools(c));
    const box=div('compose',replyBox,tools,draftPreview(draftInput),draftInput,
        div('bar',span('muted','Enter 发送，Shift + Enter 换行'),send));
    attachFiles(c,box,draftInput);
    if(draft?.quote) requestAnimationFrame(()=>{if(same(c))replyTo(draft.quote);});
    return box;
}
async function openChat(id,focusId=null,destination=null) {
    if (!id) return;
    saveDraft();
    const token=++opened;
    if(session.section!=='chat') {
        current=null;
        section('chat');
    }
    current=null;
    chatLoading=true;
    const revision=session.revision;
    $('body').replaceChildren(div('empty muted','正在读取会话…'));
    try {
        const c=await api(focusId?'context':'chat',{c:id,m:focusId,query:focusId?{}:{take:40}});
        if(token!==opened || revision!==session.revision) return;
        requireThat(c?.id===id && Array.isArray(c.messages),'会话数据不完整，请重试。');
        if(destination) {
            const match=c.messages.find(m=>sameInstant(m.createdAt,destination.at));
            focusId=(destination.mention && c.firstUnreadMentionId) || match?.id || c.messages.at(-1)?.id;
            if(focusId && !c.messages.some(m=>m.id===focusId)) return openChat(id,focusId);
        }
        c.recalled=new Map();
        c.recallCursor='0';
        const prior=drafts.get(c.id);
        if(prior && (String(prior.joinedSequence)!==String(c.joinedSequence)
            || prior.quote && !c.messages.some(m=>m.id===prior.quote.id && !m.recalledAt))) prior.quote=null;
        current=c;
        lastRead=+(c.members.find(m=>self(m.userId))?.lastReadSequence||0);
        const feed=div('feed scroll'); feed.id='feed';
        const jump=btn('回到最新 ↓',()=> c.hasNewer?openChat(c.id):feed.scrollTop=feed.scrollHeight,'moreMessages');
        jump.id='jump';
        feed.onscroll=()=>{if(atEnd(feed)&&!c.hasNewer)jump.hidden=true;visibleRead();};
        c.writable=canSpeak(c);
        $('body').replaceChildren(chatHeader(c),feed,composer(c),jump);
        drawList();
        drawFeed(c,'latest',focusId);
    } catch(e) {
        if(token===opened && revision===session.revision) $('body').replaceChildren(empty('未能打开会话',e.message,btn('重试',()=>openChat(id),'subtle')));
    } finally { if(token===opened) chatLoading=false; }
}
async function paginate(c,back) {
    const seq=back?c.messages[0]?.sequence:c.messages.at(-1)?.sequence;
    if(seq==null || c.loading) return;
    c.loading=true;
    try {
        const result=await api('chat',{c:c.id,query:{[back?'before':'after']:seq,take:40}});
        if(!same(c))return;
        if(String(result.joinedSequence)!==String(c.joinedSequence))return openChat(c.id);
        const ids=new Set(c.messages.map(m=>m.id));
        const extra=result.messages.filter(m=>!ids.has(m.id));
        if (back) { c.hasOlder=result.hasOlder; c.messages.unshift(...extra); }
        else { c.hasNewer=result.hasNewer; c.messages.push(...extra); }
        drawFeed(c,back?'previous':'keep');
    } finally { c.loading=false; }
}
async function refreshInfo(c, force=false) {
    if(!same(c) || c.refreshing || c.loading) return;
    c.refreshing=true;
    try {
        const last=c.messages.at(-1);
        const r=await api('chat',{c:c.id,query:last?{after:last.sequence,take:40}:{take:40}});
        if(!same(c) || c.loading) return;
        if(String(r.joinedSequence)!==String(c.joinedSequence) ||
            ['closed','adminOnly','myRole','blocked'].some(k=>r[k]!==c[k])) return openChat(c.id);
        if(canSpeak(r)!==c.writable)return openChat(c.id);
        const visibility=v=>JSON.stringify([v.hiddenSenderIds,v.members.map(p=>[p.userId,p.hiddenByMe,p.groupNickname])]);
        const memberChanges=visibility(c)!==visibility(r);
        const prior=JSON.stringify([c.name,c.members.length,c.unreadMentions,c.firstUnreadMentionId,c.pinned,c.muted]);
        for(const k of ['name','members','unreadMentions','firstUnreadMentionId','pinned','muted']) c[k]=r[k];
        if(memberChanges){
            c.hiddenSenderIds=r.hiddenSenderIds;
            c.expanded?.clear();
            drawFeed(c);
        }
        if(prior!==JSON.stringify([c.name,c.members.length,c.unreadMentions,c.firstUnreadMentionId,c.pinned,c.muted]))
            $('body').firstChild.replaceWith(chatHeader(c));
        if(c.hasNewer) { if(force) await openChat(c.id); return; }
        const ids=new Set(c.messages.map(m=>m.id));
        const extra=r.messages.filter(m=>!ids.has(m.id));
        if(extra.length) {
            c.messages.push(...extra);
            c.hasNewer=r.hasNewer;
            drawFeed(c,force?'latest':'auto');
        }
    } finally { c.refreshing=false; }
}
async function refreshItems(c,m=null) {
    if(!same(c)) return;
    const ids=[...$('feed').children].filter(n=>n.dataset.mid && n.offsetTop+n.offsetHeight>=$('feed').scrollTop
        && n.offsetTop<=$('feed').scrollTop+$('feed').clientHeight).map(n=>n.dataset.mid).slice(-40);
    if(!m&&!ids.length)return;
    const latest=m?[await api('item',{c:c.id,m:m.id})]:await api('messages',{c:c.id,query:{ids:ids.join(',')}});
    if(!same(c))return;
    let changed=false;
    for(const item of latest) {
        const i=c.messages.findIndex(old=>old.id===item.id);
        if(i>=0 && JSON.stringify(c.messages[i])!==JSON.stringify(item)) {c.messages[i]=item;changed=true;}
    }
    if(changed)drawFeed(c,'auto');
    if(m) return latest[0];
}
// 撤回按修订号排序，与原消息序号无关。迟到的历史页也不能恢复原文。
function removeRecalled(c) {
    if(!c.recalled?.size)return;
    for(let i=0;i<c.messages.length;i++) {
        const m=c.messages[i], mark=c.recalled.get(m.id);
        if(mark) {
            c.messages[i]={id:m.id,sequence:m.sequence,createdAt:m.createdAt,
                recalledAt:mark.recalledAt||true,body:mark.body||'消息已撤回'};
        } else if(m.quote && c.recalled.has(m.quote.messageId)) {
            m.quote={messageId:m.quote.messageId,available:false};
        }
    }
    if(same(c) && quote && c.recalled.has(quote.id))replyTo(null);
    const draft=drafts.get(c.id);
    if(draft?.quote && c.recalled.has(draft.quote.id))draft.quote=null;
}
async function syncRecalls(c,summary) {
    if(!summary || !same(c))return;
    if(String(summary.joinedSequence)!==String(c.joinedSequence))return openChat(c.id);
    const target=BigInt(summary.recallRevision||0);
    while(same(c) && BigInt(c.recallCursor)<target) {
        const changes=await api('recalls',{c:c.id,query:{after:c.recallCursor}});
        if(!same(c) || !changes.length)return;
        const before=c.recallCursor;
        for(const mark of changes) {
            if(!mark.messageId || BigInt(mark.revision)<=BigInt(c.recallCursor))continue;
            c.recalled.set(mark.messageId,mark);
            c.recallCursor=String(mark.revision);
        }
        if(c.recallCursor===before)return;
        removeRecalled(c);
        // 群聊首次打开会补读历史撤回。关闭可能展示原文的弹窗，保留独立生成的战报和附件。
        const dialog=$('dialog');
        if(dialog.open && !dialog.querySelector('.modalbody')?.independentOfHistory)dismiss();
        drawFeed(c);
    }
}

const pendingSends=new Map(), inFlight=new Set();
// 只有确定结果才移除原请求，断线后连同入群序号和确认金额原样重试。
async function deliver(op,c,body,confirmed=null) {
    const key=JSON.stringify([op,c,body]);
    requireThat(!inFlight.has(key),'正在等待本次操作的回执。');
    if(!pendingSends.has(key)) {
        const target=confirmed || c && (current?.id===c?current:session.chats.find(row=>row.id===c));
        const request={...body,operationId:nonce()};
        if(target && group(target) && +target.joinedSequence>0)
            request.expectedJoinedSequence=target.joinedSequence;
        pendingSends.set(key,request);
    }
    inFlight.add(key);
    try {
        const data=await api(op,{c,body:pendingSends.get(key)});
        pendingSends.delete(key);
        if(op==='send' && current?.id===c)current.sentReceipt=data;
        return data;
    } catch(err) {
        if(err.code==='membership-changed') {
            pendingSends.delete(key);
            await syncInbox();
            throw Object.assign(new Error('入群信息已变化，请刷新会话并重新确认。'),{code:err.code});
        }
        if(err.code==='membership-lost')throw new Error('已无法访问该群，原请求仍待核对。');
        if(err.code==='member-silenced' && current?.id===c) {
            await refreshInfo(current).catch(()=>{});
            throw new Error('当前已被禁言，请在群聊设置中查看截止时间。');
        }
        throw err;
    } finally { inFlight.delete(key); }
}
function afterSend(c) {
    syncInbox();
    if(same(c)) {
        replyTo(null);
        if(c.hasNewer) openChat(c.id);
        else refreshInfo(c,true).catch(fail);
    }
}
async function sendText(c) {
    const editor=draftInput, body=editor.value;
    if(!same(c)||!body.trim())return;
    await deliver('send',c.id,{body,replyToMessageId:quote?.id||null});
    if(editor.value===body) {
        editor.value='';
        editor.dispatchEvent(new Event('input'));
        if(drafts.get(c.id)?.text===body)drafts.delete(c.id);
    }
    afterSend(c);
    editor.focus();
}

function syncInbox() {
    if(!session.active)return Promise.resolve();
    // 写入后的核对必须等待下一次读取，不能使用写入前已经发出的请求。
    if(syncing) {
        if(!queuedInbox) queuedInbox=syncing.then(()=>{
            queuedInbox=null;
            return syncInbox();
        });
        return queuedInbox;
    }
    syncing=fetchInbox().finally(()=>{syncing=null;});
    return syncing;
}
async function fetchInbox() {
    try {
        const data=await api('inbox',{query:{take:200}});
        const changed=noticeError || JSON.stringify(data.conversations)!==JSON.stringify(session.chats);
        session.chats=data.conversations;
        updateNoticeSummary(data);
        noticeError='';
        if(changed)drawList();
        if(current && same(current))await syncRecalls(current,session.chats.find(row=>row.id===current.id));
        return data;
    } catch(err) {
        if(err.retryAfter)session.resumeAt=Date.now()+1000*err.retryAfter;
        if(!noticeError) {
            noticeError=err.message;
            if(session.section==='chat') notify(err.message);
            drawList();
        }
    }
}
async function resume() {
    clearTimeout(watchTimer);
    if(!session.active) return;
    if(session.resumeAt>Date.now()) {
        watchTimer=setTimeout(resume,session.resumeAt-Date.now());
        return;
    }
    if(!session.me && !session.tried) {
        session.tried=true;
        api('me').then(me=>{
            session.me=me;bindTabs();
            if(current&&same(current)) {drawFeed(current);$('body').firstChild.replaceWith(chatHeader(current));}
        }).catch(()=>{});
    }
    if(!session.revision) section('chat',true);
    if(!noticeError || tick%12===0) await syncInbox();
    if(session.active && current && same(current) && !chatLoading && !$('dialog').open) {
        try {
            await refreshInfo(current);
            if(current && ++tick%4===0) await refreshItems(current);
            if(session.active)visibleRead();
        } catch(err) { if(!noticeError)notify(err.message); }
    } else tick++;
    clearTimeout(watchTimer);
    if(session.active) watchTimer=setTimeout(resume,session.section==='chat'?4500:15000);
}
port.postMessage({event:'ready'});
