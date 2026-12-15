'use strict';
const states={none:'未设置', working:'工作中', busy:'忙碌', meeting:'会议中', leave:'请假中', off:'休息中'};
let directorySearch='', directoryStatus='', directoryPageNo=1, memberId=null;
function statusTag(p) {
    const code=Object.hasOwn(states,p.status)?p.status:'none';
    return span('status '+code,span('dot'),states[code]);
}
async function startDirect(userId) {
    const id=await api('private',{body:{otherId:userId}});
    if($('dialog').open)dismiss();
    syncInbox();
    await openChat(id);
}
function choosePeople(kind='direct', conversation=null) {
    const selected=new Map();
    const newGroup=kind==='group', invite=kind==='invite';
    const name=input('群名称',80);
    const results=div('scroll results',span('muted','输入姓名或账号，查找可聊天的成员。'));
    const chips=div('inline');
    function mark(user,node) {
        if(selected.has(user.id)) { selected.delete(user.id); node.classList.remove('current'); }
        else { selected.set(user.id,user.name); node.classList.add('current'); }
        chips.replaceChildren(...[...selected].map(([id,n])=>btn([n,icon('close',13)],()=>{
            selected.delete(id);
            chips.replaceChildren(...[...chips.children].filter(k=>k.textContent!==n));
            find('');
        },'pill')));
    }
    let generation=0;
    async function find(term) {
        const rev=++generation;
        if(!term){results.replaceChildren(span('muted','请输入姓名或账号。'));return;}
        try {
            const users=await api('search',{query:{search:term}});
            if (rev!==generation)return;
            results.replaceChildren();
            for (const u of users.filter(u=>!conversation?.members.some(p=>p.userId===u.id))) {
                const row=btn([avatar(u,36),span('grow trunc',u.name),span('muted','@'+u.userName)],()=>{
                    if(newGroup)return mark(u,row);
                    if(invite)return groupAction(conversation,'invite',u.id);
                    return startDirect(u.id);
                },'listRow'+(selected.has(u.id)?' current':''));
                results.append(row);
            }
            if (!results.childElementCount)results.append(span('muted','没有匹配的可选成员。'));
        } catch(e) { results.textContent=e.message; }
    }
    const findBox=search('姓名或账号',find);
    const content=[newGroup?field('群聊名称',name):null,
        kind==='direct'?btn([icon('people'),'创建群聊'],()=>choosePeople('group'),'subtle wide'):null,
        findBox,chips,results];
    modal(invite?'邀请成员':newGroup?'创建群聊':'发起聊天',content,newGroup?'创建群聊':null,async()=>{
        requireThat(name.value.trim()&&selected.size>0&&selected.size<=49,'请填写群名并选择 1 至 49 位成员。');
        const id=await api('group',{body:{name:name.value.trim(),invited:[...selected.keys()]}});
        syncInbox();await openChat(id);
    });
    (newGroup?name:findBox.lastChild).focus();
}

