'use strict';
const $ = (id) => document.getElementById(id);
const port = window.chrome.webview;
const session = { active:false, me:null, section:'chat', chats:[], badges:0, notices:0, signed:false };
const requests = new Map();
let serial = 0, toastTimer;

function api(action, args = {}) {
    return new Promise((resolve, reject) => {
        const id = String(++serial);
        requests.set(id, {resolve, reject});
        port.postMessage({event:'request', action, args, id});
    });
}
port.addEventListener('message', ({data:r}) => {
    if (r.sprites) {session.sprites=r.sprites;return;}
    if (r.dark !== undefined) document.documentElement.classList.toggle('dark', r.dark);
    if (r.active !== undefined) {
        session.active = r.active;
        if (r.active && typeof resume === 'function') resume();
        return;
    }
    if (r.openMessage) {
        if(r.openMessage.gameShare)openGameShare(r.openMessage.gameShare).catch(fail);
        else visitNotification(r.openMessage);
        return;
    }
    if (r.uploadProgress) { showUploadProgress(r.uploadProgress);return; }
    const task = requests.get(r.id);
    if (!task) return;
    requests.delete(r.id);
    if (r.error) task.reject(Object.assign(new Error(r.error), {login:r.login,code:r.code,retryAfter:r.retryAfter}));
    else task.resolve(r.data);
});

const icons = {
    chat:'M4 4h16a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H9l-5 4v-4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M7 10h10M7 14h6',
    people:'M2 20v-1a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v1M13 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M17 4a4 4 0 0 1 0 7m1 3a5 5 0 0 1 4 5v1',
    bell:'M18 9a6 6 0 0 0-12 0c0 6-3 6-3 8h18c0-2-3-2-3-8M10 20q2 3 4 0M12 2v1',
    settings:'M10 2h4l.7 2.7 1.6.9L19 5l2 3.5-2 2v3l2 2-2 3.5-2.7-.6-1.6.9L14 22h-4l-.7-2.7-1.6-.9L5 19l-2-3.5 2-2v-3l-2-2L5 5l2.7.6 1.6-.9ZM15.2 12a3.2 3.2 0 1 1-6.4 0 3.2 3.2 0 1 1 6.4 0',
    audio:'M3 9h4l5-4v14l-5-4H3ZM16 9a5 5 0 0 1 0 6M19 6a9 9 0 0 1 0 12',
    shop:'M8 3 2 6l2 6 3-1v10h10V11l3 1 2-6-6-3Q12 10 8 3Z',
    add:'M5 12h14M12 5v14', search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0m-2 5 6 6',
    more:'M5 12h.1m6.9 0h.1m6.9 0h.1', off:'M4 4l16 16M9 4a6 6 0 0 1 9 5l1 4m-13-4c0 6-3 6-3 8h12m-5 3q2 3 4 0',
    pin:'M9 3h6m-5 0-1 8-3 4h12l-3-4-1-8m-2 12v7',
    smile:'M22 12A10 10 0 1 1 2 12a10 10 0 1 1 20 0M8 14q4 5 8 0M9 9h.1m5.9 0h.1',
    packet:'M4 3h16v18H4ZM4 7q8 7 16 0M14 11a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
    poll:'M4 4v16h16M9 15v-5m5 5V5m5 10v-3',
    share:'M14 4l8 7-8 7v-4Q6 13 2 20 3 8 14 8Z',
    send:'M3 3l19 9-19 9 3-9Zm3 9h15',
    close:'M5 5l14 14m0-14L5 19', back:'M20 12H4m7 7-7-7 7-7',
    reply:'M10 5l-7 7 7 7v-4q8-2 11 4-1-11-11-10Z',
    mail:'M2 5h20v14H2ZM2 6l10 7L22 6',
    phone:'M4 3h5l1 5-3 2q2 5 7 7l2-3 5 1v5C11 23 1 13 4 3Z',
    place:'M12 22q-8-7-8-12a8 8 0 1 1 16 0q0 5-8 12ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
    refresh:'M20 9a8 8 0 1 0 0 6m0-12v6h-6', check:'M4 12l5 5L20 6',
    clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
};
function el(tag, cls='', ...children) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    node.append(...children.flat(2).filter(v => v !== null && v !== undefined && v !== false));
    return node;
}
const div = (cls,...kids) => el('div',cls,...kids);
const span = (cls,...kids) => el('span',cls,...kids);
const txt = (s) => String(s ?? '');
const num = n => Number(n||0).toLocaleString('zh-CN');
function icon(key, size=19) {
    const node = span('icon');
    node.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${key==='more'?3.4:1.8}" stroke-linecap="round" stroke-linejoin="round"><path d="${icons[key]}"/></svg>`;
    return node;
}
function notify(message) {
    const box = $('toast');
    ($('dialog').open ? $('dialog') : document.body).append(box);
    box.textContent = message;
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(()=>box.hidden=true, 3800);
}
function fail(err) {
    if(err.login) {
        session.signed=false;
        ask('登录站点',err.message+' 登录后请重新确认操作。','登录',()=>signIn(()=>{}));
        return;
    }
    notify(err.message || '请求没有完成，请稍后重试。');
}
function btn(label, fn, cls='', title='') {
    const node = el('button', cls, label);
    node.type='button';
    if (title) { node.title = title; node.setAttribute('aria-label',title); }
    node.onclick=async e=>{
        if (node.disabled || node.dataset.busy) return;
        node.dataset.busy='1';
        try { await fn(e); } catch (err) { fail(err); }
        finally { delete node.dataset.busy; }
    };
    return node;
}
const tool = (key,title,fn) => btn(icon(key), fn,'tool',title);
function hash(key) {
    let k=0;
    for (const ch of txt(key)) k=(k*31+ch.codePointAt(0))>>>0;
    return k;
}
const stamp = (val, full=false) => {
    if(!val) return '';
    const t = new Date(val);
    if(isNaN(t)) return '';
    const local = new Date(+t+8*3600000).toISOString();
    const today = new Date(Date.now()+8*3600000).toISOString().slice(0,10);
    return (full || local.slice(0,10)!==today ? local.slice(5,10).replace('-','/')+' ' : '') + local.slice(11,16);
};
function badge(n) {return n>0 ? span('badge', n>99?'99+':n) : null;}
function field(name, node) { return el('label','field',span('',name),node); }
function input(hint='', limit=100, value='', type='text') {
    const node = el(type==='textarea'?'textarea':'input');
    if(type!=='textarea') node.type=type;
    node.placeholder=hint; node.maxLength=limit; node.value=value;
    return node;
}
function select(options, current) {
    const node=el('select');
    for(const [k,v] of Object.entries(options)) node.add(new Option(v,k));
    if(current!==undefined) node.value=current;
    return node;
}
function search(hint, fn) {
    const node=input(hint);
    node.type='search';
    let timer;
    node.oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>fn(node.value.trim()),240);};
    node.onkeydown=e=>{ if(e.key==='Enter'&&!e.isComposing){clearTimeout(timer);fn(node.value.trim());} };
    return div('search',icon('search',17),node);
}
function empty(title, hint, action=null, glyph='chat') {
    return div('empty',div('bigIcon',icon(glyph,32)),el('h2','',title),span('muted',hint),action);
}
function pager(page,total, go) {
    const prev=btn('上一页',()=>go(page-1),'subtle'), next=btn('下一页',()=>go(page+1),'subtle');
    prev.disabled=page<=1; next.disabled=page>=total;
    return div('pager',prev,span('muted',total===Infinity?`第 ${page} 页`:`${page} / ${total||1}`),next);
}
let dialogToken=0, saving=false;
function dismiss() {
    const d=$('dialog');
    d.cleanup?.();
    d.cleanup=null;
    dialogToken++;
    document.body.append($('toast'));
    d.close();
    d.replaceChildren();
}
function modal(title, content, submit, action, danger=false) {
    const d=$('dialog');
    d.cleanup?.();
    d.cleanup=null;
    document.body.append($('toast'));
    const token=++dialogToken;
    const head=div('bar',el('h2','',title),tool('close','关闭',dismiss));
    const body=div('modalbody scroll',content);
    d.replaceChildren(head,body);
    if(submit) {
        const ok=btn(submit,async()=>{
            if (saving) return;
            saving=true;
            ok.disabled=true;
            try {
                const close=await action();
                if (close!==false && token===dialogToken) dismiss();
            } finally { saving=false; ok.disabled=false; }
        },danger?'danger':'primary');
        d.append(div('buttons',btn('取消',dismiss,'subtle'),ok));
    }
    if(!d.open)d.showModal();
    body.scrollTop=0;
    return body;
}
$('dialog').oncancel=e=>{e.preventDefault();dismiss();};
const ask=(title,message,submit,action,danger=false)=>modal(title,el('p','pre',message),submit,action,danger);
const nonce=()=>crypto.randomUUID().replaceAll('-','');
function requireThat(value, message) { if(!value) throw new Error(message); }
function bindTabs() {
    const links = [
        ['chat','chat','消息',Math.max(0,session.badges-(session.includedNotices??session.notices))],
        ['people','people','通讯录',0],['notices','bell','通知',session.notices],['shop','shop','装扮',0]
    ];
    $('rail').replaceChildren(avatar(session.me||{avatarKey:'sprout'},40),
        ...links.map(([k,glyph,title,n])=>btn([icon(glyph,22),span('',title),badge(n)],()=>section(k),
            'railbtn'+(session.section===k?' selected':''),title)),
        div('spacer'),tool('refresh','刷新当前页',async()=>{
            if(session.section==='chat'||session.section==='notices')await syncInbox();
            section(session.section,true);
        }));
}
function section(key,refresh=false) {
    if (session.section===key && !refresh) return;
    saveDraft();
    session.refreshNotices=null;
    session.section=key;
    session.revision=(session.revision||0)+1;
    bindTabs();
    $('side').replaceChildren();
    $('body').replaceChildren();
    ({chat:chatsPage,people:directoryPage,notices:noticePage,shop:shopPage})[key]();
}