async function signIn(next) {
    if(!session.me)session.me=await api('me');
    await api('signin');
    session.signed=true;
    next();
}
function loginPane(next, message='') {
    return empty('登录站点查看通讯录',message||'站内通讯录和成员主页需要网页登录。请使用与个人令牌相同的账号。',
        div('row',btn('登录站点',()=>signIn(next),'primary'),btn('搜索聊天用户',()=>choosePeople(),'subtle')),'people');
}
function directoryPage(selected=null) {
    memberId=selected;
    const rev=session.revision;
    const find=search('姓名、邮箱、电话或地点',s=>{directorySearch=s;load(1);});
    find.lastChild.value=directorySearch;
    const status=select({'':'全部状态',...states},directoryStatus);
    status.onchange=()=>{directoryStatus=status.value;load(1);};
    const filters=div('filters',find,status);
    const back=btn([icon('back',16),'返回通讯录'],()=>directoryPage(),'link');
    const sideTitle=el('h1','','通讯录');
    const head=div('sideHead',div('bar',sideTitle,tool('add','发起聊天',()=>choosePeople())),filters);
    const side=div('list scroll'),foot=div('');
    $('side').replaceChildren(head,side,foot);
    let revision=0;
    function renderCard(person) {
        return btn([avatar(person,50),div('grow',div('bar',span('strong trunc',person.displayName),statusTag(person)),
            div('trunc muted','@'+person.userName),div('muted trunc',person.officeLocation||person.bio||'暂无办公地点'))],
            ()=>profile(person.userId),'person');
    }
    function login(msg) {
        session.signed=false;
        side.replaceChildren(btn([icon('search',17),'搜索聊天用户'],()=>choosePeople(),'subtle wide'));
        filters.hidden=true;
        foot.replaceChildren();
        $('body').replaceChildren(loginPane(()=>directoryPage(memberId),msg));
    }
    function error(e) {
        if(!head.isConnected)return;
        if(e.login)login(e.message);
        else $('body').replaceChildren(empty('读取失败',e.message,btn('重新加载',()=>directoryPage(memberId),'subtle'),'people'));
    }
    async function load(page,initial=false) {
        const seq=++revision;
        try {
            const data=await api('directory',{query:{page,search:directorySearch,status:directoryStatus}});
            if(seq!==revision||!head.isConnected)return;
            directoryPageNo=+data.page;
            const people=data.members;
            const count=span('muted',num(data.totalCount)+' 位成员');
            const rows=people.map(p=>{
                const row=btn([avatar(p,36),div('grow',div('strong trunc',p.displayName),div('muted trunc','@'+p.userName)),
                    statusTag(p)],()=>profile(p.userId),'listRow'+(memberId===p.userId?' current':''));
                row.dataset.uid=p.userId;
                return row;
            });
            side.replaceChildren(div('listLabel',count),...rows);
            side.scrollTop=0;
            const leave=btn('退出通讯录登录',async()=>{await api('signout');login('');},'link wide');
            foot.replaceChildren(pager(directoryPageNo,+data.totalPages,i=>load(i)),leave);
            if(initial && selected) return profile(selected);
            memberId=null;
            const cards=div('contacts',people.map(renderCard));
            $('body').replaceChildren(div('head bar',el('h2','','站内成员'),span('muted','共 '+num(data.totalCount)+' 人')),
                people.length?div('scroll grow',cards):empty('没有找到成员','试试其他关键词或状态。',null,'people'));
        } catch(e) { if(seq===revision)error(e); }
    }
    async function profile(id) {
        memberId=id;
        const seq=++revision;
        const body=$('body');
        body.replaceChildren(div('head bar',back,el('h3','','个人主页')),div('empty muted','正在读取个人主页…'));
        try {
            const [p,b,g]=await Promise.all([api('profile',{u:id}),api('badges',{u:id}).catch(()=>null),api('games',{u:id}).catch(()=>null)]);
            if(seq!==revision || rev!==session.revision || !head.isConnected)return;
            requireThat(p.userId===id,'此成员资料已变化，请重试。');
            for(const row of side.querySelectorAll('.listRow'))row.classList.toggle('current',row.dataset.uid===id);
            const info=div('profileCard',div('profileArt'),div('profileBody',
                div('row profileTitle',avatar(p,82),div('grow',div('row',el('h1','trunc',p.displayName),statusTag(p)),
                    div('muted trunc','@'+p.userName)),
                p.isSelf?span('pill','本人'):btn([icon('chat',17),'发消息'],()=>startDirect(id),'primary')),
                el('p','pre intro',p.bio||'还没有填写简介。'),
                div('contactInfo',...[
                    ['mail','邮箱',p.email],['phone','电话',p.phoneNumber],['place','办公地点',p.officeLocation]
                ].map(([glyph,name,value])=>div('stack',span('row muted',icon(glyph,15),name),span('pre',value||'未填写'))))));
            body.lastChild.replaceWith(div('scroll profilePage',info,badgesPanel(b),gamesPanel(g)));
        } catch(e){if(seq===revision)error(e);}
    }
    if(session.signed)load(directoryPageNo,true);
    else login('');
}
function showPerson(id) {
    if(!id)return;
    if($('dialog').open)dismiss();
    saveDraft();
    session.section='people';session.revision++;bindTabs();
    directoryPage(id);
}
function badgesPanel(b) {
    const box=div('profileCard inset',el('h2','','展示勋章'));
    const featured=(b?.featured||[]).map(f=>{
        const def=b.series.find(s=>s.definition.key===f.seriesKey);
        const tier=def?.definition.tiers.find(t=>t.quality===(f.quality||def.award?.tier?.quality))||def?.award?.tier;
        if(!def||def.award?.revoked)return null;
        const art=def.definition.icon;
        const emblem=art && [...art].length<=3?art:({farm:'❧',fishing:'≈',drawing:'✎'}[art]||'✦');
        const item=div('medal',span('award color'+hash(f.seriesKey)%4,emblem),div('grow',div('strong trunc',tier?.name||def.definition.name),
            div('muted trunc',def.definition.name)));
        item.title=def.definition.description||'';
        return item;
    }).filter(Boolean);
    box.append(featured.length?div('medals',featured):span('muted',b?'暂未展示勋章。':'暂时无法读取勋章。'));
    return box;
}
function gamesPanel(g) {
    const box=div('profileCard inset',el('h2','','游戏足迹'));
    if(!g){box.append(span('muted','暂时无法读取游戏足迹。'));return box;}
    box.append(div('stats',[
        ['果果农场','收获',g.farm.harvests,`作物 ${num(g.farm.crops)} · 订单 ${num(g.farm.orders)}`],
        ['果果渔场','钓获',g.fishing.catches,`鱼种 ${num(g.fishing.species)} · 最长 ${num(g.fishing.longestMm)} mm`],
        ['果果乐','揭晓',g.scratch.revealed,`中奖 ${num(g.scratch.winningTickets)} · 最高 ${num(g.scratch.bestReward)}`],
        ['你画我猜','冠军',g.drawing.champions,`经典 ${num(g.drawing.classic)} · 接龙 ${num(g.drawing.relay)} · 最高 ${num(g.drawing.bestScore)}`]
    ].map(([title,key,n,desc])=>div('stat',span('strong',title),div('row',el('b','',num(n)),span('muted',key)),span('muted',desc)))));
    return box;
}
